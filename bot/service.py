"""Логика бота без привязки к Telegram: проекты, пакеты, сессия записи, сборка.

`ui` — объект с методом send(text, buttons=None) -> message_id,
где buttons = [[(текст, данные), ...], ...].
"""
import contextlib
import json
import logging
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
import uuid

from . import agent, compilation, config as C, curriculum, db, dl, ideas, logbuf, media, publish, review, sheets, stock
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
              [("📷 Кадры", f"a|shots|{pid}"), ("⏳ Позже (/запись)", f"a|later|{pid}")])


def voice_file(file_id):
    """Где на сервере лежит дубль голоса (бот скачивает его при приёме — завод берёт отсюда, не из Telegram)."""
    import hashlib
    return os.path.join(C.DATA, "voices", hashlib.sha1(str(file_id).encode()).hexdigest()[:20] + ".oga")


def take_secs(v):
    """Длительность дубля в секундах: точная (ffprobe при приёме) или целая от Telegram."""
    if not v:
        return 0.0
    return float(v.get("secs") or v.get("duration") or 0)


def voice_key(text):
    """Слова фразы без знаков препинания, регистра и лишних пробелов: «!» → «?» голос не сбрасывает."""
    return " ".join(re.findall(r"\w+", str(text or "").lower()))


def match_voices(old_scenes, voices, new_scenes):
    """Записанный голос — к новым сценам: та же фраза (по словам) на том же месте или в другом месте сценария."""
    pool = {}
    for i, sc in enumerate(old_scenes):
        if i < len(voices) and voices[i]:
            pool.setdefault(voice_key(sc.get("voice")), []).append(i)
    used, out = set(), []
    for i, sc in enumerate(new_scenes):
        cand = pool.get(voice_key(sc.get("voice")), [])
        j = i if i in cand and i not in used else next((x for x in cand if x not in used), None)
        if j is None:
            out.append(None)
        else:
            used.add(j)
            out.append(voices[j])
    return out


class RenderQueue(queue.Queue):
    """Очередь сборки: превью — впереди финалов (превью 1–3 минуты, его ждут сейчас; финал — 10–25 минут)."""

    def _put(self, item):
        if len(item) > 1 and item[1] == "preview":
            for i, it in enumerate(self.queue):
                if len(it) > 1 and it[1] != "preview":
                    self.queue.insert(i, item)
                    return
        self.queue.append(item)


