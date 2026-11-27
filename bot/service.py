"""Логика бота без привязки к Telegram: проекты, пакеты, сессия записи, сборка.

`ui` — объект с методом send(text, buttons=None) -> message_id,
где buttons = [[(текст, данные), ...], ...].
"""
import json
import logging
import os
import queue
import shutil
import subprocess
import sys
import threading
import traceback

from . import agent, config as C, db, ideas, sheets

log = logging.getLogger(__name__)


def kb(*rows):
    return [list(r) for r in rows]


def review_buttons(pid):
    return kb([("✅ Одобрить", f"a|approve|{pid}")],
              [("🔄 Другой вариант", f"a|regen|{pid}"), ("❌ Отмена", f"a|cancel|{pid}")])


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
            self.renders.put(p["id"])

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
        return pid

    def revise(self, pid, request):
        p = db.get(pid)
        if not p or p["stage"] not in ("review", "approved"):
            self.ui.send("Этот сценарий уже нельзя править (он озвучен или отменён).")
            return
        self.ui.send(f"✏️ Переписываю #{pid}…")
        try:
            script, msgs = agent.revise(p["messages"], request)
        except Exception as e:
            self.ui.send(f"⚠️ #{pid}: {e}")
            return
        mid = self.ui.send(agent.format_script(script, pid), review_buttons(pid))
        db.update(pid, stage="review", script=script, messages=msgs, review_msg_id=mid, voices=[])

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
            self.ui.send(f"👍 #{pid} одобрен.", kb([("🎙 Записать сейчас", f"a|rec|{pid}")],
                                                     [("⏳ Позже (/запись — всё сразу)", "a|noop|0")]))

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
        note = " (длинновато — можно бодрее)" if duration > words * 0.9 + 4 else ""
        db.update(pid, voices=voices)
        self.ui.send(f"✅ #{pid} фраза {idx + 1} принята{note}", kb([(f"🔁 Перезаписать", f"a|redo|{pid}|{idx}")]))
        p = db.get(pid)
        if self._missing(p) is None:
            db.update(pid, stage="voiced")
            sheets.set_status(p["row"], "Монтаж")
            self.renders.put(pid)
            self.ui.send(f"🏭 #{pid} озвучен полностью — отправил на сборку.")
        self._next()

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
    def _job(self, p, quality="final"):
        scenes = []
        for sc, v in zip(p["script"]["scenes"], p["voices"]):
            scenes.append({"template": sc["template"], "sub": sc["voice"], "params": sc.get("params", {}),
                           "audio_file_id": v["file_id"] if v else ""})
        return {"title": p["script"]["title"], "chat_id": C.TELEGRAM_CHAT_ID, "quality": quality,
                "scenes": scenes,
                "reply_markup": {"inline_keyboard": [
                    [{"text": "📺 Текст для YouTube", "callback_data": f"a|meta|{p['id']}"},
                     {"text": "✅ Опубликовано", "callback_data": f"a|pub|{p['id']}"}],
                    [{"text": "🔁 Переозвучить фразу", "callback_data": f"a|redolist|{p['id']}"}]]}}

    def _render_worker(self):
        while True:
            pid = self.renders.get()
            try:
                self.render(pid)
            except Exception:
                log.error(traceback.format_exc())
            finally:
                self.renders.task_done()

    def render(self, pid):
        p = db.get(pid)
        if not p or p["stage"] not in ("voiced", "rendering", "ready"):
            return
        db.update(pid, stage="rendering")
        work = os.path.join(C.DATA, "build", str(pid))
        shutil.rmtree(work, ignore_errors=True)
        os.makedirs(work, exist_ok=True)
        job_path = os.path.join(work, "job.json")
        json.dump(self._job(p), open(job_path, "w", encoding="utf-8"), ensure_ascii=False)
        out = os.path.join(C.VIDEOS_DIR, f"{pid}.mp4")
        env = dict(os.environ, VIDEO_OUT=out, BUILD_DIR=os.path.join(work, "b"))
        r = subprocess.run([sys.executable, "-m", "factory.render", job_path], cwd=C.ROOT, env=env,
                           capture_output=True, text=True, timeout=1800)
        if r.returncode == 0 and os.path.exists(out):
            db.update(pid, stage="ready", video=out)
            shutil.rmtree(work, ignore_errors=True)
        else:
            db.update(pid, stage="voiced")
            tail = (r.stderr or r.stdout or "")[-600:]
            self.ui.send(f"❌ #{pid}: ошибка сборки.\n{tail}", kb([("🔁 Собрать ещё раз", f"a|rebuild|{pid}")]))

    def rebuild(self, pid):
        p = db.get(pid)
        if p and p["stage"] in ("voiced", "ready") and self._missing(p) is None:
            db.update(pid, stage="voiced")
            self.renders.put(pid)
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

    def weekly(self):
        free = sheets.rows_with_status("Идея")
        msg = f"🗓 Новая неделя! Идей в очереди: {len(free)}."
        if len(free) < 7:
            self.ui.send(msg + " Маловато — дополню план.")
            self.plan(10)
        else:
            self.ui.send(msg)
        self.ui.send("Время пакета на неделю 👇", kb([("📦 Пакет из 7", "a|batch|7")]))
