"""Логика бота без привязки к Telegram: проекты, пакеты, сессия записи, сборка.

`ui` — объект с методом send(text, buttons=None) -> message_id,
где buttons = [[(текст, данные), ...], ...].
"""
import json
import logging
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import traceback

from . import agent, config as C, db, ideas, review, sheets
from factory import look as LOOK

LOOK_FILE = os.path.join(C.DATA, "look.json")
os.environ.setdefault("LOOK_FILE", LOOK_FILE)

log = logging.getLogger(__name__)


def kb(*rows):
    return [list(r) for r in rows]


def review_buttons(pid):
    return kb([("✅ Одобрить", f"a|approve|{pid}"), ("👀 Превью", f"a|preview|{pid}")],
              [("🔄 Другой вариант", f"a|regen|{pid}"), ("❌ Отмена", f"a|cancel|{pid}")])


def approved_buttons(pid):
    return kb([("🎙 Записать сейчас", f"a|rec|{pid}"), ("👀 Превью", f"a|preview|{pid}")],
              [("⏳ Позже (/запись — всё сразу)", f"a|later|{pid}")])


class Service:
    def __init__(self, ui):
        self.ui = ui
        self.renders = queue.Queue()
        self.queued = set()          # (pid, kind) уже в очереди — второй раз не ставим
        self.active = None           # что собирается прямо сейчас
        self.lock = threading.RLock()
        db.init()
        threading.Thread(target=self._render_worker, daemon=True).start()
        # недособранные после перезапуска — снова в очередь
        for p in db.list_stage("voiced", "rendering"):
            db.update(p["id"], stage="voiced")
            self.renders.put((p["id"], "final"))

    # ---------------- СЦЕНАРИИ ----------------
    def new_project(self, topic, row=None, quiet=False):
        if row is None:
            try:
                row = sheets.add_idea(topic, status="Сценарий")
            except Exception as e:
                log.warning("tracker: %s", e)
        pid = db.create(topic, row)
        if not quiet:
            self.ui.send(f"🐆 Зерек пишет сценарий #{pid} «{topic}»… (около минуты)")
        try:
            script, msgs = agent.write_script(topic)
        except Exception as e:
            db.update(pid, stage="cancelled")
            self.ui.send(f"⚠️ #{pid}: агент не справился: {e}")
            return None
        mid = self.ui.send(agent.format_script(script, pid), review_buttons(pid))
        db.update(pid, stage="review", script=script, messages=msgs, review_msg_id=mid)
        sheets.set_status(row, "Сценарий")
        self._note_missing(script)
        return pid

    def _note_missing(self, script):
        miss = [m for m in (script.get("missing") or []) if m]
        if miss:
            have = db.kv_get("missing_objects", [])
            for m in miss:
                if m not in have:
                    have.append(m)
            db.kv_set("missing_objects", have[-40:])

    def missing_list(self):
        have = db.kv_get("missing_objects", [])
        self.ui.send("🎨 Объекты, которых не хватало агенту (дорисовать в следующее обновление):\n" +
                     ("\n".join(f"• {m}" for m in have) if have else "пока пусто"))

    def revise(self, pid, request, mode="script"):
        """Правка ответом. mode: 'script' — на сценарий, 'preview'/'video' — правка анимации."""
        p = db.get(pid)
        if p and p["stage"] == "rendering":
            self.ui.send(f"⏳ #{pid} сейчас собирается. Дождись видео и ответь на него.")
            return
        if not p or p["stage"] not in ("review", "approved", "voiced", "ready"):
            self.ui.send("Этот ролик уже нельзя править (он опубликован или отменён).")
            return
        visual = mode in ("preview", "video")
        self.ui.send(f"🎨 Правлю анимацию #{pid}…" if visual else f"✏️ Переписываю #{pid}…")
        try:
            script, msgs = agent.revise(p["messages"], (agent.VISUAL_PREFIX + request) if visual else request)
        except Exception as e:
            self.ui.send(f"⚠️ #{pid}: {e}")
            return
        self._note_missing(script)
        lr = script.pop("look_request", None)
        if lr:
            self.look_change(str(lr))
        # голос сохраняем для фраз, текст которых не изменился
        old, voices = p["script"]["scenes"], list(p["voices"] or [])
        new_voices = [voices[i] if i < len(old) and i < len(voices) and voices[i]
                      and old[i]["voice"] == sc["voice"] else None
                      for i, sc in enumerate(script["scenes"])]
        had_voice = any(voices)
        was = p["stage"]
        if was == "review":
            mid = self.ui.send(agent.format_script(script, pid), review_buttons(pid))
            db.update(pid, script=script, messages=msgs, review_msg_id=mid, voices=new_voices)
        elif was == "approved" or not all(new_voices):
            mid = self.ui.send(agent.format_script(script, pid), approved_buttons(pid))
            db.update(pid, stage="approved", script=script, messages=msgs, review_msg_id=mid, voices=new_voices)
            if had_voice and not all(new_voices):
                changed = ", ".join(str(i + 1) for i, x in enumerate(new_voices) if not x)
                sheets.set_status(p["row"], "Озвучка")
                self.ui.send(f"🎙 В #{pid} изменился текст фраз {changed} — перезапиши только их: /запись. "
                             "Остальной голос сохранён.")
        else:   # озвучен полностью, голос подходит — сразу пересобрать
            mid = self.ui.send(agent.format_script(script, pid))
            db.update(pid, stage="voiced", script=script, messages=msgs, review_msg_id=mid, voices=new_voices)
            self.renders.put((pid, "final"))
            self.ui.send(f"🏭 #{pid}: голос прежний — пересобираю видео с новой анимацией (5–10 минут).")
            return
        if visual:
            db.kv_set(f"last_remark_{pid}", request)
            if not request.startswith("Исправь по замечаниям контролёра"):
                self.ui.send("📌 Если это пожелание для ВСЕХ роликов — запомню как правило, и повторять его не придётся.",
                             kb([("📌 Сделать правилом", f"a|rule|{pid}")]))
            self.preview(pid)

    def batch(self, n):
        busy_rows = {p["row"] for p in db.list_stage("writing", "review", "approved", "voiced",
                                                     "rendering", "ready", "published") if p["row"]}
        rows = [r for r in sheets.rows_with_status("Идея") if r[0] not in busy_rows][:n]
        if not rows:
            self.ui.send("В трекере нет свободных идей. Сначала: /план")
            return
        self.ui.send(f"📦 Пакет из {len(rows)}: Зерек пишет сценарии по очереди (~1 мин на каждый)…")
        done = 0
        for row, topic, _, _ in rows:
            if self.new_project(topic, row, quiet=True):
                done += 1
        self.ui.send(f"📦 Готово сценариев: {done}. Одобри нужные, потом /запись — запишем всё подряд.")

    def plan(self, n=30):
        self.ui.send(f"🗓 Составляю контент-план на {n} тем…")
        try:
            existing = sheets.all_topics()
            topics = agent.content_plan(n, ideas.season_hint(), existing)
        except Exception as e:
            self.ui.send(f"⚠️ План: {e}")
            return
        for t in topics:
            try:
                sheets.add_idea(t)
            except Exception as e:
                log.warning("add_idea: %s", e)
        self.ui.send("🗓 Добавил в трекер:\n" + "\n".join(f"• {t}" for t in topics) +
                     "\n\nДальше: /пакет 7 — сценарии на неделю.")

    # ---------------- КНОПКИ СЦЕНАРИЯ ----------------
    def approve(self, pid):
        p = db.get(pid)
        if not p or p["stage"] not in ("review", "approved"):
            return
        db.update(pid, stage="approved")
        sheets.set_status(p["row"], "Озвучка")
        self._remember_good(p)
        if self.session():
            self.ui.send(f"👍 #{pid} одобрен и добавлен в текущую запись.")
            self._session_add(pid)
        else:
            self.ui.send(f"👍 #{pid} одобрен.", approved_buttons(pid))

    def _remember_good(self, p):
        try:
            good = db.kv_get("good_scenes", []) or []
            have = {g["voice"] for g in good}
            for sc in (p.get("script") or {}).get("scenes", []):
                if sc.get("template") == "scene" and sc["voice"] not in have:
                    good.append({"voice": sc["voice"], "params": sc.get("params", {})})
            db.kv_set("good_scenes", good[-12:])
        except Exception as e:
            log.warning("good scenes: %s", e)

    # ---------------- ПРАВИЛА АВТОРА (/правило) ----------------
    def add_rule(self, text):
        text = " ".join(str(text).split())[:300]
        if not text:
            self.ui.send("Напиши правило: /правило капли всегда рисуй маленькими")
            return
        rules = db.kv_get("rules", []) or []
        if text not in rules:
            rules.append(text)
        db.kv_set("rules", rules[-30:])
        self.ui.send(f"📌 Запомнил правило для всех роликов:\n«{text}»\nТеперь его учитывают и сценарист, и контролёр. "
                     "/правила — список.")

    def list_rules(self):
        rules = db.kv_get("rules", []) or []
        if not rules:
            self.ui.send("📌 Правил пока нет. Добавить: /правило <текст>, или кнопка «📌» после правки анимации.")
            return
        self.ui.send("📌 Правила для всех роликов:\n" + "\n".join(f"{i + 1}. {r}" for i, r in enumerate(rules)) +
                     "\n\nУдалить: /правило удалить 2")

    def del_rule(self, n):
        rules = db.kv_get("rules", []) or []
        if 1 <= n <= len(rules):
            r = rules.pop(n - 1)
            db.kv_set("rules", rules)
            self.ui.send(f"🗑 Удалил правило: «{r}»")
        else:
            self.ui.send("Нет правила с таким номером. /правила — список.")

    def rule_from_remark(self, pid):
        text = db.kv_get(f"last_remark_{pid}")
        if text:
            self.add_rule(text)

    def later(self, pid):
        n = len(db.list_stage("approved"))
        who = f"#{pid}" if pid else "Сценарий"
        self.ui.send(f"⏳ Хорошо, {who} ждёт озвучки. Одобрено и ждёт записи: {n}.\n"
                     "Когда будешь готова — /запись, и я дам фразы всех одобренных сценариев по очереди.")

    def cancel(self, pid):
        p = db.get(pid)
        if p:
            db.update(pid, stage="cancelled")
            sheets.set_status(p["row"], "Идея")
            s = self.session()
            if s and pid in s["queue"]:
                s["queue"].remove(pid)
                db.kv_set("session", s)
            self.ui.send(f"❌ #{pid} отменён, тема вернулась в идеи.")

    # ---------------- ЗАПИСЬ ГОЛОСА ----------------
    def session(self):
        return db.kv_get("session")

    def _missing(self, p):
        v = p["voices"] or []
        for i in range(len(p["script"]["scenes"])):
            if i >= len(v) or not v[i]:
                return i
        return None

    def start_recording(self, first_pid=None):
        pids = [p["id"] for p in db.list_stage("approved")]
        if first_pid and first_pid in pids:
            pids.remove(first_pid)
            pids.insert(0, first_pid)
        if not pids:
            self.ui.send("Нет одобренных сценариев для записи. /пакет 7 или /shorts Тема")
            return
        db.kv_set("session", {"queue": pids, "pid": None, "idx": None})
        total = sum(len(db.get(x)["script"]["scenes"]) for x in pids)
        self.ui.send(f"🎙 Сессия записи: роликов {len(pids)}, фраз {total}.\n"
                     "Отвечай голосовым на каждую фразу. Неудачный дубль — кнопка «🔁» под ним.\n"
                     "Пауза — /стоп (продолжить потом: /запись).")
        self._next()

    def _session_add(self, pid):
        s = self.session()
        if s and pid not in s["queue"]:
            s["queue"].append(pid)
            db.kv_set("session", s)

    def stop_recording(self):
        db.kv_set("session", None)
        self.ui.send("⏸ Запись на паузе. Продолжить: /запись")

    def _next(self):
        """Найти следующую неозвученную фразу и попросить её."""
        s = self.session()
        if not s:
            return
        while s["queue"]:
            p = db.get(s["queue"][0])
            if not p or p["stage"] != "approved":
                s["queue"].pop(0)
                continue
            i = self._missing(p)
            if i is None:
                s["queue"].pop(0)
                continue
            s["pid"], s["idx"] = p["id"], i
            db.kv_set("session", s)
            sc = p["script"]["scenes"]
            self.ui.send(f"🎙 #{p['id']} «{p['script']['title']}» — фраза {i + 1}/{len(sc)}:\n\n«{sc[i]['voice']}»")
            return
        db.kv_set("session", None)
        self.ui.send("🎉 Все одобренные ролики озвучены! Завод собирает видео — они придут сюда по готовности.\n"
                     "Посмотреть заготовки: /очередь")

    def on_voice(self, file_id, duration):
        s = self.session()
        if not s or s.get("pid") is None:
            self.ui.send("Сейчас я не жду озвучку. Начать запись: /запись")
            return
        pid, idx = s["pid"], s["idx"]
        p = db.get(pid)
        if duration < 1:
            self.ui.send("⚠️ Слишком коротко, запиши ещё раз.")
            return
        voices = list(p["voices"] or [])
        while len(voices) < len(p["script"]["scenes"]):
            voices.append(None)
        voices[idx] = {"file_id": file_id, "duration": duration}
        words = len(p["script"]["scenes"][idx]["voice"].split())
        notes = []
        if duration > words * 0.9 + 4:
            notes.append("длинновато — можно бодрее")
        lvl = self._take_level(file_id)
        if lvl:
            notes.append(lvl)
        note = f" ({'; '.join(notes)})" if notes else ""
        db.update(pid, voices=voices)
        self.ui.send(f"✅ #{pid} фраза {idx + 1} принята{note}", kb([(f"🔁 Перезаписать", f"a|redo|{pid}|{idx}")]))
        p = db.get(pid)
        if self._missing(p) is None:
            db.update(pid, stage="voiced")
            sheets.set_status(p["row"], "Монтаж")
            self.renders.put((pid, "final"))
            self.ui.send(f"🏭 #{pid} озвучен полностью — отправил на сборку.")
        self._next()

    def _take_level(self, file_id):
        """Скачать дубль и проверить громкость: тихо / перегруз. Ошибки сети — молча пропускаем."""
        import requests
        import tempfile
        try:
            api = f"https://api.telegram.org/bot{C.TELEGRAM_BOT_TOKEN}"
            path = requests.get(f"{api}/getFile", params={"file_id": file_id}, timeout=20).json()["result"]["file_path"]
            data = requests.get(f"https://api.telegram.org/file/bot{C.TELEGRAM_BOT_TOKEN}/{path}", timeout=30).content
            with tempfile.NamedTemporaryFile(suffix=".oga") as f:
                f.write(data)
                f.flush()
                return review.voice_take_check(f.name)
        except Exception as e:
            log.warning("take level: %s", e)
            return ""

    def redo(self, pid, idx):
        p = db.get(pid)
        if not p:
            return
        voices = list(p["voices"] or [])
        if idx < len(voices):
            voices[idx] = None
        db.update(pid, voices=voices, stage="approved")
        s = self.session() or {"queue": [], "pid": None, "idx": None}
        if pid in s["queue"]:
            s["queue"].remove(pid)
        s["queue"].insert(0, pid)
        db.kv_set("session", s)
        self._next()

    def redo_list(self, pid):
        p = db.get(pid)
        n = len(p["script"]["scenes"])
        row = [(str(i + 1), f"a|redo|{pid}|{i}") for i in range(n)]
        self.ui.send(f"#{pid}: какую фразу перезаписать?", kb(row))

    # ---------------- СБОРКА ----------------
    def _job(self, p, preview=False):
        pid = p["id"]
        voices = list(p["voices"] or [])
        scenes = []
        for i, sc in enumerate(p["script"]["scenes"]):
            v = voices[i] if i < len(voices) else None
            d = {"template": sc["template"], "sub": sc["voice"], "params": sc.get("params", {}),
                 "audio_file_id": "" if preview or not v else v["file_id"]}
            if preview:
                rate = self._speech_rate()
                if rate:                     # тайминг превью по твоему реальному темпу речи
                    d["dur"] = round(0.5 + rate * len(sc["voice"]), 2)
            if sc.get("transition"):
                d["transition"] = sc["transition"]
            scenes.append(d)
        title = p["script"]["title"]
        if preview:
            # превью не отправляет видео само: сначала его проверит контролёр (и автопилот, если включён)
            return {"title": title, "chat_id": "", "quality": "draft", "music": "none",
                    "quiet": True, "scenes": scenes}
        return {"title": title, "chat_id": C.TELEGRAM_CHAT_ID, "quality": "final", "scenes": scenes,
                "caption": f"✅ #{pid} «{title}» — финал 1080p.\n"
                           "🎨 Правка анимации — ответь на это видео текстом (голос сохранится).",
                "reply_markup": {"inline_keyboard": [
                    [{"text": "📺 Текст для YouTube", "callback_data": f"a|meta|{pid}"},
                     {"text": "✅ Опубликовано", "callback_data": f"a|pub|{pid}"}],
                    [{"text": "🔁 Переозвучить фразу", "callback_data": f"a|redolist|{pid}"}]]}}

    def _speech_rate(self):
        """Секунд на символ по уже записанным фразам (после ускорения и обрезки пауз ≈ ×0.88)."""
        secs = chars = 0
        for p in db.list_stage("voiced", "rendering", "ready", "published")[-15:]:
            for sc, v in zip(p["script"]["scenes"], p["voices"] or []):
                if v and v.get("duration"):
                    secs += v["duration"]
                    chars += len(sc["voice"])
        return secs * 0.88 / chars if chars > 200 else None

    def _render_worker(self):
        while True:
            item = self.renders.get()
            pid, kind = item[0], item[1]
            auto_round = item[2] if len(item) > 2 else 0
            self.queued.discard((pid, kind))
            self.active = (pid, kind)
            try:
                self.render(pid, kind, auto_round)
            except Exception:
                log.error(traceback.format_exc())
                self.ui.send(f"❌ #{pid}: сборка упала, подробности в журнале сервера.")
            finally:
                self.active = None
                self.renders.task_done()

    def autopilot_rounds(self):
        return int(db.kv_get("autopilot", 2) or 0)

    def set_autopilot(self, n):
        n = max(0, min(3, int(n)))
        db.kv_set("autopilot", n)
        self.ui.send("🤖 Автопилот качества: " + (
            f"до {n} кругов. Контролёр сам находит важные замечания, агент исправляет, и ты получаешь уже исправленное превью."
            if n else "выключен — превью приходит сразу, исправления по кнопке «🛠»."))

    def preview(self, pid, auto_round=0, quiet=False):
        p = db.get(pid)
        if not p or p["stage"] not in ("review", "approved", "voiced", "ready"):
            return
        busy = (pid, "preview") in self.queued or (auto_round == 0 and self.active == (pid, "preview"))
        if busy:
            if not quiet:
                self.ui.send(f"⏳ Превью #{pid} уже собирается — пришлю, как будет готово.")
            return
        if auto_round == 0:
            db.kv_set(f"auto_log_{pid}", [])
        self.queued.add((pid, "preview"))
        self.renders.put((pid, "preview", auto_round))
        if quiet:
            return
        wait = self.renders.qsize() - 1
        rounds = self.autopilot_rounds()
        self.ui.send(f"👀 Собираю превью #{pid} без голоса (1–3 минуты"
                     + (f", перед ним в очереди: {wait}" if wait > 0 else "") + ")…"
                     + (f"\n🤖 Автопилот: контролёр проверит и при важных замечаниях исправит сам (до {rounds} кругов) "
                        "— пришлю уже готовое." if rounds else ""))

    def render(self, pid, kind="final", auto_round=0):
        p = db.get(pid)
        preview = kind == "preview"
        if not p:
            return
        if preview and p["stage"] not in ("review", "approved", "voiced", "ready"):
            return
        if not preview:
            if p["stage"] not in ("voiced", "rendering", "ready"):
                return
            db.update(pid, stage="rendering")
        work = os.path.join(C.DATA, "build", f"{pid}-{kind}")
        shutil.rmtree(work, ignore_errors=True)
        os.makedirs(work, exist_ok=True)
        job_path = os.path.join(work, "job.json")
        json.dump(self._job(p, preview), open(job_path, "w", encoding="utf-8"), ensure_ascii=False)
        out = os.path.join(work, "preview.mp4") if preview else os.path.join(C.VIDEOS_DIR, f"{pid}.mp4")
        env = dict(os.environ, VIDEO_OUT=out, BUILD_DIR=os.path.join(work, "b"))
        r = subprocess.run([sys.executable, "-m", "factory.render", job_path], cwd=C.ROOT, env=env,
                           capture_output=True, text=True, timeout=1800)
        m = re.search(r"TG_MSG_ID=(\d+)", r.stdout or "")
        ok = r.returncode == 0 and os.path.exists(out)
        warnings = self._factory_warnings(os.path.join(work, "b", "warnings.json"))
        job_done = os.path.join(work, "b", "job.json")
        if ok and preview:
            self.after_preview(pid, out, job_done, warnings, auto_round)
            shutil.rmtree(work, ignore_errors=True)
        elif ok:
            db.update(pid, stage="ready", video=out, **({"video_msg_id": int(m.group(1))} if m else {}))
            self.check_video(pid, out, job_done, kind, warnings)
            shutil.rmtree(work, ignore_errors=True)
        else:
            tail = (r.stderr or r.stdout or "")[-600:]
            if preview:
                self.ui.send(f"❌ #{pid}: превью не собралось.\n{tail}",
                             kb([("🔁 Превью ещё раз", f"a|preview|{pid}")]))
            else:
                db.update(pid, stage="voiced")
                self.ui.send(f"❌ #{pid}: ошибка сборки.\n{tail}", kb([("🔁 Собрать ещё раз", f"a|rebuild|{pid}")]))

    def _factory_warnings(self, path):
        try:
            w = json.load(open(path, encoding="utf-8"))
        except Exception:
            return []
        if w:
            have = db.kv_get("missing_objects", [])
            for x in w:
                x = "завод: " + x
                if x not in have:
                    have.append(x)
            db.kv_set("missing_objects", have[-40:])
        return w

    def _send_video(self, path, caption, markup=None):
        import requests
        data = {"chat_id": C.TELEGRAM_CHAT_ID, "caption": caption[:1000], "supports_streaming": "true"}
        if markup:
            data["reply_markup"] = json.dumps(markup)
        try:
            with open(path, "rb") as f:
                r = requests.post(f"https://api.telegram.org/bot{C.TELEGRAM_BOT_TOKEN}/sendVideo", data=data,
                                  files={"video": ("preview.mp4", f)}, timeout=180).json()
            if r.get("ok"):
                return r["result"]["message_id"]
            log.warning("sendVideo: %s", r.get("description"))
        except Exception as e:
            log.warning("sendVideo: %s", e)
        return None

    def after_preview(self, pid, video, job_path, warnings, rnd=0):
        """Превью собрано: контролёр смотрит; автопилот исправляет важное сам; автору — готовый результат."""
        p = db.get(pid)
        rounds = self.autopilot_rounds()
        res = self._review(pid, video, job_path, warnings)
        fixable = res is not None and any(i.get("fix") or i.get("problem") for i in review.important(res))
        if fixable and rnd < rounds and p and p["stage"] in ("review", "approved"):
            log_ = db.kv_get(f"auto_log_{pid}", []) or []
            log_ += [f"круг {rnd + 1}: " + (i.get("problem") or "") for i in review.important(res)][:4]
            db.kv_set(f"auto_log_{pid}", log_)
            self.ui.send(f"🤖 #{pid}: контролёр нашёл важное ({len(review.important(res))}) — исправляю сам, "
                         f"круг {rnd + 1} из {rounds}…")
            if self._silent_fix(pid, review.fix_request(res)):
                self.preview(pid, auto_round=rnd + 1, quiet=True)
                return
        # отправляем превью автору
        p = db.get(pid)
        nxt = ([{"text": "✅ Одобрить", "callback_data": f"a|approve|{pid}"}] if p["stage"] == "review" else
               [{"text": "🎙 Записать", "callback_data": f"a|rec|{pid}"}] if p["stage"] == "approved" else [])
        cap = (f"👀 Превью #{pid} «{p['script']['title']}» — без голоса, тайминг примерный.\n"
               "🎨 Правка анимации — ОТВЕТЬ на это видео текстом своими словами: что убрать, добавить, увеличить, "
               "когда появиться, что во что превратиться.")
        mid = self._send_video(video, cap, {"inline_keyboard": [nxt]} if nxt else None)
        if mid:
            db.update(pid, preview_msg_id=mid)
        else:
            self.ui.send(f"⚠️ #{pid}: превью собрано, но Telegram его не принял. Правку можно написать ответом на сценарий.",
                         kb([("🔁 Превью ещё раз", f"a|preview|{pid}")]))
        fixed = db.kv_get(f"auto_log_{pid}", []) or []
        self._show_review(pid, res, "preview", fixed)

    def _silent_fix(self, pid, request):
        """Правка анимации без сообщений автору (для автопилота). Текст фраз не меняется."""
        p = db.get(pid)
        try:
            script, msgs = agent.revise(p["messages"], agent.VISUAL_PREFIX + request)
        except Exception as e:
            log.warning("autofix: %s", e)
            return False
        old = p["script"]["scenes"]
        if [s["voice"] for s in script["scenes"]] != [s["voice"] for s in old]:
            # агент тронул текст — для автопилота это запрещено: оставляем прежний текст фраз
            if len(script["scenes"]) != len(old):
                log.warning("autofix: изменилось число сцен — пропускаю")
                return False
            for a, b in zip(script["scenes"], old):
                a["voice"] = b["voice"]
        self._note_missing(script)
        script.pop("look_request", None)
        db.update(pid, script=script, messages=msgs)
        return True

    # ---------------- КОНТРОЛЁР ----------------
    def _review(self, pid, video, job_path, warnings=None):
        p = db.get(pid)
        try:
            job = json.load(open(job_path, encoding="utf-8")) if os.path.exists(job_path) else None
            return review.review(video, p["script"], job, use_ai=db.kv_get("review_ai", True), warnings=warnings)
        except Exception as e:
            log.warning("review: %s", e)
            return None

    def _show_review(self, pid, res, kind, fixed=None):
        if res is None:
            return
        rnd = (db.kv_get(f"review_round_{pid}", 0) or 0) + 1
        db.kv_set(f"review_round_{pid}", rnd)
        db.kv_set(f"review_{pid}", {"res": res, "kind": kind})
        text = review.format_review(pid, res, kind, rnd)
        if fixed:
            text = "🤖 Автопилот уже исправил:\n" + "\n".join(f"• {x}" for x in fixed[:6]) + "\n\n" + text
        btns = None
        if review.important(res):
            if rnd <= 3:
                btns = kb([("🛠 Исправить по замечаниям", f"a|autofix|{pid}"), ("👌 Оставить", f"a|noop|0")])
            else:   # не гоняться за идеалом бесконечно — решает автор
                text += "\n\nЭто уже 4-я проверка. Если ролик понятен — смело одобряй."
        self.ui.send(text, btns)

    def check_video(self, pid, video, job_path, kind, warnings=None):
        """Автопроверка готового видео: технические замеры + взгляд Claude на раскадровку."""
        self._show_review(pid, self._review(pid, video, job_path, warnings), kind)

    def autofix(self, pid):
        saved = db.kv_get(f"review_{pid}")
        if not saved or not saved["res"].get("issues"):
            self.ui.send("Замечаний для исправления нет.")
            return
        mode = "preview" if saved["kind"] == "preview" else "video"
        self.revise(pid, review.fix_request(saved["res"]), mode)

    def toggle_review(self):
        on = not db.kv_get("review_ai", True)
        db.kv_set("review_ai", on)
        self.ui.send("🔍 Проверка видео глазами Claude: " + ("включена" if on else
                     "выключена (остаются только технические проверки, бесплатно)"))

    # ---------------- ОБЩИЙ ВИД (/вид) ----------------
    def look_show(self):
        mid = self.ui.send("🎨 Общий вид всех роликов:\n" + LOOK.describe() +
                           "\n\nЧтобы изменить — ОТВЕТЬ на это сообщение своими словами, например: "
                           "«субтитры крупнее», «Зерек в углу побольше», «переходы помедленнее», «меньше звёзд».\n"
                           "/вид сброс — вернуть всё как было.")
        db.kv_set("look_msg_id", mid)

    def look_reset(self):
        try:
            os.remove(LOOK.file_path())
        except OSError:
            pass
        self.ui.send("🎨 Общий вид — как по умолчанию. Действует со следующего превью/видео.")

    def look_change(self, request):
        cur = LOOK.load()
        spec = "\n".join(f"- {k}: {d} (сейчас {cur[k]}, по умолчанию {dv}"
                          + (f", от {lo} до {hi}" if lo is not None else "") + ")"
                          for k, (dv, lo, hi, d) in LOOK.SPEC.items())
        system = ("Ты настраиваешь общий вид роликов. Доступные настройки:\n" + spec +
                  "\nОтветь ТОЛЬКО JSON: {\"changes\": {ключ: новое значение}, \"comment\": \"что сделал, по-русски, коротко\"}. "
                  "Меняй только то, о чём просят; «крупнее/побольше» — примерно на 20–30%. "
                  "Если просьбу нельзя выполнить этими настройками — changes пустой, а в comment объясни.")
        try:
            text = agent.call_claude([{"role": "user", "content": request}], system=system, max_tokens=600)
            ans = json.loads(text[text.find("{"):text.rfind("}") + 1])
        except Exception as e:
            self.ui.send(f"⚠️ Не понял просьбу про вид: {e}")
            return
        ch = LOOK.clean(ans.get("changes") or {})
        if not ch:
            self.ui.send("🎨 Ничего не поменял. " + str(ans.get("comment", "")))
            return
        new = dict(cur, **ch)
        LOOK.save({k: v for k, v in new.items() if v != LOOK.SPEC[k][0]})
        diff = "\n".join(f"• {LOOK.SPEC[k][3]}: {cur[k]} → {v}" for k, v in ch.items())
        self.ui.send(f"🎨 Готово:\n{diff}\n{ans.get('comment', '')}\nДействует со следующего превью/видео. "
                     "/вид — все настройки, /вид сброс — вернуть как было.")

    def rebuild(self, pid):
        p = db.get(pid)
        if p and p["stage"] in ("voiced", "ready") and self._missing(p) is None:
            db.update(pid, stage="voiced")
            self.renders.put((pid, "final"))
            self.ui.send(f"🏭 #{pid} снова на сборке.")

    # ---------------- ЗАГОТОВКИ И ПУБЛИКАЦИЯ ----------------
    def meta(self, pid):
        s = db.get(pid)["script"]
        self.ui.send(f"📺 #{pid}\n\nНазвание:\n{s.get('youtube_title', '')}\n\nОписание:\n{s.get('description', '')}"
                     f"\n\nТеги:\n{', '.join(s.get('tags', []))}")

    def published(self, pid):
        p = db.get(pid)
        if p:
            db.update(pid, stage="published")
            sheets.set_status(p["row"], "Опубликовано")
            self.ui.send(f"🎉 #{pid} отмечен как опубликованный.")

    def queue_summary(self):
        def line(p):
            return f"#{p['id']} {p['script']['title'] if p['script'] else p['topic']}"
        groups = [("✍️ Ждут одобрения", ["review"]), ("🎙 Ждут записи", ["approved"]),
                  ("🏭 На сборке", ["voiced", "rendering"]), ("📦 Готовые заготовки", ["ready"])]
        out = []
        for name, st in groups:
            items = db.list_stage(*st)
            out.append(f"{name}: {len(items)}" + ("".join("\n  • " + line(p) for p in items) if items else ""))
        pub = len(db.list_stage("published"))
        out.append(f"✅ Опубликовано: {pub}")
        try:
            free = len(sheets.rows_with_status("Идея"))
            out.append(f"💡 Идей в трекере: {free}")
        except Exception:
            pass
        self.ui.send("\n\n".join(out))

    # ---------------- ИДЕИ В ТРЕКЕР ----------------
    def add_idea_checked(self, topic):
        self.ui.send(f"🔎 Проверяю тему «{topic}»…")
        comp = ideas.competition(topic)
        rel = ideas.evaluate(topic)
        row = sheets.add_idea(topic, rel, comp)
        self.ui.send(f"✅ В трекере: «{topic}»\n\n{comp}\n\nОценка:\n{rel}",
                     kb([("🎬 Сделать Shorts", f"a|new|{row}")]))

    def backup(self):
        """Копия базы проектов в Telegram (раз в неделю): на случай поломки сервера."""
        try:
            import requests
            if os.path.exists(LOOK.file_path()):
                with open(LOOK.file_path(), "rb") as f:
                    requests.post(f"https://api.telegram.org/bot{C.TELEGRAM_BOT_TOKEN}/sendDocument",
                                  data={"chat_id": C.TELEGRAM_CHAT_ID, "caption": "💾 Настройки вида (look.json)"},
                                  files={"document": ("look.json", f)}, timeout=60)
            with open(C.DB_PATH, "rb") as f:
                requests.post(f"https://api.telegram.org/bot{C.TELEGRAM_BOT_TOKEN}/sendDocument",
                              data={"chat_id": C.TELEGRAM_CHAT_ID, "caption": "💾 Резервная копия базы бота (bot.db)"},
                              files={"document": ("bot.db", f)}, timeout=60)
        except Exception as e:
            log.warning("backup: %s", e)

    def cleanup(self, days=30):
        """Удалить с сервера видео опубликованных роликов старше N дней (в Telegram они остаются)."""
        import time
        n = 0
        for p in db.list_stage("published"):
            v = p.get("video")
            if v and os.path.exists(v) and time.time() - os.path.getmtime(v) > days * 86400:
                os.remove(v)
                n += 1
        return n

    def weekly(self):
        self.backup()
        self.cleanup()
        free = sheets.rows_with_status("Идея")
        msg = f"🗓 Новая неделя! Идей в очереди: {len(free)}."
        if len(free) < 7:
            self.ui.send(msg + " Маловато — дополню план.")
            self.plan(10)
        else:
            self.ui.send(msg)
        self.ui.send("Время пакета на неделю 👇", kb([("📦 Пакет из 7", "a|batch|7")]))