class Service:
    def __init__(self, ui):
        self.ui = ui
        self.renders = RenderQueue()
        self.tasks = {}              # что бот делает прямо сейчас (сценарий, правка…) — «Применить» ждёт
        self._sleep = time.sleep     # паузы между повторами отправки (автотесты подменяют)
        self.queued = set()          # (pid, kind) уже в очереди — второй раз не ставим
        self.active = None           # что собирается прямо сейчас
        self.lock = threading.RLock()
        self._rev_mutex = threading.Lock()   # правки: одна за раз на ролик, пришедшие во время правки — следом одной
        self._revising, self._rev_pending, self._plocks = set(), {}, {}
        self._user_edit = set()              # превью после правки автора: автопилот — не больше 1 круга
        self.reviews = queue.Queue()         # проверка превью — своим потоком: сборка следующего не ждёт Claude
        self._rworker = threading.Thread(target=self._review_worker, daemon=True)
        self.media_q = queue.Queue()
        self.media_batch = []
        db.init()
        media.init()
        threading.Thread(target=self._render_worker, daemon=True).start()
        self._rworker.start()
        threading.Thread(target=self._media_worker, daemon=True).start()
        self._resume_finals()
        # запись после перезапуска сама не продолжается: просьба фразы осталась выше «🟢 Бот запущен».
        # /запись покажет, какую фразу записывать (и не начнёт другой ролик, пока собирается видео)
        db.kv_set("session", None)
        self._recover()

    def _resume_finals(self):
        """Недособранные после перезапуска — снова в очередь (кроме тех, что после правки ждут «🏭 Собрать финал»)."""
        for p in db.list_stage("voiced", "rendering"):
            if p["stage"] == "voiced" and db.kv_get(f"hold_{p['id']}"):
                continue
            db.update(p["id"], stage="voiced")
            self._queue_final(p["id"])

    def _recover(self):
        """После перезапуска: оборванные сценарии — отменить с кнопкой «заново», присланные кадры — дописать."""
        for p in db.list_stage("writing"):
            db.update(p["id"], stage="cancelled")
            try:
                sheets.set_status(p["row"], "Идея")
            except Exception as e:
                log.warning("tracker: %s", e)
            self.ui.send(f"⚠️ #{p['id']} «{p['topic']}»: сценарий не дописался — бот перезапускался. "
                         "Ролик отменён, тема вернулась в идеи.", kb([("🔁 Написать заново", f"a|rewrite|{p['id']}")]))
        new, done = db.inbox_list("new"), db.inbox_list("done")
        stuck = [x for x in new if (x["tries"] or 0) >= 2]   # дважды обрывал работу — не мучаем бота третий раз
        for x in stuck:
            db.inbox_del(x["id"])
        new = [x for x in new if x not in stuck]
        for x in new:
            self.media_q.put((x["kind"], x["file_id"], x["ext"], x["caption"] or "", x["reply_to"], x["msg_id"],
                              x["id"]))
        self.media_batch += [x["mid"] for x in done if x["mid"] and media.get(x["mid"])]
        if new or done or stuck:
            self.ui.send("📷 После перезапуска: " + ", ".join(
                t for t in ((f"дописываю присланные кадры ({len(new)})" if new else ""),
                            (f"пришлю сводку по уже описанным ({len(done)})" if done and not new else ""),
                            (f"{len(stuck)} кадр(а) пропустила — дважды обрывали работу, пришли их ещё раз"
                             if stuck else "")) if t) + ".")
            if done and not new:
                self._flush_media()

    @contextlib.contextmanager
    def _task(self, what):
        """Работа, во время которой не перезапускаться («Применить», /откат, /обновить ждут её конца)."""
        self.tasks[what] = self.tasks.get(what, 0) + 1
        try:
            yield
        finally:
            self.tasks[what] -= 1
            if self.tasks[what] <= 0:
                self.tasks.pop(what, None)

    def busy_text(self):
        """Что сейчас нельзя прерывать перезапуском ('' — ничего)."""
        if self.renders.unfinished_tasks > 0:
            return "собирается видео"
        if self.reviews.unfinished_tasks > 0:
            return "контролёр проверяет превью"
        if self.tasks:
            return next(iter(self.tasks))
        if self.media_q.unfinished_tasks > 0 or self.media_batch:
            return "описываю присланные кадры"
        return ""

    def rewrite(self, pid):
        """«🔁 Написать заново» — тема оборванного сценария (и её урок, если был)."""
        p = db.get(pid)
        if not p:
            return
        les = curriculum.of(pid)
        self.new_project(p["topic"], p["row"], lesson=(les["key"], les["n"]) if les else None)

    # ---------------- СЦЕНАРИИ ----------------
    def new_project(self, topic, row=None, quiet=False, lesson=None):
        """lesson=(key, №) — ролик по уроку программы (📚 Бағдарлама): урок запоминается за роликом."""
        if row is None:
            try:
                row = sheets.add_idea(topic, status="Сценарий")
            except Exception as e:
                log.warning("tracker: %s", e)
        pid = db.create(topic, row)
        tag = ""
        if lesson:
            curriculum.add_video(lesson[0], lesson[1], pid)
            tag = f"\n📚 {curriculum.label(*lesson)}"
        if not quiet:
            self.ui.send(f"🐆 Зерек пишет сценарий #{pid} «{topic}»… (около минуты){tag}")
        with self._task(f"Зерек пишет сценарий #{pid}"):
            return self._write_new(pid, topic, row, lesson)

    def _write_new(self, pid, topic, row, lesson):
        les = curriculum.of(pid) if lesson else None
        try:
            with agent.purpose(pid=pid):
                res = ideas.research(topic, (les or {}).get("title", ""))   # референсы: спрос, идея визуала
        except Exception as e:
            log.warning("референсы: %s", e)
            res = None
        if res:
            db.kv_set(f"research_of_{pid}", res)
        try:
            with agent.purpose(pid=pid):
                script, msgs = agent.write_script(topic, lesson=les, hint=" ".join((res or {}).get("visual") or []))
        except Exception as e:
            db.update(pid, stage="cancelled")
            self.ui.send(f"⚠️ #{pid}: агент не справился: {e}\nПодробно: /лог")
            return None
        self._stock(pid, script, msgs)
        self._fix_outro(script)
        mid = self.ui.send(agent.format_script(script, pid, ideas.research_text(res)), review_buttons(pid))
        db.update(pid, stage="review", script=script, messages=msgs, review_msg_id=mid)
        sheets.set_status(row, "Сценарий")
        self._note_missing(script)
        return pid

    # ---------------- АВТОКАДРЫ ИЗ ФОТОБАНКОВ (шаг 8б) ----------------
    def _stock(self, pid, script, msgs=None, quiet=False):
        """Заказы сценариста «stock:…» → кадры медиатеки (сценарий меняется на месте). В переписке — уже с номерами
        кадров, чтобы правка не заказывала то же самое заново. Никогда не оставляет stock:… в сценарии."""
        reqs = stock.requests_of(script)
        if not reqs and not stock.refs_in(script):
            script.pop("stock", None)
            return []
        if reqs and stock.enabled() and not quiet:
            self.ui.send(f"🖼 #{pid}: ищу кадры в фотобанках — " + ", ".join(r["what"] for r in reqs) + "… (≈ 1 мин)")
        try:
            with agent.purpose(pid=pid):
                rep = stock.resolve(script, pid)
        except Exception as e:
            log.warning("автокадры #%s: %s", pid, e)
            rep = stock.resolve(script, pid, search=False)
        if msgs and msgs[-1].get("role") == "assistant":
            msgs[-1] = {"role": "assistant", "content": json.dumps(script, ensure_ascii=False)}
        if rep and not quiet:
            self.ui.send(stock.report_text(pid, rep))
        return rep

    def toggle_stock(self, arg=""):
        a = (arg or "").strip().lower()
        on = True if a in ("вкл", "on", "да") else False if a in ("выкл", "off", "нет") else not stock.enabled()
        db.kv_set("stock_auto", on)
        src = "Pixabay и Wikimedia" if stock.pixabay_key() else "Wikimedia (для Pixabay — /ключ pixabay …)"
        self.ui.send("🖼 Автокадры из фотобанков: " + (f"включены — ищу в {src}." if on else
                     "выключены — где нужен реальный кадр, будет значок. /автокадры — включить."))

    def keys(self, arg=""):
        """/ключ — какие ключи фотобанков есть; /ключ pixabay <ключ> — сохранить; /ключ pixabay удалить."""
        parts = (arg or "").split()
        if len(parts) >= 1 and parts[0].lower() == "pixabay":
            val = parts[1].strip() if len(parts) > 1 else ""
            if val.lower() in ("удалить", "delete", "нет"):
                stock.save_key("PIXABAY_API_KEY", "")
                self.ui.send("🔑 Ключ Pixabay удалён. Кадры ищу только в Wikimedia.")
                return
            if not re.fullmatch(r"[A-Za-z0-9-]{20,80}", val):
                self.ui.send("🔑 Пример: /ключ pixabay 12345678-1a2b3c… — ключ со страницы "
                             "pixabay.com/api/docs (виден после входа в аккаунт).")
                return
            stock.save_key("PIXABAY_API_KEY", val)
            self.ui.send("🔑 Ключ Pixabay сохранён на сервере (сообщение с ключом удалила). Теперь кадры ищу "
                         "в Pixabay и Wikimedia.")
            return
        self.ui.send("🔑 Фотобанки для автокадров:\n"
                     f"• Pixabay — {'ключ есть ✅' if stock.pixabay_key() else 'ключа нет'} (фото и видео, лучшее качество)\n"
                     "• Wikimedia Commons — без ключа (только фото; CC BY — подпись автора сама попадёт в описание)\n"
                     "Ключ Pixabay бесплатный: зарегистрируйся на pixabay.com → открой pixabay.com/api/docs → "
                     "скопируй ключ → пришли боту: /ключ pixabay <ключ>.")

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

    def _plock(self, pid):
        """Замок ролика: правка автора и автопилот не пишут сценарий одновременно (иначе одна правка теряется)."""
        with self._rev_mutex:
            return self._plocks.setdefault(pid, threading.RLock())

    def revise(self, pid, request, mode="script", auto=False):
        """Правка ответом. mode: 'script' — на сценарий, 'preview'/'video' — правка анимации.
        Пока правка идёт, новые замечания к тому же ролику не теряются: копятся и выполняются следом ОДНОЙ правкой."""
        with self._rev_mutex:
            busy = pid in self._revising
            if busy:
                self._rev_pending.setdefault(pid, []).append((request, mode, auto))
            else:
                self._revising.add(pid)
        if busy:
            self.ui.send(f"📝 #{pid}: ещё делаю прошлую правку — это замечание выполню сразу после неё "
                         "(если их несколько — одной правкой).")
            return
        try:
            with self._task(f"правлю #{pid}"):
                while True:
                    with self._plock(pid):
                        self._revise(pid, request, mode, auto)
                    with self._rev_mutex:
                        pend = self._rev_pending.pop(pid, [])
                        if not pend:
                            self._revising.discard(pid)
                            return
                        request, mode, auto, rest = self._merge_remarks(pend)
                        if rest:
                            self._rev_pending[pid] = rest
        except BaseException:
            with self._rev_mutex:
                self._revising.discard(pid)
                lost = self._rev_pending.pop(pid, [])
            if lost:
                self.ui.send(f"⚠️ #{pid}: правка не удалась, следующие замечания ({len(lost)}) не выполнены — "
                             "пришли их ещё раз ответом на видео.")
            raise

    @staticmethod
    def _merge_remarks(pend):
        """Подряд идущие замечания одного вида (анимация / текст) — в одну просьбу; остальные — следующим кругом."""
        vis = lambda m: m in ("preview", "video")
        group = [pend[0]]
        for x in pend[1:]:
            if vis(x[1]) != vis(pend[0][1]):
                break
            group.append(x)
        rest = pend[len(group):]
        if len(group) == 1:
            return group[0] + (rest,)
        mode = "video" if any(m == "video" for _, m, _ in group) else group[0][1]
        req = "Несколько замечаний подряд — выполни ВСЕ:\n" + "\n".join(f"{i + 1}) {r}" for i, (r, _, _) in
                                                                       enumerate(group))
        return req, mode, all(a for _, _, a in group), rest

    def _revise(self, pid, request, mode="script", auto=False):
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
            rk = f"remarks_{pid}" if visual else f"tremarks_{pid}"
            with agent.purpose(pid=pid):
                script, msgs = agent.revise(p["messages"], (agent.VISUAL_PREFIX + request) if visual else request,
                                            p["script"], db.kv_get(rk, []) or [])
            db.kv_set(rk, ((db.kv_get(rk, []) or []) + [request])[-6:])
        except Exception as e:
            self.ui.send(f"⚠️ #{pid}: {e}\nПодробно: /лог")
            return
        self._stock(pid, script, msgs)
        self._fix_outro(script)
        self._note_missing(script)
        lr = script.pop("look_request", None)
        if lr:
            self.look_change(str(lr))
        # голос сохраняем для фраз, текст которых не изменился
        old, voices = p["script"]["scenes"], list(p["voices"] or [])
        new_voices = match_voices(old, voices, script["scenes"])
        had_voice = any(voices)
        was = p["stage"]
        held = False
        if was == "review":
            mid = self.ui.send(agent.format_script(script, pid), review_buttons(pid))
            db.update(pid, script=script, messages=msgs, review_msg_id=mid, voices=new_voices)
        elif was == "approved" or not all(new_voices):
            mid = self.ui.send(agent.format_script(script, pid), approved_buttons(pid))
            db.update(pid, stage="approved", script=script, messages=msgs, review_msg_id=mid, voices=new_voices)
            if had_voice and not all(new_voices):
                changed = ", ".join(str(i + 1) for i, x in enumerate(new_voices) if not x)
                sheets.set_status(p["row"], "Озвучка")
                self.ui.send(f"🎙 В #{pid} изменился текст фраз {changed} — перезапиши только их (кнопка ниже "
                             "или /запись). Остальной голос сохранён.", kb([("🎙 Перезаписать их", f"a|rec|{pid}")]))
        else:   # озвучен полностью, голос подходит — быстрое превью С ГОЛОСОМ, финал 1080p — кнопкой (аудит 08, шаг 1)
            mid = self.ui.send(agent.format_script(script, pid))
            db.update(pid, stage="voiced", script=script, messages=msgs, review_msg_id=mid, voices=new_voices)
            db.kv_set(f"hold_{pid}", True)        # финал ждёт «🏭 Собрать финал» (и после перезапуска тоже)
            self.ui.send(f"👀 #{pid}: голос прежний — сначала быстрое превью с голосом (2–4 минуты), тайминг как "
                         "в финале. Понравится — «🏭 Собрать финал» под ним (1080p, 10–25 минут).")
            held = True
        if visual:
            db.kv_set(f"last_remark_{pid}", request)
            if not auto:
                self._user_edit.add(pid)
            if not auto and not request.startswith("Исправь по замечаниям контролёра"):
                self.ui.send("📌 Если это пожелание для ВСЕХ роликов — запомню как правило, и повторять его не придётся.",
                             kb([("📌 Сделать правилом", f"a|rule|{pid}")]))
        if visual or held:
            self.preview(pid, quiet=held)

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
        self.ui.send(f"📦 Готово сценариев: {done}. Одобри нужные, потом /запись — запишем по одному: "
                     "фразы → видео → правки → следующий ролик.")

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

    # ---------------- СБОРНИК ПО УРОКУ (шаг 11) ----------------
    def lesson_finished(self, key, n):
        """Готовые Shorts урока (финал собран, файл на сервере) — по порядку создания."""
        return [p for p in curriculum.videos(key, n) if p["stage"] in ("ready", "published") and p.get("video")
                and os.path.exists(p["video"]) and not compilation.meta(p["id"])]

    def compilation_menu(self, arg=""):
        """/сборник — уроки, у которых есть готовые Shorts; /сборник 19 — сразу урок 19."""
        bs = curriculum.books()
        m = re.search(r"\d+", arg or "")
        if m and bs:
            self.comp_start(next(iter(bs)), int(m.group()))
            return
        rows, have = [], []
        for key, b in bs.items():
            for sec in b["sections"]:
                for ls in sec["lessons"]:
                    k = len(self.lesson_finished(key, ls["n"]))
                    if k:
                        have.append(f"{ls['n']}-сабақ — {k}")
                    if k >= 2:
                        rows.append([(f"📼 {ls['n']}. {ls['title']}"[:52] + f" · {k}", f"a|comp|{key}|{ls['n']}")])
        if not rows:
            self.ui.send("📼 Сборник по уроку — когда у урока есть готовые Shorts (минимум 2, лучше 3–4).\n"
                         + ("Сейчас готовых: " + ", ".join(have) if have else "Готовых Shorts по урокам пока нет.")
                         + "\nShorts по уроку — через /бағдарлама.")
            return
        self.ui.send("📼 Сборник по уроку: длинное видео 16:9 — вступление Зерека, связки между Shorts, итог для "
                     "домашки и мини-викторина. Новые фразы ты запишешь голосом (≈ 10 фраз).\n"
                     "Выбери урок (рядом — сколько готовых Shorts):", rows)

    def comp_start(self, key, n):
        b, sec, ls = curriculum.lesson(key, n)
        if not b:
            self.ui.send(f"📼 Урока {n} нет. /сборник — список.")
            return
        shorts = self.lesson_finished(key, n)[:5]
        if len(shorts) < 2:
            self.ui.send(f"📼 У {n}-сабақ готовых Shorts: {len(shorts)}. Для сборника нужно минимум 2 (лучше 3–4) — "
                         "сделай ещё через /бағдарлама.")
            return
        label = curriculum.label(key, n)
        pid = db.create(f"Сборник · {label} «{ls['title']}»", None)
        compilation.save_meta(pid, {"key": key, "n": n, "shorts": [p["id"] for p in shorts], "label": label,
                                    "title": ls["title"]})
        self.ui.send(f"📼 Зерек пишет сценарий сборника #{pid} ({label}): {len(shorts)} Shorts + вступление, связки, "
                     "итог, викторина… (1–2 минуты)")
        with self._task(f"Зерек пишет сценарий сборника #{pid}"):
            try:
                with agent.purpose(pid=pid):
                    script, msgs = agent.write_compilation(label, ls["title"], compilation.describe_shorts(shorts),
                                                           len(shorts))
            except Exception as e:
                db.update(pid, stage="cancelled")
                self.ui.send(f"⚠️ #{pid}: сценарий сборника не получился: {e}\nПодробно: /лог")
                return
            self._stock(pid, script, msgs)
        note = (f"📼 Сборник из Shorts {', '.join('#' + str(p['id']) for p in shorts)}. Фраз для записи: "
                f"{len(script['scenes'])} — вступление, связки «Келесі сұрақ!», итог, викторина (после вопроса — пауза "
                "«Ойлан!»), финал. Дальше как обычно: ✅ Одобрить → 🎙 запись → видео 16:9.")
        mid = self.ui.send(agent.format_script(script, pid, note), review_buttons(pid))
        db.update(pid, stage="review", script=script, messages=msgs, review_msg_id=mid)

    def _render_compilation(self, pid):
        """Сборник: связки — заводом (540×960), Shorts — готовые файлы; каждый кусок — в центр 16:9 с оформлением,
        склейка, таймкоды. В Telegram — копия до 48 МБ, полное качество — временной ссылкой с сервера."""
        p = db.get(pid)
        meta = compilation.meta(pid)
        shorts = [db.get(x) for x in meta["shorts"]]
        lost = [str(x) for x, sp in zip(meta["shorts"], shorts)
                if not sp or not sp.get("video") or not os.path.exists(sp["video"])]
        if lost:
            raise RuntimeError("на сервере нет видео Shorts " + ", ".join("#" + x for x in lost)
                               + " — пересобери их («🔁 Собрать ещё раз») или сделай сборник заново")
        need = compilation.expected(len(shorts))
        if len(p["script"]["scenes"]) != need:
            raise RuntimeError(f"в сценарии сборника {len(p['script']['scenes'])} фраз, а нужно {need} "
                               "(вступление, связки, итог, викторина, финал) — «🔄 Другой вариант» или правка")
        db.update(pid, stage="rendering")
        work = os.path.join(C.DATA, "build", f"{pid}-comp")
        shutil.rmtree(work, ignore_errors=True)
        os.makedirs(work, exist_ok=True)
        voices = list(p["voices"] or [])
        files = media.media_files(media.ids_in_script(p["script"]))
        music, limit = self.music_for(p), self.build_timeout(p, True)
        titles = [(sp["script"] or {}).get("title") or sp["topic"] for sp in shorts]
        parts, marks, t, t0 = [], [], 0.0, time.time()
        for k, (kind, idx, name) in enumerate(compilation.plan(len(shorts))):
            q = ""
            if name.endswith("-сұрақ"):
                i = int(name.split("-")[0]) - 1
                q, name = titles[i], f"{name}: {titles[i]}"
            if kind == "short":
                src = shorts[idx]["video"]
            else:
                scenes = ([dict(compilation.PAUSE_SCENE)] if kind == "pause"
                          else compilation.job_scenes(p["script"], voices, idx))
                job = {"title": f"{p['script']['title']} · {k + 1}", "chat_id": "", "quality": "draft", "quiet": True,
                       "music": music, "scenes": scenes, "media_files": files}
                jp = compilation.dump(job, os.path.join(work, f"job{k}.json"))
                src = os.path.join(work, f"g{k}.mp4")
                env = dict(os.environ, VIDEO_OUT=src, BUILD_DIR=os.path.join(work, f"b{k}"))
                r = subprocess.run(self._factory_cmd(jp, limit), cwd=C.ROOT, env=env, capture_output=True, text=True,
                                   timeout=limit + 90)
                if r.returncode != 0 or not os.path.exists(src):
                    logbuf.save_build(pid, "final", False, r.stdout, r.stderr, time.time() - t0,
                                      note=f"Сборник: кусок {k + 1} ({name}) не собрался.")
                    raise RuntimeError(f"кусок {k + 1} ({name}) не собрался: "
                                       + logbuf.reason(r.stderr or r.stdout or "завод не выдал видео"))
            bg = compilation.panel(os.path.join(work, f"bg{k}.png"), meta["label"], meta["title"],
                                   name.split(":")[0], q, seed=k)
            dst = compilation.to_16x9(src, bg, os.path.join(work, f"p{k}.mp4"))
            marks.append((t, name))
            parts.append(dst)
            t += compilation.duration(dst)
        final = os.path.join(C.VIDEOS_DIR, f"{pid}.mp4")
        compilation.concat(parts, final, work)
        logbuf.save_build(pid, "final", True, f"Сборник: {len(parts)} кусков, {compilation.ts(t)}", "",
                          time.time() - t0)
        if (db.get(pid) or {}).get("stage") != "rendering":     # пока собиралось — перезаписали фразу или отменили
            self.ui.send(f"ℹ️ #{pid}: сборник собран со старым вариантом — его не смотри.")
            shutil.rmtree(work, ignore_errors=True)
            return
        tc = compilation.timecodes(marks)
        meta.update(timecodes=tc, duration=round(t, 1))
        compilation.save_meta(pid, meta)
        cap = (f"📼 #{pid} «{p['script']['title']}» — сборник 16:9, {compilation.ts(t)}.\n"
               "В Telegram — копия для просмотра (больше 50 МБ бот прислать не может); полное качество — по ссылке.")
        btns = {"inline_keyboard": [[{"text": "📤 Публикация", "callback_data": f"a|pubpack|{pid}"},
                                     {"text": "🔁 Переозвучить фразу", "callback_data": f"a|redolist|{pid}"}]]}
        vmid = self._send_video(final, cap, btns, name=f"sbornik-{pid}.mp4")
        db.update(pid, stage="ready", video=final, **({"video_msg_id": vmid} if vmid else {}))
        link = dl.link(final, f"gylym-sbornik-{pid}.mp4")
        self.ui.send(f"📼 #{pid} готов: {compilation.ts(t)}, {os.path.getsize(final) / 1e6:.0f} МБ.\n"
                     + (f"⬇️ Полное качество для YouTube (ссылка живёт 48 часов, открой на телефоне):\n{link}\n"
                        if link else "⬇️ Ссылку на полное качество сделать не вышло (причина — /лог). Файл на сервере: "
                                     f"{final} — забрать с компьютера (WinSCP, папка /opt/gylym/data/videos).\n")
                     + f"\nТаймкоды (уже в описании пакета публикации):\n{tc}",
                     kb([("📤 Публикация", f"a|pubpack|{pid}"), ("📨 Ссылка ещё раз", f"a|complink|{pid}")]))
        shutil.rmtree(work, ignore_errors=True)

    def comp_link(self, pid):
        p = db.get(pid)
        if not p or not p.get("video") or not os.path.exists(p["video"]):
            self.ui.send(f"⚠️ #{pid}: файла сборника на сервере нет.")
            return
        link = dl.link(p["video"], f"gylym-sbornik-{pid}.mp4")
        self.ui.send(f"⬇️ #{pid}, полное качество (48 часов):\n{link}" if link else
                     f"⚠️ Ссылку сделать не вышло (/лог). Файл: {p['video']}")

    # ---------------- ШКОЛЬНАЯ ПРОГРАММА (📚 Бағдарлама, шаг 8) ----------------
    STAGE_RU = {"writing": "пишется", "review": "сценарий", "approved": "одобрен", "voiced": "озвучен",
                "rendering": "собирается", "ready": "готов", "published": "опубликован"}

    def program(self, arg=""):
        """/бағдарлама — классы и предметы; /бағдарлама 19 — сразу урок 19 (если программа одна или первая)."""
        bs = curriculum.books()
        if not bs:
            self.ui.send("📚 Программ пока нет. Пришли Claude фото оглавления учебника — он добавит её обновлением.")
            return
        m = re.fullmatch(r"\s*(\d{1,3})\s*", arg or "")
        if m:
            key = next(iter(bs))
            if curriculum.lesson(key, int(m.group(1)))[0]:
                self.program_lesson(key, int(m.group(1)))
            else:
                self.ui.send(f"📚 В «{curriculum.name(bs[key])}» нет урока {m.group(1)}.")
            return
        if len(bs) == 1:
            self.program_book(next(iter(bs)))
            return
        rows = [[(f"📘 {curriculum.name(b)}", f"a|cur|{k}")] for k, b in bs.items()]
        self.ui.send("📚 Бағдарлама — темы роликов по школьной программе. Выбери класс и предмет:", rows)

    def program_book(self, key):
        b = curriculum.book(key)
        if not b:
            self.program()
            return
        rows = []
        for s in b["sections"]:
            k = sum(curriculum.count(key, ls["n"]) for ls in s["lessons"])
            rows.append([(f"{s['n']}. {curriculum.short(s['title'])}" + (f" · 🎬{k}" if k else ""),
                          f"a|cursec|{key}|{s['n']}")])
        if len(curriculum.books()) > 1:
            rows.append([("⬅️ Другой предмет", "a|cur|")])
        rows.append([("✨ Өз тақырыбым — своя тема", "a|owntopic|0")])
        self.ui.send(f"📚 {curriculum.name(b)} — выбери раздел.\n"
                     "Учебник — только компас: по уроку Зерек предложит 3 неожиданных вопроса из жизни.\n"
                     "🎬N — сколько роликов по разделу уже сделано.", rows)

    def program_section(self, key, sn):
        b = curriculum.book(key)
        s = curriculum.section(b, sn) if b else None
        if not s:
            self.program_book(key)
            return
        rows = []
        for ls in s["lessons"]:
            k = curriculum.count(key, ls["n"])
            t = f"{ls['n']}. {ls['title']}" + (" ⭐" if ls.get("star") else "") + (f" · 🎬{k}" if k else "")
            rows.append([(t[:60], f"a|curles|{key}|{ls['n']}")])
        rows.append([("⬅️ Разделы", f"a|cur|{key}")])
        notes = [f"{ls['n']} — {ls['note']}" for ls in s["lessons"] if ls.get("note")]
        self.ui.send(f"📚 {curriculum.name(b)} · {s['title']}\nВыбери урок. ⭐ — самые «шортсовые» темы, "
                     "🎬N — роликов уже сделано." + ("\nНе для Shorts: " + "; ".join(notes) if notes else ""), rows)

    def program_lesson(self, key, n, more=False):
        """Урок → 3 неожиданных вопроса (Claude) → кнопка «🎬 Этот» → обычный путь сценария."""
        b, s, ls = curriculum.lesson(key, n)
        if not b:
            self.ui.send("📚 Такого урока нет. /бағдарлама")
            return
        done = curriculum.videos(key, n)
        offered = db.kv_get(f"lesson_q:{key}-{n}") or []
        if offered and not more:
            qs = offered[-3:]
        else:
            if not more:
                self.ui.send(f"📚 {n}-сабақ «{ls['title']}» — Зерек придумывает 3 вопроса из жизни… (≈ 20 с)")
            avoid = [p["topic"] for p in done] + [q["kk"] for q in offered]
            try:
                qs = curriculum.questions(key, n, avoid[-30:])
            except Exception as e:
                self.ui.send(f"⚠️ Вопросы по уроку не получились: {e}\nПодробно: /лог",
                             kb([("🔁 Ещё раз", f"a|curmore|{key}|{n}")]))
                return
            db.kv_set(f"lesson_q:{key}-{n}", (offered + qs)[-30:])
        t = [f"📚 {curriculum.label(key, n)} · «{ls['title']}»"]
        if done:
            t.append(f"Роликов по уроку: {len(done)} — " + "; ".join(
                f"#{p['id']} «{p['topic']}» ({self.STAGE_RU.get(p['stage'], p['stage'])})" for p in done[:4]))
        t.append("")
        for i, q in enumerate(qs, 1):
            t.append(f"{i}. {q['kk']}\n   {q['ru']}" + (f"\n   💡 {q['idea']}" if q.get("idea") else ""))
        t.append("\nВыбери вопрос — Зерек напишет сценарий. Свой вопрос — ОТВЕТЬ на это сообщение текстом.")
        rows = [[(f"🎬 {i}", f"a|curq|{key}|{n}|{i - 1}") for i in range(1, len(qs) + 1)],
                [("🔄 Другие 3", f"a|curmore|{key}|{n}"), ("⬅️ Уроки", f"a|cursec|{key}|{s['n']}")]]
        if len(self.lesson_finished(key, n)) >= 2:
            rows.append([("📼 Сборник урока (16:9)", f"a|comp|{key}|{n}")])
        mid = self.ui.send("\n".join(t), rows)
        if mid:
            db.kv_set(f"lesson_ask_{mid}", {"key": key, "n": n, "qs": qs})

    def program_pick(self, key, n, i, msg_id=None):
        """Кнопка «🎬 i» — вопросы берём из того самого сообщения (после «🔄 Другие 3» старые кнопки не путаются)."""
        a = self.lesson_ask(msg_id) if msg_id else None
        qs = (a or {}).get("qs") or (db.kv_get(f"lesson_q:{key}-{n}") or [])[-3:]
        if not (0 <= i < len(qs)):
            self.ui.send("📚 Этот список вопросов устарел — открываю урок заново.")
            self.program_lesson(key, n)
            return
        self.new_project(qs[i]["kk"], lesson=(key, n))

    def lesson_ask(self, msg_id):
        return db.kv_get(f"lesson_ask_{msg_id}")

    def program_own(self, msg_id, text):
        """Ответ на сообщение с вопросами урока: свой вопрос (или номер 1–3)."""
        a = self.lesson_ask(msg_id)
        text = (text or "").strip()
        if not a or not text:
            return
        if re.fullmatch(r"[1-3]", text) and len(a.get("qs") or []) >= int(text):
            self.new_project(a["qs"][int(text) - 1]["kk"], lesson=(a["key"], a["n"]))
        else:
            self.new_project(text, lesson=(a["key"], a["n"]))

    # ---------------- КНОПКИ СЦЕНАРИЯ ----------------
    def approve(self, pid):
        p = db.get(pid)
        if not p or p["stage"] not in ("review", "approved"):
            return
        db.update(pid, stage="approved")
        self._prefill_outro(db.get(pid))
        sheets.set_status(p["row"], "Озвучка")
        self._remember_good(p)
        if self.session():
            self.ui.send(f"👍 #{pid} одобрен. Запишем его, когда закончим с текущим роликом.")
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
                     "Когда будешь готова — /запись. Записываем по одному ролику: фразы → видео → правки → следующий.")

    def cancel(self, pid):
        p = db.get(pid)
        if p:
            db.update(pid, stage="cancelled")
            sheets.set_status(p["row"], "Идея")
            s = self.session()
            if s and s.get("pid") == pid:          # записывали как раз его — запись закончилась вместе с ним
                db.kv_set("session", None)
            elif s and pid in (s.get("queue") or []):
                s["queue"].remove(pid)
                db.kv_set("session", s)
            self.ui.send(f"❌ #{pid} отменён, тема вернулась в идеи.")

    # ---------------- ЗАПИСЬ ГОЛОСА ----------------
    # По ОДНОМУ ролику: все фразы ролика → сборка → видео и проверка → правки → «🎙 Следующий ролик».
    # К следующему ролику запись сама не переходит: раньше готовое видео первого с замечаниями приходило
    # посреди записи второго, и правки первого обрывали запись второго (29.11).
    def session(self):
        """Текущая запись: {"queue": [ролик], "pid": ролик, "idx": какую фразу ждём} или None."""
        return db.kv_get("session")

    # ---------- Постоянная концовка: записать один раз, подставлять во все ролики ----------
    def _fix_outro(self, script):
        """Последняя сцена-концовка — ровно текст сохранённой концовки (её голос уже записан)."""
        o = db.kv_get("outro") or {}
        sc = (script or {}).get("scenes") or []
        if o.get("text") and sc and sc[-1].get("template") == "outro":
            sc[-1]["voice"] = o["text"]
        return script

    def _prefill_outro(self, p):
        """Голос сохранённой концовки — в последнюю фразу ролика, если её текст совпадает и она ещё не записана."""
        o = db.kv_get("outro") or {}
        if not p or not o.get("file_id") or not p.get("script"):
            return p
        sc = p["script"]["scenes"]
        voices = list(p["voices"] or [])
        while len(voices) < len(sc):
            voices.append(None)
        i = len(sc) - 1
        if i >= 0 and not voices[i] and voice_key(sc[i].get("voice")) == voice_key(o["text"]):
            voices[i] = {k: o[k] for k in ("file_id", "duration", "secs") if o.get(k)}
            db.update(p["id"], voices=voices)
            return db.get(p["id"])
        return p

    def outro(self, arg=""):
        """/концовка — постоянная последняя фраза: показать; /концовка #20 — взять из ролика; /концовка выкл."""
        a = (arg or "").strip().lower()
        m = re.search(r"(\d+)", a)
        if a in ("выкл", "off", "нет", "удалить", "сброс"):
            db.kv_set("outro", None)
            self.ui.send("🗑 Постоянная концовка выключена: сценарист снова пишет последнюю фразу сам, её записываешь "
                         "каждый раз.")
            return
        if m:
            return self.set_outro(int(m.group(1)))
        o = db.kv_get("outro") or {}
        if o.get("text"):
            self.ui.send(f"📌 Постоянная концовка: «{o['text']}» ({o.get('secs') or o.get('duration')} с, из #{o.get('pid')}).\n"
                         "Сценарист ставит её последней фразой, голос подставляется сам — записывать не нужно.\n"
                         "Сменить: запиши новую концовку в любом ролике и нажми «📌 Это постоянная концовка» "
                         "(или /концовка #номер). Выключить: /концовка выкл")
        else:
            self.ui.send("📌 Постоянной концовки пока нет. Возьми её из уже записанного ролика: /концовка #20 — "
                         "или после записи последней фразы нажми «📌 Это постоянная концовка».")

    def set_outro(self, pid):
        """Последняя фраза ролика pid и её голос — постоянная концовка всех новых роликов."""
        p = db.get(pid)
        sc = (p or {}).get("script", {}) or {}
        sc = sc.get("scenes") or []
        v = (p or {}).get("voices") or []
        if not sc or len(v) < len(sc) or not v[len(sc) - 1]:
            self.ui.send(f"ℹ️ У #{pid} последняя фраза ещё не записана — концовку взять неоткуда.")
            return
        last, take = sc[-1], v[len(sc) - 1]
        if last.get("template") != "outro":
            self.ui.send(f"ℹ️ Последняя сцена #{pid} — не концовка (шаблон «{last.get('template')}»).")
            return
        db.kv_set("outro", {"text": last["voice"], "pid": pid,
                            **{k: take[k] for k in ("file_id", "duration", "secs") if take.get(k)}})
        n = 0
        for x in db.list_stage("review", "approved"):     # уже написанные сценарии — тоже с этой концовкой
            if x["script"] and x["script"]["scenes"] and x["script"]["scenes"][-1].get("template") == "outro":
                s2 = self._fix_outro(x["script"])
                db.update(x["id"], script=s2)
                if x["stage"] == "approved":
                    self._prefill_outro(db.get(x["id"]))
                n += 1
        self.ui.send(f"📌 Постоянная концовка: «{last['voice']}».\nТеперь сценарист ставит её последней фразой во всех "
                     "роликах, а твой голос подставляется сам — записывать её больше не нужно."
                     + (f" Уже применена к сценариям, ждущим записи или одобрения: {n}." if n else "")
                     + "\n/концовка — посмотреть, /концовка выкл — выключить.")

    def _missing(self, p):
        v = p["voices"] or []
        for i in range(len(p["script"]["scenes"])):
            if i >= len(v) or not v[i]:
                return i
        return None

    def to_record(self, first_pid=None):
        """Одобренные ролики в порядке записи: выбранный кнопкой → который записывали последним →
        уже начатые (часть фраз есть) → по номеру."""
        last = db.kv_get("rec_last")
        return sorted(db.list_stage("approved"),
                      key=lambda p: (p["id"] != first_pid, p["id"] != last, not any(p["voices"] or []), p["id"]))

    def building(self, exclude=None):
        """Ролик, чей финал стоит в очереди сборки или собирается прямо сейчас (кроме exclude), или None."""
        with self.renders.mutex:
            pids = [it[0] for it in self.renders.queue if it[1] == "final"]
        act = self.active
        if act and act[1] == "final":
            pids.insert(0, act[0])
        for pid in pids:
            p = db.get(pid) if pid != exclude else None
            if p and p["stage"] in ("voiced", "rendering"):
                return p
        return None

    def _queue_final(self, pid):
        """Финал — в очередь сборки, если его там ещё нет (иначе после «🔁» ролик собирался бы дважды)."""
        with self.renders.mutex:
            if any(it[0] == pid and it[1] == "final" for it in self.renders.queue):
                return
        self.renders.put((pid, "final"))

    def next_row(self, pid=None):
        """Кнопка «🎙 Следующий ролик», если ещё есть одобренные ролики для записи (кроме pid)."""
        n = sum(1 for p in db.list_stage("approved") if p["id"] != pid)
        return [(f"🎙 Следующий ролик (ждут записи: {n})", f"a|recnext|{pid or 0}")] if n else None

    def start_recording(self, first_pid=None, force=False):
        """/запись, «🎙 Записать сейчас», «🎙 Следующий ролик» — фразы ОДНОГО ролика.
        Пока собирается видео другого ролика — сначала доводим его (force — записать всё равно)."""
        todo = self.to_record(first_pid)
        fp = db.get(first_pid) if first_pid else None
        if fp and fp["stage"] != "approved":       # старая кнопка «🎙» под роликом, который уже не ждёт записи
            nxt = self.next_row(first_pid)
            why = {"review": "ещё не одобрен", "cancelled": "отменён"}.get(fp["stage"], "уже озвучен")
            self.ui.send(f"ℹ️ #{first_pid} {why}." + (" Записать следующий ролик?" if nxt else ""),
                         kb(nxt) if nxt else None)
            return
        if not todo:
            self.ui.send("Нет одобренных сценариев для записи. /пакет 7 или /shorts Тема")
            return
        p = todo[0]
        b = self.building(exclude=p["id"])
        if b and not force:
            self.ui.send(f"⏳ Сейчас собирается видео #{b['id']} «{b['script']['title']}». Сначала закончим с ним: "
                         "пришлю видео и проверку, под ней будет «🎙 Следующий ролик».\n"
                         "Так видео и замечания не придут посреди записи.",
                         kb([(f"🎙 Всё равно записать #{p['id']} сейчас", f"a|recforce|{p['id']}")]))
            return
        db.kv_set("session", {"queue": [p["id"]], "pid": None, "idx": None})
        n = len(p["script"]["scenes"])
        have = sum(1 for v in (p["voices"] or []) if v)
        rest = len(todo) - 1
        self.ui.send(f"🎙 Записываем #{p['id']} «{p['script']['title']}»: фраз {n}"
                     + (f", записано {have}" if have else "") + ".\n"
                     "Отвечай голосовым на каждую фразу. Неудачный дубль — кнопка «🔁» под ним.\n"
                     "После последней фразы соберу видео. Следующий ролик — когда закончим с этим"
                     + (f" (ждут записи ещё {rest})" if rest else "") + ". Пауза — /стоп."
                     + (f"\n⚠️ Видео #{b['id']} придёт посреди записи — правь его после." if b else ""))
        self._next()

    def stop_recording(self):
        db.kv_set("session", None)
        self.ui.send("⏸ Запись на паузе. Продолжить: /запись")

    def _next(self):
        """Попросить следующую неозвученную фразу текущего ролика. К другому ролику запись сама не переходит."""
        s = self.session()
        if not s:
            return
        q = s.get("queue") or ([s["pid"]] if s.get("pid") else [])
        p = db.get(q[0]) if q else None
        if not p or p["stage"] != "approved":
            db.kv_set("session", None)
            return
        p = self._prefill_outro(p)
        i = self._missing(p)
        if i is None:                        # всё уже записано — сразу на сборку
            self._voiced(p)
            return
        db.kv_set("session", {"queue": [p["id"]], "pid": p["id"], "idx": i})
        db.kv_set("rec_last", p["id"])
        sc = p["script"]["scenes"]
        self.ui.send(f"🎙 #{p['id']} «{p['script']['title']}» — фраза {i + 1}/{len(sc)}:\n\n«{sc[i]['voice']}»")

    def _voiced(self, p):
        """Все фразы ролика записаны: на сборку. Запись на этом останавливается — сначала доводим этот ролик."""
        pid = p["id"]
        db.update(pid, stage="voiced")
        sheets.set_status(p["row"], "Монтаж")
        db.kv_set("session", None)
        self._queue_final(pid)
        n = sum(1 for x in db.list_stage("approved") if x["id"] != pid)
        self.ui.send(f"🏭 #{pid} озвучен полностью — собираю видео 1080p (обычно 10–25 минут). Пришлю его с проверкой "
                     "контролёра — поправим, если нужно.\n"
                     + (f"Следующий ролик запишем после: кнопка «🎙 Следующий ролик» будет под проверкой "
                        f"(ждут записи: {n})." if n else "Больше одобренных роликов для записи нет."))

    def _not_waiting(self):
        """Голосовое, когда фразу не просили: сказать, что сейчас происходит и что дальше."""
        b = self.building()
        if b:
            self.ui.send(f"⏳ Сейчас я не жду озвучку: собирается видео #{b['id']} «{b['script']['title']}» — "
                         "этот голос никуда не записала.\nСначала закончим с ним: пришлю видео и проверку, "
                         "под ней будет «🎙 Следующий ролик».")
            return
        todo = self.to_record()
        if todo:
            self.ui.send("Сейчас я не жду озвучку — этот голос никуда не записала.",
                         kb([(f"🎙 Записать #{todo[0]['id']} «{todo[0]['script']['title'][:30]}»",
                              f"a|rec|{todo[0]['id']}")]))
        else:
            self.ui.send("Сейчас я не жду озвучку. Одобренных роликов для записи нет: /пакет 7 или /shorts Тема")

    def on_voice(self, file_id, duration):
        s = self.session()
        p = db.get(s["pid"]) if s and s.get("pid") is not None else None
        if not p or p["stage"] in ("cancelled", "published"):
            if s:
                db.kv_set("session", None)
            self._not_waiting()
            return
        pid, idx = p["id"], s["idx"]
        if duration < 1:
            self.ui.send("⚠️ Слишком коротко, запиши ещё раз.")
            return
        voices = list(p["voices"] or [])
        while len(voices) < len(p["script"]["scenes"]):
            voices.append(None)
        lvl, secs = self._take(file_id)
        voices[idx] = {"file_id": file_id, "duration": duration, **({"secs": secs} if secs else {})}
        words = len(p["script"]["scenes"][idx]["voice"].split())
        notes = []
        if duration > words * 0.9 + 4:
            notes.append("длинновато — можно бодрее")
        if lvl:
            notes.append(lvl)
        note = f" ({'; '.join(notes)})" if notes else ""
        db.update(pid, voices=voices)
        row = [(f"🔁 Перезаписать", f"a|redo|{pid}|{idx}")]
        sc = p["script"]["scenes"]
        saved = db.kv_get("outro") or {}
        if idx == len(sc) - 1 and sc[idx].get("template") == "outro" and \
                voice_key(saved.get("text")) != voice_key(sc[idx].get("voice")):
            row.append(("📌 Это постоянная концовка", f"a|outro|{pid}"))
        self.ui.send(f"✅ #{pid} фраза {idx + 1} принята{note}", kb(row))
        p = db.get(pid)
        if self._missing(p) is None:
            self._voiced(p)                  # ролик озвучен — на сборку; следующий ролик сам не начинается
        else:
            self._next()

    def _take(self, file_id):
        """Скачать дубль (сохраняется в data/voices — завод потом не качает его из Telegram), проверить громкость
        (тихо / перегруз) и точную длину. Ошибки сети — молча пропускаем: завод скачает сам. → (замечание, секунды)."""
        import requests
        dst = voice_file(file_id)
        try:
            if not os.path.exists(dst):
                api = f"https://api.telegram.org/bot{C.TELEGRAM_BOT_TOKEN}"
                path = requests.get(f"{api}/getFile", params={"file_id": file_id}, timeout=20).json()["result"]["file_path"]
                data = requests.get(f"https://api.telegram.org/file/bot{C.TELEGRAM_BOT_TOKEN}/{path}", timeout=30).content
                if not data:
                    raise ValueError("пустой файл")
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                with open(dst + ".part", "wb") as f:
                    f.write(data)
                os.replace(dst + ".part", dst)
        except Exception as e:
            log.warning("дубль не скачался: %s", e)
            return "", None
        secs = None
        try:
            out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", dst],
                                 capture_output=True, text=True, timeout=30).stdout.strip()
            secs = round(float(out), 2) if out and float(out) > 0 else None
        except Exception as e:
            log.warning("длина дубля: %s", e)
        try:
            lvl = review.voice_take_check(dst)
        except Exception as e:
            log.warning("take level: %s", e)
            lvl = ""
        return lvl, secs

    def _take_level(self, file_id):
        """Старое имя (для совместимости): только замечание о громкости."""
        return self._take(file_id)[0]

    def redo(self, pid, idx):
        p = db.get(pid)
        if not p:
            return
        voices = list(p["voices"] or [])
        if idx < len(voices):
            voices[idx] = None
        if p["stage"] == "rendering":
            self.ui.send(f"ℹ️ Видео #{pid} уже собирается со старым дублем — его не смотри: "
                         "после перезаписи соберу заново.")
        db.update(pid, voices=voices, stage="approved")
        db.kv_set("session", {"queue": [pid], "pid": None, "idx": None})     # пишем этот ролик (по одному)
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
            d = {"template": sc["template"], "sub": sc["voice"], "params": sc.get("params", {}), "audio_file_id": ""}
            if v and v.get("file_id"):
                # голос — и в превью (тайминг как в финале); файл с сервера, если бот его уже скачал
                local = voice_file(v["file_id"])
                if os.path.exists(local):
                    d["audio_path"] = local
                else:
                    d["audio_file_id"] = v["file_id"]
            elif preview:
                rate = self._speech_rate()
                if rate:                     # тайминг превью по твоему реальному темпу речи
                    d["dur"] = round(0.5 + rate * len(sc["voice"]), 2)
            if sc.get("transition"):
                d["transition"] = sc["transition"]
            if sc.get("media"):
                d["media"] = sc["media"]
            scenes.append(d)
        title = p["script"]["title"]
        files = media.media_files(media.ids_in_script(p["script"]))
        music = self.music_for(p)
        cache = {"scene_cache": bool(db.kv_get("scene_cache", False)), "cache_dir": self.SCENE_CACHE}
        if preview:
            # превью не отправляет видео само: сначала его проверит контролёр (и автопилот, если включён)
            return {"title": title, "chat_id": "", "quality": "draft", "music": music,
                    "quiet": True, "scenes": scenes, "media_files": files, **cache}
        # финал завод тоже не отправляет: отправляет бот — с таймаутом, повторами и сжатием больше 48 МБ
        return {"title": title, "chat_id": "", "quality": "final", "quiet": True, "scenes": scenes,
                "media_files": files, "music": music, **cache}

    SCENE_CACHE = os.path.join(C.DATA, "scene_cache")

    def scene_cache(self, arg=""):
        """/кэш — кэш сцен: вкл / выкл / очистить. При правке пересобираются только изменённые сцены."""
        a = (arg or "").strip().lower()
        if a in ("вкл", "on", "1", "да", "включить"):
            db.kv_set("scene_cache", True)
        elif a in ("выкл", "off", "0", "нет", "выключить"):
            db.kv_set("scene_cache", False)
        elif a in ("очистить", "clear", "сброс"):
            shutil.rmtree(self.SCENE_CACHE, ignore_errors=True)
            self.ui.send("🧹 Кэш сцен очищен — следующие видео соберутся целиком.")
            return
        on = bool(db.kv_get("scene_cache", False))
        size = n = 0
        if os.path.isdir(self.SCENE_CACHE):
            for f in os.listdir(self.SCENE_CACHE):
                if f.endswith(".mp4"):
                    n += 1
                    size += os.path.getsize(os.path.join(self.SCENE_CACHE, f))
        self.ui.send("♻️ Кэш сцен: " + ("ВКЛЮЧЁН — при правке пересобираются только изменённые сцены, остальные "
                                       "берутся готовыми (финал после правки одной сцены — в разы быстрее)."
                                       if on else "выключен — каждое видео собирается целиком.")
                     + f"\nВ кэше: {n} сцен, {size / 1e6:.0f} МБ (неиспользуемые удаляются через 10 дней)."
                     + "\n/кэш вкл · /кэш выкл · /кэш очистить"
                     + ("\nЕсли на стыках сцен что-то не так — /кэш выкл и пришли Claude /лог сборка." if on else ""))

    def _final_msg(self, pid, title):
        """Подпись и кнопки под финальным видео."""
        return (f"✅ #{pid} «{title}» — финал 1080p.\n"
                "🎨 Правка анимации — ответь на это видео текстом (голос сохранится).",
                {"inline_keyboard": [
                    [{"text": "📤 Публикация", "callback_data": f"a|pubpack|{pid}"},
                     {"text": "📷 Кадры", "callback_data": f"a|shots|{pid}"}],
                    [{"text": "🔁 Переозвучить фразу", "callback_data": f"a|redolist|{pid}"},
                     {"text": "✅ Опубликовано", "callback_data": f"a|pub|{pid}"}]]})

    def build_timeout(self, p, preview):
        """Сколько ждать завод, с: по длине ролика (голос или текст), с запасом на 2 слабых ядра сервера."""
        secs, voices = 0.0, list(p["voices"] or [])
        for i, sc in enumerate(p["script"]["scenes"]):
            v = voices[i] if i < len(voices) else None
            if v and take_secs(v):
                secs += take_secs(v)
            else:
                secs += 0.45 * len(str(sc.get("voice", "")).split()) + 1
            secs += 0.4                                        # переход
        t = 300 + secs * 10 if preview else 600 + secs * 30
        return int(max(600, min(1500, t)) if preview else max(1200, min(3600, t)))

    def _factory_cmd(self, job_path, limit):
        """Завод с пониженным приоритетом (бот отвечает, пока идёт сборка) и с жёстким пределом времени:
        timeout убивает всю группу процессов (manim, ffmpeg), а не только python."""
        cmd = [sys.executable, "-m", "factory.render", job_path]
        if shutil.which("timeout"):
            cmd = ["timeout", "--kill-after=30", str(int(limit))] + cmd
        if shutil.which("nice"):
            cmd = ["nice", "-n", "10"] + cmd
        return cmd

    def music_for(self, p):
        """Музыка ролика: выбранная по умолчанию (/музыка) или настроение, которое выбрал сценарист."""
        default = db.kv_get("music_default", "auto") or "auto"
        if default != "auto":
            return default
        return (p.get("script") or {}).get("music") or "auto"

    def _speech_rate(self):
        """Секунд на символ по уже записанным фразам (после ускорения и обрезки пауз ≈ ×0.88)."""
        secs = chars = 0
        for p in db.list_stage("voiced", "rendering", "ready", "published")[-15:]:
            for sc, v in zip(p["script"]["scenes"], p["voices"] or []):
                if v and take_secs(v):
                    secs += take_secs(v)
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
            except Exception as e:
                log.error("сборка #%s (%s) упала:\n%s", pid, kind, traceback.format_exc())
                why = (f"сборка шла дольше {int(e.timeout or 1800) // 60} минут и остановлена"
                       if isinstance(e, subprocess.TimeoutExpired) else f"{type(e).__name__}: {e}")
                again = None
                if kind == "final" and (db.get(pid) or {}).get("stage") == "rendering":
                    db.update(pid, stage="voiced")    # иначе ролик навсегда «на сборке»: ни пересборки, ни правок
                    again = kb([("🔁 Собрать ещё раз", f"a|rebuild|{pid}")])
                self.ui.send(f"❌ #{pid}: сборка упала: {why[:300]}\nПодробно: /лог и /лог сборка {pid}", again)
            finally:
                self.active = None
                self.renders.task_done()

    def _review_worker(self):
        """Проверка готовых превью (Claude 30–90 с) — пока она идёт, сборка следующего видео не ждёт."""
        while True:
            pid, out, job_done, warnings, rnd, made, work = self.reviews.get()
            try:
                self.after_preview(pid, out, job_done, warnings, rnd, made=made)
            except Exception:
                log.error("проверка превью #%s упала:\n%s", pid, traceback.format_exc())
                self.ui.send(f"⚠️ #{pid}: проверка превью не удалась — подробно /лог.",
                             kb([("🔁 Превью ещё раз", f"a|preview|{pid}")]))
            finally:
                shutil.rmtree(work, ignore_errors=True)
                self.reviews.task_done()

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
        if (pid, "preview") in self.queued:
            if not quiet:      # задание читает сценарий в момент сборки — эта правка в нём будет
                self.ui.send(f"⏳ Превью #{pid} уже в очереди — соберу его сразу с этой правкой.")
            return
        if auto_round == 0 and self.active == (pid, "preview"):
            if not quiet:      # собирается старая версия: её не покажу, сразу соберу новую (after_preview)
                self.ui.send(f"⏳ Превью #{pid} сейчас собирается со старой версией — его не пришлю, "
                             "сразу соберу новое с этой правкой.")
            return
        if auto_round == 0:
            db.kv_set(f"auto_log_{pid}", [])
        self.queued.add((pid, "preview"))
        self.renders.put((pid, "preview", auto_round))
        if quiet:
            return
        with self.renders.mutex:
            wait = next((i for i, it in enumerate(self.renders.queue) if it[0] == pid and it[1] == "preview"), 0)
        wait += 1 if self.active else 0
        rounds = self.autopilot_rounds() if p["stage"] in ("review", "approved") else 0
        voiced = any(p["voices"] or [])
        self.ui.send(f"👀 Собираю превью #{pid} " + ("с голосом (2–4 минуты" if voiced else "без голоса (1–3 минуты")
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
            if compilation.meta(pid):                 # сборник по уроку — своя сборка 16:9 (шаг 11)
                return self._render_compilation(pid)
            db.kv_set(f"hold_{pid}", None)
            db.update(pid, stage="rendering")
        # Своя папка на каждую сборку. Раньше имя было {pid}-{kind}, и параллельная сборка
        # или закончившаяся проверка превью того же ролика стирала папку вместе с job.json
        # («сборка упала: FileNotFoundError ... job.json», 21.12.2026).
        work = os.path.join(C.DATA, "build", f"{pid}-{kind}-{uuid.uuid4().hex[:8]}")
        os.makedirs(work, exist_ok=True)
        job_path = os.path.join(work, "job.json")
        made = self.build_print(p)          # с какой версией сценария и голоса собираем
        json.dump(self._job(p, preview), open(job_path, "w", encoding="utf-8"), ensure_ascii=False)
        out = os.path.join(work, "preview.mp4") if preview else os.path.join(C.VIDEOS_DIR, f"{pid}.mp4")
        env = dict(os.environ, VIDEO_OUT=out, BUILD_DIR=os.path.join(work, "b"))
        limit = self.build_timeout(p, preview)
        t0 = time.time()
        try:
            r = subprocess.run(self._factory_cmd(job_path, limit), cwd=C.ROOT, env=env,
                               capture_output=True, text=True, timeout=limit + 90)
        except subprocess.TimeoutExpired as e:
            dec = lambda x: x.decode("utf-8", "replace") if isinstance(x, bytes) else (x or "")
            logbuf.save_build(pid, kind, False, dec(e.stdout), dec(e.stderr), time.time() - t0,
                              note=f"Остановлено: дольше {limit // 60} мин.")
            raise
        if r.returncode in (124, 137) and time.time() - t0 >= limit - 5:      # остановил timeout
            logbuf.save_build(pid, kind, False, r.stdout, r.stderr, time.time() - t0,
                              note=f"Остановлено: дольше {limit // 60} мин.")
            raise subprocess.TimeoutExpired(cmd="factory.render", timeout=limit)
        m = re.search(r"TG_MSG_ID=(\d+)", r.stdout or "")
        ok = r.returncode == 0 and os.path.exists(out)
        logbuf.save_build(pid, kind, ok, r.stdout, r.stderr, time.time() - t0)
        warnings = self._factory_warnings(os.path.join(work, "b", "warnings.json"))
        job_done = os.path.join(work, "b", "job.json")
        if ok and preview:
            if self._rworker.is_alive():      # контролёр и автопилот — своим потоком (аудит 08, шаг 5г)
                self.reviews.put((pid, out, job_done, warnings, auto_round, made, work))
            else:
                self.after_preview(pid, out, job_done, warnings, auto_round, made=made)
                shutil.rmtree(work, ignore_errors=True)
        elif ok:
            now = (db.get(pid) or {}).get("stage")
            if now in ("approved", "voiced", "cancelled"):
                # пока собиралось, фразу перезаписали («🔁») или ролик отменили — это видео уже устарело
                log.info("сборка #%s устарела (этап %s) — не сохраняю", pid, now)
                self.ui.send(f"ℹ️ #{pid} отменён — это видео не сохраняю." if now == "cancelled" else
                             f"ℹ️ #{pid}: видео выше собрано со старым дублем — его не смотри. "
                             + ("Новое уже собирается." if now == "voiced" else
                                "Соберу заново, как только запишешь фразу."))
                shutil.rmtree(work, ignore_errors=True)
                return
            vmid = int(m.group(1)) if m else None
            if not vmid:                       # отправляет бот: таймаут, повторы, больше 48 МБ — пережать
                cap, markup = self._final_msg(pid, p["script"]["title"])
                vmid = self._send_video(out, cap, markup, name=f"gylym-{pid}.mp4")
                if not vmid:
                    self.ui.send(f"⚠️ #{pid}: видео собрано, но в Telegram не ушло ({self.last_send_error[:200]}). "
                                 "Оно сохранено на сервере.", kb([("📨 Отправить ещё раз", f"a|resend|{pid}")]))
            db.update(pid, stage="ready", video=out, **({"video_msg_id": vmid} if vmid else {}))
            media.mark_used(media.ids_in_script(p["script"]), pid)
            self.check_video(pid, out, job_done, kind, warnings)
            shutil.rmtree(work, ignore_errors=True)
        else:
            why = logbuf.reason(r.stderr or r.stdout) if r.returncode != 0 else "завод не выдал видеофайл"
            log.warning("сборка #%s (%s) не удалась: %s", pid, kind, why)
            more = f"\nПодробно: /лог сборка {pid}"
            if preview:
                self.ui.send(f"❌ #{pid}: превью не собралось.\nПричина: {why}{more}",
                             kb([("🔁 Превью ещё раз", f"a|preview|{pid}")]))
            else:
                if (db.get(pid) or {}).get("stage") == "rendering":   # не «approved» после «🔁» во время сборки
                    db.update(pid, stage="voiced")
                self.ui.send(f"❌ #{pid}: ошибка сборки.\nПричина: {why}{more}",
                             kb([("🔁 Собрать ещё раз", f"a|rebuild|{pid}")]))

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

    TG_LIMIT = 48 * 1000 * 1000        # Telegram принимает от бота видео до 50 МБ — с запасом
    SEND_WAITS = (10, 30)              # паузы между попытками отправки, с
    last_send_error = ""

    def _shrink(self, path):
        """Видео больше 48 МБ → пережать (сначала качество, потом 720p). Возвращает путь (или исходный)."""
        out = path
        for i, vf in enumerate(("", "scale=-2:1280,")):
            dst = os.path.splitext(path)[0] + f"_tg{i}.mp4"
            dur = max(1.0, review.duration(path))
            kbps = max(1500, int(self.TG_LIMIT * 8 * 0.9 / dur / 1000) - 160)
            r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", path, "-vf", vf + "format=yuv420p",
                                "-c:v", "libx264", "-preset", "veryfast", "-b:v", f"{kbps}k",
                                "-maxrate", f"{kbps}k", "-bufsize", f"{kbps * 2}k",
                                "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", dst],
                               capture_output=True, text=True, timeout=1200)
            if r.returncode == 0 and os.path.exists(dst):
                out = dst
                if os.path.getsize(dst) <= self.TG_LIMIT:
                    break
        return out

    def _send_video(self, path, caption, markup=None, name="preview.mp4"):
        """sendVideo с таймаутом и повторами (сеть, 429, 5xx). Больше 48 МБ — пережать. → message_id или None
        (причина — self.last_send_error)."""
        import requests
        self.last_send_error = ""
        try:
            if os.path.getsize(path) > self.TG_LIMIT:
                log.warning("видео %s — %.0f МБ, пережимаю для Telegram", path, os.path.getsize(path) / 1e6)
                path = self._shrink(path)
        except Exception as e:
            log.warning("пережать видео: %s", e)
        data = {"chat_id": C.TELEGRAM_CHAT_ID, "caption": caption[:1000], "supports_streaming": "true"}
        if markup:
            data["reply_markup"] = json.dumps(markup)
        for attempt in range(len(self.SEND_WAITS) + 1):
            retry = True
            try:
                with open(path, "rb") as f:
                    r = requests.post(f"https://api.telegram.org/bot{C.TELEGRAM_BOT_TOKEN}/sendVideo", data=data,
                                      files={"video": (name, f)}, timeout=(20, 600)).json()
                if r.get("ok"):
                    return r["result"]["message_id"]
                self.last_send_error = str(r.get("description") or "Telegram не принял")
                code = int(r.get("error_code") or 0)
                retry = code == 429 or code >= 500
            except Exception as e:
                self.last_send_error = str(e)
            log.warning("sendVideo (попытка %d): %s", attempt + 1, self.last_send_error)
            if not retry or attempt >= len(self.SEND_WAITS):
                break
            self._sleep(self.SEND_WAITS[attempt])
        return None

    def resend(self, pid):
        """«📨 Отправить ещё раз» — готовое видео с сервера в чат."""
        p = db.get(pid)
        if not p or not p.get("video") or not os.path.exists(p["video"]):
            self.ui.send(f"⚠️ #{pid}: видео на сервере нет — «🔁 Собрать ещё раз».",
                         kb([("🔁 Собрать ещё раз", f"a|rebuild|{pid}")]) if p and p["stage"] in ("voiced", "ready")
                         else None)
            return
        cap, markup = self._final_msg(pid, p["script"]["title"])
        vmid = self._send_video(p["video"], cap, markup, name=f"gylym-{pid}.mp4")
        if vmid:
            db.update(pid, video_msg_id=vmid)
        else:
            self.ui.send(f"⚠️ #{pid}: снова не ушло ({self.last_send_error[:200]}).",
                         kb([("📨 Отправить ещё раз", f"a|resend|{pid}")]))

    def after_preview(self, pid, video, job_path, warnings, rnd=0, made=None):
        """Превью собрано: контролёр смотрит; автопилот исправляет важное сам; автору — готовый результат."""
        p = db.get(pid)
        if made and p and self.build_print(p) != made:
            # пока собиралось, пришла правка (или новый дубль): это превью устарело — не проверяем и не шлём
            log.info("превью #%s устарело — собираю заново", pid)
            if p["stage"] in ("review", "approved", "voiced", "ready"):
                self.ui.send(f"🔄 #{pid}: превью собралось до последней правки — не показываю, собираю заново с ней.")
                self._requeue_preview(pid)
            return
        rounds = self.autopilot_rounds()
        if pid in self._user_edit:            # после правки автора — не больше 1 круга (аудит 08, шаг 5а)
            rounds = min(rounds, 1)
        res = self._review(pid, video, job_path, warnings, focus=db.kv_get(f"focus_{pid}") if rnd else None)
        if res is not None and not review.important(res) and not res.get("ai_failed") and db.kv_get("review_ai", True):
            db.kv_set(f"review_ok_{pid}", self.vis_hash(db.get(pid)["script"]))   # финал с той же картинкой — без ИИ
        fixable = res is not None and review.fixable(res)
        now = sorted({i["scene"] for i in review.important(res or {}) if i.get("scene")})
        if rnd == 0:
            db.kv_set(f"auto_scenes_{pid}", [])
        elif fixable and now and set(now) <= set(db.kv_get(f"auto_scenes_{pid}") or []):
            fixable = False                   # круг не помог тем же сценам — дальше решает автор (шаг 5б)
            log.info("автопилот #%s: сцены %s не исправились — отдаю автору", pid, now)
        if fixable and rnd < rounds and p and p["stage"] in ("review", "approved"):
            db.kv_set(f"auto_scenes_{pid}", now)
            log_ = db.kv_get(f"auto_log_{pid}", []) or []
            log_ += [f"круг {rnd + 1}, " + (f"сцена {i['scene']}: " if i.get("scene") else "")
                     + str(i.get("problem") or "") for i in review.short_list(res)][:4]
            db.kv_set(f"auto_log_{pid}", log_)
            self.ui.send(f"🤖 #{pid}: контролёр нашёл важное ({len(review.important(res))}) — исправляю сам, "
                         f"круг {rnd + 1} из {rounds}…")
            fixed = self._silent_fix(pid, review.fix_request(res), made=made)
            if fixed is None:            # пока контролёр смотрел, автор прислала правку — проверка уже не про то
                self.ui.send(f"🔄 #{pid}: пришла твоя правка — собираю превью заново с ней.")
                self._requeue_preview(pid)
                return
            if fixed:
                self.preview(pid, auto_round=rnd + 1, quiet=True)
                return
        # отправляем превью автору
        self._user_edit.discard(pid)
        p = db.get(pid)
        full = p["stage"] in ("voiced", "ready") and self._missing(p) is None
        nxt = ([{"text": "✅ Одобрить", "callback_data": f"a|approve|{pid}"}] if p["stage"] == "review" else
               [{"text": "🎙 Записать", "callback_data": f"a|rec|{pid}"}] if p["stage"] == "approved" else
               [{"text": "🏭 Собрать финал", "callback_data": f"a|final|{pid}"}] if full else [])
        some = any(p["voices"] or [])
        cap = (f"👀 Превью #{pid} «{p['script']['title']}» — "
               + ("с голосом, тайминг как в финале (540p).\n" if full else
                  "голос там, где уже записан; остальное — тайминг примерный.\n" if some else
                  "без голоса, тайминг примерный.\n")
               + "🎨 Правка анимации — ОТВЕТЬ на это видео текстом своими словами: что убрать, добавить, увеличить, "
               "когда появиться, что во что превратиться."
               + ("\n🏭 Всё хорошо — «Собрать финал» (1080p, 10–25 минут)." if full else ""))
        mid = self._send_video(video, cap, {"inline_keyboard": [nxt]} if nxt else None)
        if mid:
            db.update(pid, preview_msg_id=mid)
        else:
            self.ui.send(f"⚠️ #{pid}: превью собрано, но Telegram его не принял (причина — /лог). "
                         "Правку можно написать ответом на сценарий.",
                         kb([("🔁 Превью ещё раз", f"a|preview|{pid}")]))
        fixed = db.kv_get(f"auto_log_{pid}", []) or []
        self._show_review(pid, res, "preview", fixed)

    def _silent_fix(self, pid, request, made=None):
        """Правка анимации без сообщений автору (для автопилота). Текст фраз не меняется.
        made — отпечаток версии, которую смотрел контролёр: если ролик с тех пор изменился — None (не правим)."""
        with self._plock(pid):
            p = db.get(pid)
            if made and p and self.build_print(p) != made:
                return None
            return self.__silent_fix(pid, request)

    def __silent_fix(self, pid, request):
        p = db.get(pid)
        try:
            with agent.purpose("автопилот", pid):
                script, msgs = agent.revise(p["messages"], agent.VISUAL_PREFIX + request, p["script"],
                                            db.kv_get(f"remarks_{pid}", []) or [])
            db.kv_set(f"focus_{pid}", getattr(agent.LAST_CHANGED, "n", None))   # контролёр смотрит их в первую очередь
        except Exception as e:
            log.warning("autofix: %s", e)
            return False
        self._stock(pid, script, msgs, quiet=True)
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
    @staticmethod
    def vis_hash(script):
        """Отпечаток картинки ролика (сцены без текста фраз): совпал с проверенным превью — финал глазами не смотрим."""
        import hashlib
        vis = [{k: v for k, v in sc.items() if k != "voice"} for sc in (script or {}).get("scenes", [])]
        return hashlib.sha1(json.dumps(vis, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]

    @staticmethod
    def build_print(p):
        """Отпечаток того, из чего собирается видео: сцены целиком (с текстом) и дубли голоса."""
        import hashlib
        voices = [(v or {}).get("file_id") for v in (p.get("voices") or [])]
        raw = json.dumps([(p.get("script") or {}).get("scenes", []), voices], ensure_ascii=False, sort_keys=True)
        return hashlib.sha1(raw.encode()).hexdigest()[:16]

    def _requeue_preview(self, pid):
        """Превью — ещё раз в очередь (из потока сборки: обычный preview() считает его «уже собирается»)."""
        if (pid, "preview") in self.queued:
            return
        if self._rworker.is_alive() and self.active == (pid, "preview"):
            return                            # проверка идёт своим потоком, а новое превью уже собирается
        db.kv_set(f"auto_log_{pid}", [])
        self.queued.add((pid, "preview"))
        self.renders.put((pid, "preview", 0))

    def _review(self, pid, video, job_path, warnings=None, final=False, focus=None):
        p = db.get(pid)
        try:
            job = json.load(open(job_path, encoding="utf-8")) if job_path and os.path.exists(job_path) else None
            tpath = os.path.join(os.path.dirname(job_path or ""), "timing.json")
            if job is not None and os.path.exists(tpath):     # настоящие границы сцен от завода (аудит 08, шаг 4)
                try:
                    job["_starts"] = json.load(open(tpath, encoding="utf-8")).get("starts")
                except Exception as e:
                    log.warning("timing.json: %s", e)
            use_ai = db.kv_get("review_ai", True)
            same = final and use_ai and db.kv_get(f"review_ok_{pid}") == self.vis_hash(p["script"])
            with agent.purpose(pid=pid):
                res = review.review(video, p["script"], job, use_ai=use_ai and not same, warnings=warnings,
                                    focus=focus)
            if same:
                res["summary"] = ("Картинка та же, что в проверенном превью — Claude повторно не смотрел (экономия). "
                                  + res.get("summary", "")).strip()
            return res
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
            text = ("🤖 Автопилот нашёл и поправил анимацию (это было ДО исправления):\n"
                    + "\n".join(f"• {x}" for x in fixed[:6])
                    + "\nПревью выше — уже исправленное. Ниже — проверка исправленного:\n\n" + text)
        btns = None
        if review.important(res):
            if rnd <= 3:
                btns = kb([("🛠 Исправить по замечаниям", f"a|autofix|{pid}"), ("👌 Оставить", f"a|keep|{pid}")])
            else:   # не гоняться за идеалом бесконечно — решает автор
                text += "\n\nЭто уже 4-я проверка. Если ролик понятен — смело одобряй."
        nxt = self.next_row(pid) if kind == "final" else None
        if nxt:            # готовое видео: следующий ролик — только когда автор закончит с этим
            btns = (btns or []) + [nxt]
            text += "\n\nЗакончишь с этим роликом — «🎙 Следующий ролик»."
        self.ui.send(text, btns)

    def check_video(self, pid, video, job_path, kind, warnings=None):
        """Автопроверка готового видео: технические замеры + взгляд Claude на раскадровку."""
        res = self._review(pid, video, job_path, warnings, final=kind == "final")
        if res is None:                          # проверка не сработала — следующий ролик всё равно предложить
            nxt = self.next_row(pid)
            if nxt:
                self.ui.send(f"🎬 #{pid} готов (проверка не сработала — посмотри сама). Закончишь с ним — "
                             "«🎙 Следующий ролик».", kb(nxt))
            return
        self._show_review(pid, res, kind)

    def keep(self, pid):
        """«👌 Оставить» под проверкой: замечания не исправляем; дальше — что логично для этого этапа."""
        p = db.get(pid) if pid else None
        stage = p["stage"] if p else ""
        nxt = (self.next_row(pid) if stage in ("ready", "published") else
               [("🎙 Записать", f"a|rec|{pid}")] if stage == "approved" else
               [("✅ Одобрить", f"a|approve|{pid}")] if stage == "review" else None)
        self.ui.send(f"👌 Хорошо, #{pid} оставляю как есть." if p else "👌 Хорошо, оставляю как есть.",
                     kb(nxt) if nxt else None)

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
                  "\nОтветь JSON: {\"changes\": [{\"key\": ключ, \"value\": новое значение строкой}], "
                  "\"comment\": \"что сделал, по-русски, коротко\"}. "
                  "Меняй только то, о чём просят; «крупнее/побольше» — примерно на 20–30%. "
                  "Если просьбу нельзя выполнить этими настройками — changes пустой, а в comment объясни.")
        schema = {"type": "object", "properties": {
            "changes": {"type": "array", "items": {"type": "object", "properties": {
                "key": {"type": "string", "enum": list(LOOK.SPEC)}, "value": {"type": "string"}},
                "required": ["key", "value"]}},
            "comment": {"type": "string"}}, "required": ["changes", "comment"]}
        try:
            ans = agent.call_claude_json([{"role": "user", "content": request}], system=system, max_tokens=4000,
                                         model=agent.HAIKU,
                                         schema=schema, what="вид")
            raw = ans.get("changes") or {}
            if isinstance(raw, list):                  # [{key, value}] → {key: value}
                raw = {str(x.get("key")): x.get("value") for x in raw if isinstance(x, dict)}
        except Exception as e:
            self.ui.send(f"⚠️ Не понял просьбу про вид: {e}\nПодробно: /лог")
            return
        ch = LOOK.clean(raw if isinstance(raw, dict) else {})
        if not ch:
            self.ui.send("🎨 Ничего не поменял. " + str(ans.get("comment", "")))
            return
        new = dict(cur, **ch)
        LOOK.save({k: v for k, v in new.items() if v != LOOK.SPEC[k][0]})
        diff = "\n".join(f"• {LOOK.SPEC[k][3]}: {cur[k]} → {v}" for k, v in ch.items())
        self.ui.send(f"🎨 Готово:\n{diff}\n{ans.get('comment', '')}\nДействует со следующего превью/видео. "
                     "/вид — все настройки, /вид сброс — вернуть как было.")

    def rebuild(self, pid, text=None):
        p = db.get(pid)
        if p and p["stage"] in ("voiced", "ready") and self._missing(p) is None:
            db.kv_set(f"hold_{pid}", None)
            db.update(pid, stage="voiced")
            self._queue_final(pid)
            self.ui.send(text or f"🏭 #{pid} снова на сборке.")
        elif p and p["stage"] == "rendering":
            self.ui.send(f"⏳ #{pid} уже собирается.")
        elif p:
            self.ui.send(f"ℹ️ #{pid}: финал собрать нельзя — " + (
                "не все фразы записаны (/запись)." if p["stage"] in ("approved", "voiced", "ready") else
                {"review": "сценарий ещё не одобрен.", "published": "ролик уже опубликован.",
                 "cancelled": "ролик отменён."}.get(p["stage"], f"этап {p['stage']}.")))

    def build_final(self, pid):
        """«🏭 Собрать финал» под превью с голосом (после правки готового видео)."""
        self.rebuild(pid, f"🏭 #{pid}: собираю финал 1080p (обычно 10–25 минут) — пришлю с проверкой.")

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
            nxt = self.next_row(pid)
            self.ui.send(f"🎉 #{pid} отмечен как опубликованный.", kb(nxt) if nxt else None)

    def queue_summary(self):
        def line(p):
            hold = " — ждёт «🏭 Собрать финал»" if p["stage"] == "voiced" and db.kv_get(f"hold_{p['id']}") else ""
            return f"#{p['id']} {p['script']['title'] if p['script'] else p['topic']}{hold}"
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
        """Свободный текст → тема в трекер + спрос и идея визуала по похожим роликам (вместо списка «топ-3»)."""
        self.ui.send(f"🔎 Проверяю тему «{topic}»…")
        try:
            res = ideas.research(topic)
        except Exception as e:
            log.warning("референсы: %s", e)
            res = None
        found = ideas.research_text(res) if res else ideas.competition(topic)
        refs = "\n".join(f"• {r['title']} — {r['views']:,} просм. {r['url']}".replace(",", " ")
                         for r in (res or {}).get("refs", []))
        rel = ideas.evaluate(topic)
        row = sheets.add_idea(topic, rel, (found + ("\n" + refs if refs else ""))[:1500])
        self.ui.send(f"✅ В трекере: «{topic}»\n\n{found}" + (f"\nПохожие:\n{refs}" if refs else "")
                     + f"\n\nОценка:\n{rel}", kb([("🎬 Сделать Shorts", f"a|new|{row}")]))

    def own_topic(self):
        """«✨ Өз тақырыбым» — своя тема (сезон, праздник, вопрос ребёнка): ответом — сразу сценарий."""
        mid = self.ui.send("✨ Өз тақырыбым — своя тема не из учебника: вопрос ребёнка, сезон, праздник (Наурыз), "
                           "затмение…\nОТВЕТЬ на это сообщение темой — Зерек сразу напишет сценарий "
                           "(и посмотрит, как такое показывают в похожих роликах).")
        if mid:
            db.kv_set(f"own_topic_{mid}", True)

    def own_topic_ask(self, msg_id):
        return bool(msg_id and db.kv_get(f"own_topic_{msg_id}"))

    # ---------------- МЕДИАТЕКА (/кадры) ----------------
    def on_media(self, kind, file_id, ext, size=0, caption="", reply_to=None, msg_id=None):
        """Фото/видео от Галы: скачать, описать глазами Claude, положить в медиатеку (по очереди, в фоне)."""
        if size and size > media.MAX_TG:
            self.ui.send(f"⚠️ Файл {size / 1e6:.0f} МБ — Telegram не даёт боту скачать больше 20 МБ.\n"
                         "Видео: обрежь до 5–15 секунд или отправь обычным видео (не файлом) — Telegram его сожмёт.")
            return
        iid = db.inbox_add(kind, file_id, ext, caption or "", reply_to, msg_id)   # переживёт перезапуск
        self.media_q.put((kind, file_id, ext, caption or "", reply_to, msg_id, iid))

    # какие кадры стоят за сообщением: ответ на него текстом = подпись/поправка автора к кадрам
    def _remember_msg(self, msg_id, ids):
        if msg_id and ids:
            db.kv_set(f"media_msg_{msg_id}", list(ids))

    def media_for_msg(self, msg_id):
        return db.kv_get(f"media_msg_{msg_id}") if msg_id else None

    YES = ("да", "ага", "ок", "окей", "ok", "okay", "верно", "все верно", "всё верно", "правильно", "точно", "так",
           "хорошо", "отлично", "супер", "норм", "нормально", "иә", "иа", "дұрыс", "жарайды", "👍", "✅", "+", "да верно",
           "да, верно", "да правильно", "да, правильно", "все так", "всё так")

    def _batch_for(self, ids):
        """Кнопка «🎬 Ролик из этих кадров» для любых кадров (создаём пачку на лету)."""
        n = (db.kv_get("mbatch_n", 0) or 0) + 1
        db.kv_set("mbatch_n", n)
        db.kv_set(f"mbatch_{n}", list(ids))
        return kb([("🎬 Ролик из этих кадров", f"a|frommedia|{n}")])

    def media_note(self, msg_id, text):
        """Гала ответила на сообщение о кадре: «это метель, а не туман» → её слова — главное о кадре, Claude смотрит заново.
        «Да», «верно», «👍» — это согласие: ничего не меняем."""
        import re as _re
        ids = self.media_for_msg(msg_id) or []
        nums = [int(x) for x in _re.findall(r"#(\d+)", text)]
        if nums:
            ids = [i for i in nums if media.get(i)]
            text = _re.sub(r"#\d+", "", text).strip(" ,.:—-")
        if not ids:
            return
        clean = text.strip().lower().strip(" .!)")
        if not clean or clean in self.YES:
            self.ui.send("👍 Хорошо, кадр описан верно.", self._batch_for(ids))
            return
        for i in ids:
            if media.get(i):
                media.update(i, caption=text.strip())        # последняя подпись — главная (не копим «да; ок; …»)
        self.describe_again(ids, head="📷 Поправила:", note=True)

    def _media_worker(self):
        import time as _t
        while True:
            item = self.media_q.get()
            iid = item[6] if len(item) > 6 else None
            try:
                db.inbox_tried(iid)
                self._media_one(*item)
            except Exception as e:
                log.error("кадр не сохранился:\n%s", traceback.format_exc())
                db.inbox_del(iid)
                self.ui.send(f"⚠️ Кадр не сохранился: {e}\nПодробно: /лог")
                self._shots_resume()
            finally:
                self.media_q.task_done()
            if self.media_q.empty():
                _t.sleep(2)
                if self.media_q.empty():
                    self._flush_media()

    def _media_one(self, kind, file_id, ext, caption, reply_to, msg_id=None, iid=None):
        try:
            m = media.ingest(file_id, kind, ext, caption)
        except Exception as e:
            err = str(e)
            if "too big" in err:
                raise RuntimeError("файл больше 20 МБ — Telegram не отдаёт его боту. Видео покороче или обычным видео (не файлом).")
            if ext in (".heic", ".heif"):
                raise RuntimeError("фото в формате HEIC не открылось. Пришли его обычным фото (не файлом) или в iPhone: "
                                   "Настройки → Камера → Форматы → «Наиболее совместимые».")
            raise
        try:
            media.describe(m)
            m = media.get(m["id"])
        except Exception as e:
            log.warning("describe #%s: %s", m["id"], traceback.format_exc())
            mid = self.ui.send(f"⚠️ Кадр #{m['id']} сохранён, но Claude не смог его описать: {str(e)[:300]}\n"
                               f"Повторить: /кадры описать {m['id']}. Или ответь на это сообщение, что на кадре.")
            self._remember_msg(mid, [m["id"]])
        self._remember_msg(msg_id, [m["id"]])          # ответ на своё же видео текстом — тоже подпись
        ask = db.kv_get(f"shot_ask_{reply_to}") if reply_to else None
        if ask:
            db.inbox_del(iid)
            self._attach_shot(ask["pid"], ask["scene"], m)
            return
        if reply_to:
            p, _ = db.by_any_msg(reply_to)
            if p:
                db.inbox_del(iid)
                self._attach_shot(p["id"], None, m)
                return
        db.inbox_set(iid, state="done", mid=m["id"])      # в медиатеке; сводка — после пачки (или после перезапуска)
        self.media_batch.append(m["id"])

    def describe_again(self, ids, head="📷 Описала:", note=False):
        """Повторно описать кадры (если в первый раз Claude не справился или автор дала подпись)."""
        done, failed = [], []
        for i in ids:
            m = media.get(i)
            if not m:
                continue
            try:
                media.describe(m, author=note)
                done.append(media.short(media.get(i)))
            except Exception as e:
                log.warning("describe again #%s: %s", i, traceback.format_exc())
                failed.append(f"#{i}: {str(e)[:200]}")
        ok_ids = [i for i in ids if media.get(i)]
        if not done and not failed:                  # кадры уже удалены — пустое сообщение Telegram не примет
            self.ui.send("Этих кадров уже нет в медиатеке. /кадры — список.")
            return
        mid = self.ui.send((head + "\n" + "\n".join("• " + d for d in done) if done else "") +
                           ("\n⚠️ Не получилось:\n" + "\n".join(failed) if failed else ""),
                           self._batch_for(ok_ids) if done else None)
        self._remember_msg(mid, ids)

    def _flush_media(self):
        ids, self.media_batch = self.media_batch, []
        if not ids:
            return
        n = (db.kv_get("mbatch_n", 0) or 0) + 1
        db.kv_set("mbatch_n", n)
        db.kv_set(f"mbatch_{n}", ids)
        lines = []
        for i in ids:
            m = media.get(i)
            if not m:
                continue
            note = []
            q = (m["info"] or {}).get("quality", "")
            if q and q != "ок":
                note.append(q)
            if (m["info"] or {}).get("faces"):
                note.append("крупно лица — лучше открыткой")
            if m["kind"] == "video" and (m.get("dur") or 0) > 40:
                note.append("длинное — возьму кусок")
            lines.append("• " + media.short(m) + (f" ⚠️ {', '.join(note)}" if note else ""))
        rows = [[("🎬 Ролик из этих кадров", f"a|frommedia|{n}")]]
        if any(not (media.get(i) or {}).get("info") for i in ids):
            rows.append([("🔁 Описать заново", f"a|mdesc|{n}")])
        mid = self.ui.send(f"📷 В медиатеке ({len(lines)}):\n" + "\n".join(lines) +
                           "\n\nНе так понял кадр — ответь на это сообщение, что на нём. "
                           "Зерек подхватит эти кадры, когда тема подойдёт. Или сразу:", rows)
        self._remember_msg(mid, ids)
        db.inbox_del(mids=ids)                 # сводка ушла — из «входящих» убираем

    def media_list(self, arg=""):
        parts = arg.split()
        if parts and parts[0].lower() in ("описать", "describe") and len(parts) > 1:
            self.describe_again([int(x.lstrip("#")) for x in parts[1:] if x.lstrip("#").isdigit()])
            return
        if parts and parts[0].lower() in ("удалить", "delete", "del") and len(parts) > 1:
            done = [x for x in parts[1:] if x.lstrip("#").isdigit() and media.delete(int(x.lstrip("#")))]
            self.ui.send(("🗑 Удалила: " + ", ".join("#" + x.lstrip("#") for x in done)) if done else "Таких кадров нет.")
            return
        if parts and parts[0].lstrip("#").isdigit():
            m = media.get(int(parts[0].lstrip("#")))
            if not m:
                self.ui.send("Такого кадра нет.")
                return
            if len(parts) > 1:                  # «/кадры 1 метель на трассе» — подпись к кадру
                self._remember_msg(-m["id"], [m["id"]])
                self.media_note(-m["id"], " ".join(parts[1:]))
                return
            i = m["info"] or {}
            mid = self.ui.send(f"{media.short(m)}\n{i.get('what', '')}\n"
                         + (f"Идеи: {'; '.join(i.get('ideas', [])[:3])}\n" if i.get("ideas") else "")
                         + (f"Было в роликах: {', '.join('#' + str(x) for x in m['used'])}" if m["used"] else "Ещё не использован.")
                         + "\n\nНе так? Ответь на это сообщение, что на кадре, — учту.")
            self._remember_msg(mid, [m["id"]])
            return
        items = media.recent(16)
        if not items:
            self.ui.send("📷 Медиатека пустая. Пришли боту фото или видео (можно с подписью) — я запомню.\n/памятка — как снимать.")
            return
        path = os.path.join(C.DATA, "contact.jpg")
        try:
            media.contact_sheet(items, path)
            send_photo = getattr(self.ui, "photo", None)
            if send_photo:
                send_photo(path, "📷 Последние кадры")
        except Exception as e:
            log.warning("contact sheet: %s", e)
        self.ui.send("📷 Медиатека (последние):\n" + "\n".join("• " + media.short(m) for m in items) +
                     "\n\n/кадры 12 — подробно, /кадры удалить 12 — убрать.")

    def new_from_media(self, n, hint=""):
        ids = db.kv_get(f"mbatch_{n}") or []
        ids = [i for i in ids if media.get(i)]
        if not ids:
            self.ui.send("Этих кадров уже нет в медиатеке.")
            return
        for i in ids:                       # без описания сценарист не поймёт, что на кадре — пробуем описать ещё раз
            m = media.get(i)
            if m and not m.get("info"):
                try:
                    media.describe(m)
                except Exception as e:
                    log.warning("describe before script #%s: %s", i, e)
                    self.ui.send(f"⚠️ Кадр #{i} не описался ({str(e)[:200]}). Пишу сценарий по подписи — "
                                 "в следующий раз добавь к видео пару слов, что на нём.")
        self.ui.send(f"🐆 Зерек смотрит кадры {', '.join('#' + str(i) for i in ids)} и придумывает вопрос… (около минуты)")
        pid = db.create("Ролик из кадров " + ", ".join("#" + str(i) for i in ids))
        try:
            with agent.purpose(pid=pid):
                script, msgs = agent.write_from_media(ids, hint)
        except Exception as e:
            db.update(pid, stage="cancelled")
            self.ui.send(f"⚠️ #{pid}: агент не справился: {e}\nПодробно: /лог")
            return
        self._stock(pid, script, msgs)
        row = None
        try:
            row = sheets.add_idea(script.get("title", "Ролик из кадров"), status="Сценарий")
        except Exception as e:
            log.warning("tracker: %s", e)
        self._fix_outro(script)
        mid = self.ui.send(agent.format_script(script, pid), review_buttons(pid))
        db.update(pid, stage="review", script=script, messages=msgs, review_msg_id=mid, topic=script.get("title", ""),
                  row=row)
        self._note_missing(script)

    def shots(self, pid):
        """«📷 Кадры»: по сообщению на сцену — Гала отвечает на него фото/видео."""
        p = db.get(pid)
        if not p or not p["script"]:
            return
        sc = p["script"]["scenes"]
        try:
            with agent.purpose(pid=pid):
                ideas_ = agent.shot_ideas(p["script"])
        except Exception as e:
            log.warning("shot ideas: %s", e)
            ideas_ = []
        ideas_ += [""] * (len(sc) - len(ideas_))
        self.ui.send(f"📷 #{pid}: реальные кадры к сценам.\nОТВЕТЬ фото или видео на сообщение нужной сцены (можно несколько, "
                     "можно номер из медиатеки, например «#12»). Где кадр не нужен — пропускай.\n"
                     "Анимация переделается ОДИН раз — когда пришлёшь все кадры и нажмёшь «✅ Встроить все».")
        for i, s_ in enumerate(sc):
            t = f"#{pid} · сцена {i + 1}/{len(sc)}\n«{s_['voice']}»\n" + (f"💡 {ideas_[i]}" if ideas_[i] else "(можно без кадра)")
            mid = self.ui.send(t)
            if mid:
                db.kv_set(f"shot_ask_{mid}", {"pid": pid, "scene": i})
        n = self._shots_count(pid)
        self._shots_button(pid, f"#{pid}: когда ВСЕ кадры на месте — жми кнопку (кнопка всегда под последним сообщением о кадрах)."
                           + (f"\nУже прикреплено: {n}." if n else ""))

    def shot_ask(self, msg_id):
        return db.kv_get(f"shot_ask_{msg_id}")

    def attach_existing(self, ask, text):
        """Ответ «#12» на сообщение сцены — взять кадр из медиатеки."""
        import re as _re
        nums = [int(x) for x in _re.findall(r"#?(\d+)", text)]
        if not nums:
            self.ui.send("Чтобы взять кадр из медиатеки — ответь его номером, например «#12» (/кадры — список). "
                         "Новое фото или видео — просто пришли ответом на это сообщение.")
            return
        got = [media.get(x) for x in nums]
        got = [m for m in got if m]
        if not got:
            self.ui.send("Таких кадров нет в медиатеке. /кадры — список.")
            return
        for m in got:
            self._attach_shot(ask["pid"], ask["scene"], m)

    def _attach_shot(self, pid, scene, m):
        """Кадр к сцене только запоминаем. Встраиваем все разом — по одной кнопке (анимация переделывается один раз)."""
        sh = db.kv_get(f"shots_{pid}") or {"scenes": {}, "any": []}
        sh.setdefault("scenes", {})
        sh.setdefault("any", [])
        if scene is None:
            sh["any"].append(m["id"])
            where = "агент сам выберет сцену"
        else:
            sh["scenes"].setdefault(str(scene), []).append(m["id"])
            where = f"сцена {scene + 1}"
        db.kv_set(f"shots_{pid}", sh)
        n, left = self._shots_count(pid), self._shots_pending(pid)
        head = f"📷 {media.short(m)} → #{pid}, {where}.\nВсего к #{pid}: {n}" + (f", ещё описываю: {left}" if left else "") + "."
        if pid in self._shots_waiting():
            if left:
                mid = self.ui.send(head + "\n⏳ Встрою все разом, как только опишу остальные.")
                self._remember_msg(mid, [m["id"]])
            else:
                self._unwait(pid)
                self._remember_msg(self.ui.send(head), [m["id"]])
                self.apply_shots(pid)
            return
        mid = self._shots_button(pid, head + "\nПрисылай ещё. Когда ВСЕ кадры на месте — «✅ Встроить все».")
        self._remember_msg(mid, [m["id"]])

    def _shots_count(self, pid):
        sh = db.kv_get(f"shots_{pid}") or {}
        return sum(len(v) for v in (sh.get("scenes") or {}).values()) + len(sh.get("any") or [])

    def _shots_button(self, pid, text):
        """Одна кнопка «Встроить все» — под последним сообщением о кадрах (со старых убираем, чтобы не нажать раньше времени)."""
        old = db.kv_get(f"shots_btn_{pid}")
        if old:
            self.ui.unbutton(old)
        n = self._shots_count(pid)
        mid = self.ui.send(text, kb([(f"✅ Встроить все ({n})" if n else "✅ Встроить все", f"a|shotsapply|{pid}")]))
        db.kv_set(f"shots_btn_{pid}", mid)
        return mid

    def _shot_pid(self, reply_to):
        """К какому ролику пойдёт кадр, присланный ответом на это сообщение (None — просто в медиатеку)."""
        if not reply_to:
            return None
        ask = db.kv_get(f"shot_ask_{reply_to}")
        if ask:
            return ask["pid"]
        p, _ = db.by_any_msg(reply_to)
        return p["id"] if p else None

    def _shots_pending(self, pid):
        """Сколько кадров к ролику ещё скачивается/описывается."""
        return sum(1 for x in db.inbox_list("new") if self._shot_pid(x["reply_to"]) == pid)

    def _shots_waiting(self):
        return db.kv_get("shots_wait") or []

    def _unwait(self, pid):
        db.kv_set("shots_wait", [x for x in self._shots_waiting() if x != pid])

    def _shots_resume(self):
        """Кадр не сохранился, а «Встроить» уже нажата — встроить то, что есть, когда очередь к ролику опустела."""
        for pid in list(self._shots_waiting()):
            if not self._shots_pending(pid):
                self._unwait(pid)
                if self._shots_count(pid):
                    self.apply_shots(pid)

    def apply_shots(self, pid):
        sh = db.kv_get(f"shots_{pid}") or {}
        left = self._shots_pending(pid)
        if pid in self._shots_waiting():
            self.ui.send(f"⏳ #{pid}: уже жду — встрою все кадры разом, как только опишу остальные ({left}).")
            return
        if left:
            db.kv_set("shots_wait", self._shots_waiting() + [pid])
            self.ui.send(f"⏳ #{pid}: ещё описываю {left} кадр(а). Встрою ВСЕ разом, как только закончу — "
                         "больше ничего нажимать не надо.")
            return
        parts, ids = [], []
        for k in sorted((sh.get("scenes") or {}), key=int):
            for i in sh["scenes"][k]:
                parts.append(f"сцена {int(k) + 1} — кадр #{i}")
                ids.append(i)
        for i in sh.get("any") or []:
            parts.append(f"кадр #{i} — в подходящую сцену")
            ids.append(i)
        if not parts:
            self.ui.send("Кадров пока нет: ответь фото/видео на сообщение сцены.")
            return
        p = db.get(pid)
        if p and p["stage"] == "rendering":
            self._shots_button(pid, f"⏳ #{pid} сейчас собирается. Кадры ({len(ids)}) я сохранила — "
                                    "дождись видео и нажми «✅ Встроить все».")
            return
        req = ("Встрой реальные кадры автора: " + "; ".join(parts) + ". Каждый кадр — НА ВЕСЬ ЭКРАН (поле media сцены), "
               "и горизонтальный тоже (завод покажет его целиком по ширине на размытом фоне). Открыткой (элемент media "
               "в конструкторе) — только если рядом обязательно нужны стрелки/значки, и тогда видна с начала сцены. "
               "Можно метку mark: \"bg\" на главном предмете. Текст фраз НЕ меняй.\nОписания кадров:\n"
               + media.catalog(ids))
        db.kv_set(f"shots_{pid}", {})
        old = db.kv_get(f"shots_btn_{pid}")
        if old:
            self.ui.unbutton(old)
            db.kv_set(f"shots_btn_{pid}", None)
        self.ui.send(f"🎬 #{pid}: встраиваю {len(ids)} кадр(ов) одним заходом — пришлю одно новое превью.")
        self.revise(pid, req, mode="preview", auto=True)

    def set_model(self, arg=""):
        """/модель fable — сценарии пишет другая модель Claude (без правки .env)."""
        a = arg.strip().lower()
        if a in agent.MODELS:
            db.kv_set("agent_model", agent.MODELS[a])
        elif a in ("сброс", "reset", "default"):
            db.kv_set("agent_model", None)
        elif a:
            self.ui.send("Модели: sonnet, opus, fable. Например: /модель fable")
            return
        cur = agent.script_model()
        self.ui.send(f"🧠 Сценарии пишет: {cur}.\n/модель sonnet — по умолчанию, дешевле; /модель opus; "
                     "/модель fable — самая сильная и самая дорогая. Описание кадров и контролёр не меняются.")

    # ---------------- РАСХОДЫ (/расходы) ----------------
    def costs(self, arg=""):
        """/расходы [дней] — сколько ушло на Claude по счётчику бота (цены — agent.PRICES); /расходы #12 — один ролик."""
        import datetime
        import zoneinfo
        one = re.search(r"(?:#|№|ролик\s*)\s*(\d+)", arg or "", re.I)
        if one:
            return self.video_costs(int(one.group(1)))
        m = re.search(r"\d+", arg or "")
        days = max(1, min(int(m.group()) if m else 30, 365))
        try:
            tz = zoneinfo.ZoneInfo(C.TIMEZONE)
        except Exception:
            tz = datetime.timezone(datetime.timedelta(hours=5))
        now = datetime.datetime.now(tz)
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        start = min(midnight, now.timestamp() - days * 86400)
        rows = db.usage_since(min(start, now.timestamp() - 30 * 86400))
        if not rows:
            self.ui.send("💰 Расходы на Claude: пока ни одного вызова не записано (счётчик работает с этого обновления).")
            return
        ok = [r for r in rows if not str(r.get("stop") or "").startswith("сбой")]
        fails = [r for r in rows if str(r.get("stop") or "").startswith("сбой")]

        def tot(since):
            rs = [r for r in ok if r["ts"] >= since]
            return f"${sum(r['cost'] or 0 for r in rs):.2f} · запросов {len(rs)}"

        t = ["💰 Расходы на Claude (счётчик бота, примерно)",
             f"Сегодня: {tot(midnight)}",
             f"7 дней: {tot(now.timestamp() - 7 * 86400)}",
             f"30 дней: {tot(now.timestamp() - 30 * 86400)}"]
        per = [r for r in ok if r["ts"] >= now.timestamp() - days * 86400]
        if per:
            by, wait = {}, {}
            for r in per:
                k = r.get("what") or "другое"
                c, n = by.get(k, (0.0, 0))
                by[k] = (c + (r["cost"] or 0), n + 1)
                if r.get("secs"):
                    wait.setdefault(k, []).append(r["secs"])
            t.append(f"\nЗа {days} дн. — на что (в скобках — сколько раз и сколько в среднем ждали ответа):")
            t += [f"• {k} — ${c:.2f} ({n}" + (f", ≈{sum(wait[k]) / len(wait[k]):.0f} с" if wait.get(k) else "") + ")"
                  for k, (c, n) in sorted(by.items(), key=lambda x: -x[1][0])]
            mod = {}
            for r in per:
                k = str(r.get("model") or "?").replace("claude-", "")
                mod[k] = mod.get(k, 0.0) + (r["cost"] or 0)
            t.append("Модели: " + ", ".join(f"{k} ${v:.2f}" for k, v in sorted(mod.items(), key=lambda x: -x[1])))
            vid = {}
            for r in per:
                if r.get("pid"):
                    vid[r["pid"]] = vid.get(r["pid"], 0.0) + (r["cost"] or 0)
            if vid:
                top = max(vid.items(), key=lambda x: x[1])
                t.append(f"На ролик: в среднем ${sum(vid.values()) / len(vid):.2f} (роликов {len(vid)}), "
                         f"дороже всех #{top[0]} — ${top[1]:.2f}")
            n = lambda k: f"{sum(r[k] or 0 for r in per):,}".replace(",", " ")
            t.append(f"Токены: вход {n('input')}, выход (с размышлениями) {n('output')}, из кэша {n('cache_read')}")
            cut = sum(1 for r in per if r.get("stop") == "max_tokens")
            f7 = [r for r in fails if r["ts"] >= now.timestamp() - days * 86400]
            if f7 or cut:
                t.append(f"Сбои: неудачных попыток {len(f7)} (бот повторил сам), оборванных ответов {cut}")
        t.append("\n/расходы 7 — за неделю; /расходы #12 — один ролик. Точный счёт — console.anthropic.com → Usage; "
                 "там же лимит в месяц.")
        self.ui.send("\n".join(t))

    def video_costs(self, pid):
        """/расходы #12 — сколько ушло на Claude по одному ролику и на что."""
        p = db.get(pid)
        rows = [r for r in db.usage_since(0) if r.get("pid") == pid]
        title = (p["script"] or {}).get("title") if p and p.get("script") else (p or {}).get("topic", "")
        if not rows:
            self.ui.send(f"💰 #{pid}" + (f" «{title}»" if title else "") + ": по этому ролику расходов не записано"
                         + ("" if p else " (ролика с таким номером нет)") + ".")
            return
        ok = [r for r in rows if not str(r.get("stop") or "").startswith("сбой")]
        fails = len(rows) - len(ok)
        total = sum(r["cost"] or 0 for r in ok)
        by, wait = {}, {}
        for r in ok:
            k = r.get("what") or "другое"
            c, n = by.get(k, (0.0, 0))
            by[k] = (c + (r["cost"] or 0), n + 1)
            if r.get("secs"):
                wait.setdefault(k, []).append(r["secs"])
        mod = {}
        for r in ok:
            k = str(r.get("model") or "?").replace("claude-", "")
            mod[k] = mod.get(k, 0.0) + (r["cost"] or 0)
        n = lambda k: f"{sum(r[k] or 0 for r in ok):,}".replace(",", " ")
        t = [f"💰 #{pid}" + (f" «{title}»" if title else "") + f": ${total:.2f} · запросов {len(ok)}",
             "На что (сколько раз, сколько в среднем ждали ответа):"]
        t += [f"• {k} — ${c:.3f} ({n_}" + (f", ≈{sum(wait[k]) / len(wait[k]):.0f} с" if wait.get(k) else "") + ")"
              for k, (c, n_) in sorted(by.items(), key=lambda x: -x[1][0])]
        t.append("Модели: " + ", ".join(f"{k} ${v:.2f}" for k, v in sorted(mod.items(), key=lambda x: -x[1])))
        t.append(f"Токены: вход {n('input')}, выход (с размышлениями) {n('output')}, из кэша {n('cache_read')}")
        if fails:
            t.append(f"Неудачных попыток: {fails} (бот повторил сам, денег не стоят)")
        all_vid = {}
        for r in db.usage_since(0):
            if r.get("pid") and not str(r.get("stop") or "").startswith("сбой"):
                all_vid[r["pid"]] = all_vid.get(r["pid"], 0.0) + (r["cost"] or 0)
        if len(all_vid) > 1:
            t.append(f"Для сравнения: в среднем на ролик ${sum(all_vid.values()) / len(all_vid):.2f} "
                     f"(роликов {len(all_vid)}).")
        self.ui.send("\n".join(t))

    # ---------------- МУЗЫКА (/музыка) ----------------
    def on_music(self, file_id, name, ext, size=0):
        if size and size > media.MAX_TG:
            self.ui.send("⚠️ Файл больше 20 МБ — бот не может его скачать.")
            return
        try:
            nm, _ = media.save_music(file_id, name, ext)
        except Exception as e:
            self.ui.send(f"⚠️ Музыка не сохранилась: {e}")
            return
        self.ui.send(f"🎵 Сохранила музыку «{nm}».",
                     kb([("✅ Для всех роликов", f"a|musdef|{nm[:40]}")]))

    def music_menu(self, arg=""):
        arg = arg.strip().lower()
        own, hers = media.music_list()
        if arg:
            if arg in ("авто", "auto"):
                db.kv_set("music_default", "auto")
                self.ui.send("🎵 Музыку выбирает сценарист по настроению ролика.")
            elif arg in ("нет", "none", "выкл", "off"):
                db.kv_set("music_default", "none")
                self.ui.send("🎵 Ролики без музыки. Вернуть: /музыка авто")
            elif arg in own + hers:
                db.kv_set("music_default", arg)
                self.ui.send(f"🎵 Для всех роликов: «{arg}». Вернуть выбор по настроению: /музыка авто")
            else:
                self.ui.send("Такой музыки нет. /музыка — список.")
            return
        cur = db.kv_get("music_default", "auto") or "auto"
        text = ("🎵 Музыка канала (своя, без авторских прав): " + ", ".join(own) +
                ("\nТвоя: " + ", ".join(hers) if hers else "\nСвоей пока нет — пришли боту аудиофайл.") +
                f"\n\nСейчас: {'по настроению ролика (выбирает сценарист)' if cur == 'auto' else cur}.\n"
                "/музыка japan — для всех, /музыка авто, /музыка нет. Послушать — кнопкой:")
        rows = [[(f"▶️ {x}", f"a|musplay|{x[:40]}") for x in (own + hers)[i:i + 3]] for i in range(0, len(own + hers), 3)]
        self.ui.send(text, rows[:6])

    def music_play(self, name):
        path = media.music_path(name)
        send_audio = getattr(self.ui, "audio", None)
        if not path or not send_audio:
            self.ui.send("Не нашла этот файл.")
            return
        send_audio(path, f"🎵 {name}", kb([("✅ Для всех роликов", f"a|musdef|{name[:40]}")]))

    # ---------------- ПУБЛИКАЦИЯ ----------------
    def pubpack(self, pid, day=None):
        import datetime as _dt
        p = db.get(pid)
        if not p or p["stage"] not in ("ready", "published"):
            if p and p["stage"] == "voiced" and db.kv_get(f"hold_{pid}"):
                self.ui.send(f"ℹ️ #{pid} поправлен после финала — сначала соберём новый финал.",
                             kb([("🏭 Собрать финал", f"a|final|{pid}")]))
                return
            self.ui.send("Публиковать можно готовый финал (после /запись и сборки).")
            return
        day = day or publish.day_ahead(pid) or publish.free_days(1)[0]
        copy = getattr(self.ui, "copy", None)
        if copy and p.get("video_msg_id"):
            copy(p["video_msg_id"])
        ymd = day.strftime("%Y%m%d")
        self.ui.send(publish.package(p, day), kb([(f"✅ Запланировала на {day.strftime('%d.%m')}", f"a|sched|{pid}|{ymd}"),
                                                  ("📅 Другой день", f"a|days|{pid}")]), html=True)

    def pub_days(self, pid):
        days = publish.free_days(6)
        self.ui.send(f"#{pid}: выбери день (в {publish.PUB_HOUR}:00):",
                     [[(publish.human(d), f"a|pubday|{pid}|{d.strftime('%Y%m%d')}")] for d in days])

    def scheduled(self, pid, ymd):
        import datetime as _dt
        p = db.get(pid)
        if not p:
            return
        day = _dt.datetime.strptime(ymd, "%Y%m%d").date()
        publish.take(day, pid)
        db.update(pid, stage="published")
        sheets.set_status(p["row"], "Опубликовано")
        nxt = publish.free_days(1)[0]
        row = self.next_row(pid)                 # ролик готов и запланирован — можно записывать следующий
        self.ui.send(f"🗓 #{pid} стоит на {publish.human(day)}, {publish.PUB_HOUR}:00. "
                     f"Следующий свободный день: {publish.human(nxt)}.\n/расписание — весь план.",
                     kb(row) if row else None)

    def schedule(self, arg=""):
        import datetime as _dt
        import re as _re
        a = arg.strip().lower()
        m = _re.search(r"(\d{1,2})\.(\d{1,2})", a)
        if a.startswith("с") and m:
            today = publish.now().date()
            d = _dt.date(today.year, int(m.group(2)), int(m.group(1)))
            if d < today:
                d = d.replace(year=today.year + 1)
            db.kv_set("slots_from", d.isoformat())
            self.ui.send(f"🗓 Новые ролики ставлю начиная с {publish.human(d)}.")
        elif a in ("сброс", "reset"):
            db.kv_set("slots_from", None)
            self.ui.send("🗓 Ставлю с ближайшего свободного дня.")
        elif a in ("все", "всё", "all"):
            ready = db.list_stage("ready")
            if not ready:
                self.ui.send("Готовых финалов нет.")
                return
            days = publish.free_days(len(ready))
            self.ui.send(f"📤 Пакеты для {len(ready)} готовых роликов — по одному в день, начиная с {publish.human(days[0])}.")
            for p, d in zip(ready, days):
                self.pubpack(p["id"], d)
            return
        self.ui.send(publish.schedule_text(), kb([("📤 Пакеты для всех готовых", "a|puball|0")]))

    BACKUPS = os.path.join(C.DATA, "backups")
    KEEP_BACKUPS = 14

    def daily(self):
        """Каждую ночь (шаг 7): копия базы и вида на сервере (14 дней), уборка, список версий библиотек."""
        import datetime
        try:
            os.makedirs(self.BACKUPS, exist_ok=True)
            day = datetime.date.today().isoformat()
            db.snapshot(os.path.join(self.BACKUPS, f"bot-{day}.db"))
            if os.path.exists(LOOK.file_path()):
                shutil.copy(LOOK.file_path(), os.path.join(self.BACKUPS, f"look-{day}.json"))
            old = sorted(f for f in os.listdir(self.BACKUPS) if f.startswith("bot-"))[:-self.KEEP_BACKUPS]
            for f in old:
                for x in (f, f.replace("bot-", "look-").replace(".db", ".json")):
                    try:
                        os.remove(os.path.join(self.BACKUPS, x))
                    except OSError:
                        pass
        except Exception as e:
            log.warning("ежедневная копия базы: %s", e)
            self.ui.send(f"⚠️ Ежедневная копия базы не сделалась: {str(e)[:300]}\nПодробно: /лог")
        try:
            self.tidy()
        except Exception as e:
            log.warning("уборка: %s", e)
        self.freeze_libs()

    def tidy(self, kv_days=90):
        """Уборка: служебные ключи kv старше 90 дней, брошенные папки сборок и недокачанные файлы старше суток."""
        n = db.kv_cleanup(kv_days)
        edge = time.time() - 86400
        gone = 0
        build = os.path.join(C.DATA, "build")
        for d in (os.listdir(build) if os.path.isdir(build) else []):
            p = os.path.join(build, d)
            if os.path.isdir(p) and os.path.getmtime(p) < edge and (not self.active or not d.startswith(
                    f"{self.active[0]}-")):
                shutil.rmtree(p, ignore_errors=True)
                gone += 1
        for f in os.listdir(media.MEDIA_DIR):
            p = os.path.join(media.MEDIA_DIR, f)
            if f.startswith("tmp_") and os.path.isfile(p) and os.path.getmtime(p) < edge:
                os.remove(p)
                gone += 1
        try:                                          # кэш сцен: клипы, которыми не пользовались 10 дней
            from factory import render as FR
            gone += FR.clean_cache(self.SCENE_CACHE, 10)
        except Exception as e:
            log.warning("кэш сцен: %s", e)
        vdir = os.path.join(C.DATA, "voices")          # дубли голоса: нужны, пока ролик не опубликован
        if os.path.isdir(vdir):
            keep = {voice_file(v["file_id"]) for p in db.list_stage("approved", "voiced", "rendering", "ready")
                    for v in (p["voices"] or []) if v and v.get("file_id")}
            if (db.kv_get("outro") or {}).get("file_id"):
                keep.add(voice_file(db.kv_get("outro")["file_id"]))
            for f in os.listdir(vdir):
                p = os.path.join(vdir, f)
                if p not in keep and os.path.isfile(p) and os.path.getmtime(p) < time.time() - 45 * 86400:
                    os.remove(p)
                    gone += 1
        if n or gone:
            log.info("уборка: ключей %s, папок и файлов %s", n, gone)
        return n, gone

    def freeze_libs(self):
        """Точные версии библиотек сервера → data/requirements-lock.txt (при обновлении попадает в bot/ и на GitHub —
        переезд на новый сервер поставит те же версии)."""
        try:
            r = subprocess.run([sys.executable, "-m", "pip", "freeze", "--exclude-editable"], capture_output=True,
                               text=True, timeout=120)
            if r.returncode == 0 and r.stdout.strip():
                with open(os.path.join(C.DATA, "requirements-lock.txt"), "w", encoding="utf-8") as f:
                    f.write("# версии библиотек сервера (pip freeze), обновляется каждую ночь\n" + r.stdout)
        except Exception as e:
            log.warning("pip freeze: %s", e)

    def spend_alert(self):
        """Расходы на Claude за неделю заметно больше обычного (×1.5 и больше $3) — сказать."""
        now = time.time()
        rows = [r for r in db.usage_since(now - 28 * 86400) if not str(r.get("stop") or "").startswith("сбой")]
        week = sum(r["cost"] or 0 for r in rows if r["ts"] >= now - 7 * 86400)
        before = [sum(r["cost"] or 0 for r in rows if now - (k + 1) * 7 * 86400 <= r["ts"] < now - k * 7 * 86400)
                  for k in (1, 2, 3)]
        base = [x for x in before if x > 0]
        if len(base) >= 2 and week > 3 and week > 1.5 * (sum(base) / len(base)):
            self.ui.send(f"💰 Расходы на Claude за неделю — ${week:.2f}, это в {week / (sum(base) / len(base)):.1f} раза "
                         f"больше обычного (≈ ${sum(base) / len(base):.2f} в неделю). На что — /расходы 7. "
                         "Лимит в месяц ставится в console.anthropic.com → Settings → Limits.")
            return True
        return False

    def backup(self):
        """Копия базы проектов в Telegram (раз в неделю и /копия): на случай поломки сервера. Сбой — сообщением.
        База — целым снимком (sqlite backup), а не копированием файла на ходу."""
        import requests
        import tempfile
        tmpdir = tempfile.mkdtemp(prefix="gylym-backup-")
        snap = os.path.join(tmpdir, "bot.db")
        try:
            db.snapshot(snap)
        except Exception as e:
            log.warning("снимок базы: %s", e)
            snap = C.DB_PATH
        for path, name, cap in ((LOOK.file_path(), "look.json", "💾 Настройки вида (look.json)"),
                                (snap, "bot.db", "💾 Резервная копия базы бота (bot.db)")):
            if name == "look.json" and not os.path.exists(path):
                continue
            try:
                with open(path, "rb") as f:
                    r = requests.post(f"https://api.telegram.org/bot{C.TELEGRAM_BOT_TOKEN}/sendDocument",
                                      data={"chat_id": C.TELEGRAM_CHAT_ID, "caption": cap},
                                      files={"document": (name, f)}, timeout=120).json()
                if not r.get("ok"):
                    raise RuntimeError(r.get("description") or "Telegram не принял файл")
            except Exception as e:
                log.warning("копия %s не отправилась: %s", name, e)
                self.ui.send(f"⚠️ Резервная копия {name} не отправилась: {str(e)[:300]}\nПовторить: /копия. "
                             "Подробно: /лог")
        shutil.rmtree(tmpdir, ignore_errors=True)

    def cleanup(self, days=30):
        """Удалить с сервера видео опубликованных роликов старше N дней (в Telegram они остаются)."""
        import time
        n = 0
        for p in db.list_stage("published"):
            v = p.get("video")
            if curriculum.of(p["id"]):           # ролик урока — нужен для сборника по уроку (шаг 11)
                continue
            if v and os.path.exists(v) and time.time() - os.path.getmtime(v) > days * 86400:
                os.remove(v)
                n += 1
        return n

    def weekly(self):
        self.backup()
        self.cleanup()
        try:
            self.spend_alert()
        except Exception as e:
            log.warning("расходы за неделю: %s", e)
        free = sheets.rows_with_status("Идея")
        msg = f"🗓 Новая неделя! Идей в очереди: {len(free)}."
        if len(free) < 7:
            self.ui.send(msg + " Маловато — дополню план.")
            self.plan(10)
        else:
            self.ui.send(msg)
        self.ui.send("Время пакета на неделю 👇", kb([("📦 Пакет из 7", "a|batch|7")]))
