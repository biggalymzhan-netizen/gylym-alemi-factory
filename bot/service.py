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
        if self.session():
            self.ui.send(f"👍 #{pid} одобрен и добавлен в текущую запись.")
            self._session_add(pid)
        else:
            self.ui.send(f"👍 #{pid} одобрен.", approved_buttons(pid))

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
            nxt = ([{"text": "✅ Одобрить", "callback_data": f"a|approve|{pid}"}] if p["stage"] == "review" else
                   [{"text": "🎙 Записать", "callback_data": f"a|rec|{pid}"}] if p["stage"] == "approved" else [])
            return {"title": title, "chat_id": C.TELEGRAM_CHAT_ID, "quality": "draft", "music": "none",
                    "quiet": True, "scenes": scenes,
                    "caption": f"👀 Превью #{pid} «{title}» — без голоса, тайминг примерный.\n"
                               "🎨 Правка анимации — ОТВЕТЬ на это видео текстом, например: "
                               "«в 2-й сцене вместо солнца покажи облако», «в 3-й сделай сравнение льда и воды», "
                               "«Зерек в начале пусть удивляется».",
                    "reply_markup": {"inline_keyboard": [nxt]} if nxt else None}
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
            pid, kind = self.renders.get()
            try:
                self.render(pid, kind)
            except Exception:
                log.error(traceback.format_exc())
                self.ui.send(f"❌ #{pid}: сборка упала, подробности в журнале сервера.")
            finally:
                self.renders.task_done()

    def preview(self, pid):
        p = db.get(pid)
        if not p or p["stage"] not in ("review", "approved", "voiced", "ready"):
            return
        self.renders.put((pid, "preview"))
        wait = self.renders.qsize() - 1
        self.ui.send(f"👀 Собираю превью #{pid} без голоса (1–3 минуты"
                     + (f", перед ним в очереди: {wait}" if wait > 0 else "") + ")…")

    def render(self, pid, kind="final"):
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
        if ok and preview:
            if m:
                db.update(pid, preview_msg_id=int(m.group(1)))
            self.check_video(pid, out, os.path.join(work, "b", "job.json"), kind)
            shutil.rmtree(work, ignore_errors=True)
        elif ok:
            db.update(pid, stage="ready", video=out, **({"video_msg_id": int(m.group(1))} if m else {}))
            self.check_video(pid, out, os.path.join(work, "b", "job.json"), kind)
            shutil.rmtree(work, ignore_errors=True)
        else:
            tail = (r.stderr or r.stdout or "")[-600:]
            if preview:
                self.ui.send(f"❌ #{pid}: превью не собралось.\n{tail}",
                             kb([("🔁 Превью ещё раз", f"a|preview|{pid}")]))
            else:
                db.update(pid, stage="voiced")
                self.ui.send(f"❌ #{pid}: ошибка сборки.\n{tail}", kb([("🔁 Собрать ещё раз", f"a|rebuild|{pid}")]))

    # ---------------- КОНТРОЛЁР ----------------
    def check_video(self, pid, video, job_path, kind):
        """Автопроверка после сборки: технические замеры + взгляд Claude на раскадровку."""
        p = db.get(pid)
        try:
            job = json.load(open(job_path, encoding="utf-8")) if os.path.exists(job_path) else None
            res = review.review(video, p["script"], job, use_ai=db.kv_get("review_ai", True))
        except Exception as e:
            log.warning("review: %s", e)
            return
        rnd = (db.kv_get(f"review_round_{pid}", 0) or 0) + 1
        db.kv_set(f"review_round_{pid}", rnd)
        db.kv_set(f"review_{pid}", {"res": res, "kind": kind})
        text = review.format_review(pid, res, kind, rnd)
        btns = None
        if review.important(res):
            if rnd <= 3:
                btns = kb([("🛠 Исправить по замечаниям", f"a|autofix|{pid}"), ("👌 Оставить", f"a|noop|0")])
            else:   # не гоняться за идеалом: после 3 кругов — решает автор
                text += "\n\nЭто уже 4-я проверка. Если ролик понятен — смело одобряй, остальное мелочи."
        self.ui.send(text, btns)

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
