"""Автотесты 2–5 и 8–10: бот целиком на заглушках (группы real и main, их запускает worker.py).

Каждый тест — функция (t, E): t.bad("что не так") — замечание, t.note("…") — что проверено.
E — окружение: заглушки (E.net), модули бота, сервис и приложение Telegram, собранные как при запуске.
"""
import asyncio
import copy
import datetime
import html.parser
import itertools
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback

from . import fake

LIBS = ("telegram", "httpx", "httpcore", "PIL", "urllib3", "asyncio", "apscheduler", "matplotlib", "numexpr")


def exc_line():
    lines = traceback.format_exc().strip().splitlines()
    where = next((x.strip() for x in reversed(lines) if x.strip().startswith('File "') and
                  ("/bot/" in x or "/factory/" in x)), "")
    return (lines[-1] if lines else "?") + (f" ({where.split('/')[-1]})" if where else "")


class LogCatch(logging.Handler):
    """Предупреждения и ошибки бота (без библиотек) — тест их видит."""

    def __init__(self):
        super().__init__(logging.WARNING)
        self.records = []

    def emit(self, rec):
        if rec.name.split(".")[0] not in LIBS:
            self.records.append(rec)

    @staticmethod
    def text(rec):
        extra = ""
        if rec.exc_info and rec.exc_info[0]:
            extra = " — " + "".join(traceback.format_exception_only(*rec.exc_info[:2])).strip()[-200:]
        return f"{rec.levelname} {rec.name}: {rec.getMessage()[:240]}{extra}"


class Env:
    """Бот на заглушках: сеть — fake.Net, Telegram-приложение и сервис — как при запуске (без своих потоков)."""

    def __init__(self):
        self.net = fake.Net()
        fake.install(self.net)
        fake.guard_files(os.getcwd(), os.environ.get("DATA_DIR"))
        self.catch = LogCatch()
        logging.getLogger().addHandler(self.catch)
        from bot import agent, config as C, db, logbuf, main as M, media, publish, review, selfupdate, sheets
        from factory import look as LOOK
        self.agent, self.C, self.db, self.logbuf, self.M = agent, C, db, logbuf, M
        self.media, self.publish, self.review, self.selfupdate, self.sheets, self.LOOK = \
            media, publish, review, selfupdate, sheets, LOOK
        sheets._ws = self.net.sheet
        real_start = threading.Thread.start
        threading.Thread.start = lambda self_: None          # сервис без своих потоков (сборка, медиатека)
        try:
            self.app = M.build_app()
        finally:
            threading.Thread.start = real_start
        self.svc = M.svc
        self.waits = []                       # паузы agent между повторами — без настоящего ожидания
        agent._sleep = self.waits.append
        self.svc._sleep = self.waits.append
        self.seq = itertools.count(1)
        self.chat = int(C.TELEGRAM_CHAT_ID or 777000)
        import types
        self.ctx = types.SimpleNamespace(bot=self.app.bot, application=self.app, bot_data={}, chat_data={},
                                        user_data={})

    # ---------- данные ----------
    def mk(self, stage, voiced=False, part=False, video=False, script=None, topic="Тест"):
        """Ролик на нужном этапе (сценарий — записанный ответ Claude)."""
        s = copy.deepcopy(script or fake.ANSWERS["script"])
        n = len(s["scenes"])
        row = self.sheets.add_idea(topic, status="Сценарий")
        pid = self.db.create(topic, row)
        voices = ([{"file_id": f"voice-{pid}-{i}", "duration": 3} for i in range(n)] if voiced else
                  [{"file_id": f"voice-{pid}-0", "duration": 3}] + [None] * (n - 1) if part else [])
        msgs = [{"role": "user", "content": f"Напиши сценарий Shorts на тему: «{topic}»"},
                {"role": "assistant", "content": json.dumps(s, ensure_ascii=False)}]
        kw = dict(stage=stage, script=s, messages=msgs, voices=voices, review_msg_id=next(self.net.ids),
                  preview_msg_id=next(self.net.ids))
        if video:
            path = os.path.join(self.C.VIDEOS_DIR, f"{pid}.mp4")
            shutil.copy(os.path.join(fake.MEDIA, "clip.mp4"), path)
            kw.update(video=path, video_msg_id=next(self.net.ids))
        self.db.update(pid, **kw)
        return pid

    def drain_renders(self):
        q = self.svc.renders
        out = []
        while not q.empty():
            out.append(q.get_nowait())
            q.task_done()
        self.svc.queued.clear()
        return out

    def drain_media(self):
        """Очередь медиатеки — сразу, без фонового потока (как его цикл, но синхронно)."""
        q = self.svc.media_q
        while not q.empty():
            item = q.get_nowait()
            try:
                self.svc._media_one(*item)
            finally:
                q.task_done()
        self.svc._flush_media()

    # ---------- сообщения Telegram ----------
    def msg(self, **extra):
        d = {"message_id": next(self.seq), "date": int(time.time()), "chat": {"id": self.chat, "type": "private"},
             "from": {"id": self.chat, "is_bot": False, "first_name": "Тест"}}
        reply = extra.pop("reply", None)
        if reply:
            d["reply_to_message"] = {"message_id": reply, "date": int(time.time()),
                                     "chat": {"id": self.chat, "type": "private"}, "text": "…",
                                     "from": {"id": 1, "is_bot": True, "first_name": "bot"}}
        d.update(extra)
        return d

    def upd(self, kind, payload):
        from telegram import Update
        return Update.de_json({"update_id": next(self.seq), kind: payload}, self.app.bot)

    def text(self, s, reply=None):
        return self.upd("message", self.msg(text=s, reply=reply))

    def button(self, data):
        return self.upd("callback_query", {"id": str(next(self.seq)), "chat_instance": "t", "data": data,
                                           "from": {"id": self.chat, "is_bot": False, "first_name": "Тест"},
                                           "message": self.msg(text="…")})

    async def settle(self, limit=90):
        end = time.time() + limit
        while self.M.JOBS and time.time() < end:
            await asyncio.sleep(0.02)
        return not self.M.JOBS

    async def call(self, t, label, fn, u, expect=None, quiet=False, media=False, allow_warn=False):
        """Обработчик бота на одно сообщение/кнопку. Должен ответить без ошибок (и с expect в ответе)."""
        k_tg, k_log = len(self.net.tg), len(self.catch.records)
        try:
            await asyncio.wait_for(fn(u, self.ctx), 30)
            if not await self.settle():
                t.bad(f"{label}: не закончилась за 1,5 минуты")
            if media:
                self.drain_media()
        except Exception:
            t.bad(f"{label}: {exc_line()}")
            return []
        sent = self.net.sent(k_tg)
        texts = [x["text"] for x in sent]
        if not sent and not quiet:
            t.bad(f"{label}: бот ничего не ответил")
        for x in texts:
            if x.startswith("⚠️ Ошибка") or "Traceback" in x or "агент не справился" in x or "не принял" in x:
                t.bad(f"{label}: {x[:220]}")
        if expect and not any(expect in x for x in texts):
            t.bad(f"{label}: в ответе нет «{expect}» (ответ: «{(texts or [''])[-1][:120]}»)")
        for rec in self.catch.records[k_log:]:
            if not allow_warn or rec.levelno >= logging.ERROR:
                t.bad(f"{label}: в журнале {LogCatch.text(rec)}")
        return sent


# ================= 2. запуск и миграции на копии базы =================
def t2_real(t, E):
    db, media, agent, publish = E.db, E.media, E.agent, E.publish
    with db.conn() as c:
        cols = {r["name"] for r in c.execute("PRAGMA table_info(projects)")}
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        kv = c.execute("SELECT k, v FROM kv").fetchall()
        n_all = c.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
    t.need({"preview_msg_id", "video_msg_id"} <= cols, "после миграции в projects нет новых столбцов")
    t.need({"projects", "kv", "media"} <= tables, f"не все таблицы: {sorted(tables)}")
    bad_kv = []
    for k, v in kv:
        try:
            json.loads(v)
        except Exception:
            bad_kv.append(k)
    t.need(not bad_kv, f"kv не читается: {bad_kv[:5]}")
    stages = ("writing", "review", "approved", "voiced", "rendering", "ready", "published", "cancelled")
    projects = db.list_stage(*stages)
    t.need(len(projects) == n_all, f"неизвестные этапы роликов: прочитано {len(projects)} из {n_all}")
    for p in projects:                       # прочитать — все; разобрать как в работе — только живые ролики
        try:
            if p["script"] and p["stage"] in ("review", "approved", "voiced", "rendering", "ready"):
                agent.format_script(p["script"], p["id"])
                if p["stage"] != "review":
                    E.svc._missing(p)
                    E.svc._job(p, preview=True)
            publish.day_of(p["id"])
        except Exception:
            t.bad(f"ролик #{p['id']} ({p['stage']}) не читается новым кодом: {exc_line()}")
    items = media.recent(100000)
    for m in items:
        try:
            media.short(m)
            media.for_agent(m)
        except Exception:
            t.bad(f"кадр #{m['id']} не читается новым кодом: {exc_line()}")
    try:
        k = len(E.net.tg)
        E.svc.queue_summary()
        publish.schedule_text()
        agent.system()
        agent.good_examples()
        media.catalog()
        look = E.LOOK.load()
        t.need(set(E.LOOK.SPEC) <= set(look), "look.json: не все настройки")
        t.need(len(E.net.tg) > k, "/очередь ничего не ответила")
    except Exception:
        t.bad("сводки по копии базы: " + exc_line())
    t.note(f"{n_all} роликов, {len(items)} кадров, {len(kv)} ключей")
    if os.environ.get("GYLYM_CHECKED") != "1":           # проверка обновления пробу уже сделала
        r = subprocess.run([sys.executable, "-m", "bot.guard", "probe"], capture_output=True, text=True,
                           timeout=240, env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
        line = next((x for x in (r.stdout or "").splitlines() if x.startswith("Проба:")), "")
        if r.returncode != 0:
            t.bad("проба запуска: " + " | ".join(x for x in (r.stdout or r.stderr or "").splitlines()[-4:]))
        elif line:
            t.note(line.replace("Проба: ", "проба: "))
    for rec in E.catch.records:
        if rec.levelno >= logging.ERROR:
            t.bad("в журнале " + LogCatch.text(rec))


# ================= 3. все команды и кнопки =================
def _routes(t, E):
    """Какой обработчик получает какое сообщение (как в build_app)."""
    M = E.M
    samples = [
        ("текст", "on_text", E.msg(text="привет")),
        ("голосовое", "on_voice", E.msg(voice={"file_id": "v", "file_unique_id": "v", "duration": 2})),
        ("аудио", "on_audio", E.msg(audio={"file_id": "a", "file_unique_id": "a", "duration": 60})),
        ("фото", "on_photo", E.msg(photo=[{"file_id": "p", "file_unique_id": "p", "width": 10, "height": 10}])),
        ("видео", "on_video", E.msg(video={"file_id": "c", "file_unique_id": "c", "width": 10, "height": 10,
                                           "duration": 2})),
        ("кружок", "on_video", E.msg(video_note={"file_id": "n", "file_unique_id": "n", "length": 10,
                                                 "duration": 2})),
        ("файл", "on_document", E.msg(document={"file_id": "d", "file_unique_id": "d", "file_name": "a.zip"})),
    ]
    handlers = E.app.handlers.get(0, [])
    for name, want, m in samples:
        u = E.upd("message", m)
        got = next((h.callback.__name__ for h in handlers if h.check_update(u)), None)
        t.need(got == want, f"{name} попадает в {got}, а должно в {want}")
    u = E.button("a|later|0")
    got = next((h.callback.__name__ for h in handlers if h.check_update(u)), None)
    t.need(got == "on_button", f"кнопка попадает в {got}")


def _stub_update(E, log):
    """Обновление/откат/GitHub/автотесты — заглушки: тест проверяет ответы бота, а не git."""
    su = E.selfupdate
    v = [{"sha": "a" * 40, "name": "Тестовая версия 1", "date": "28.11 10:00"},
         {"sha": "b" * 40, "name": "Тестовая версия 2", "date": "27.11 09:00"}]
    su.check = lambda path, *a, **k: log.append("check") or ["bot/main.py", "bot/tests/cases.py"]
    su.apply = lambda path, note="": log.append("apply") or (["bot/main.py"], "☁️ Отправлено на GitHub.", True)
    su.rollback = lambda target=None: log.append("rollback") or (v[0], "☁️ Откат отправлен на GitHub.", True)
    su.pull = lambda: log.append("pull") or (None, "")
    su.versions = lambda n=8: v
    su.version = lambda: "abc1234 · 29.11 10:00 · тест"
    su.restart_later = lambda delay=2.0: log.append("restart")
    if hasattr(su, "run_tests"):
        su.run_tests = lambda: (log.append("tests") or True, "🧪 Автотесты: 10 из 10 за 2 мин 10 с\nАВТОТЕСТЫ ПРОЙДЕНЫ")


async def t3_handlers(t, E):
    M, svc, db, net, media = E.M, E.svc, E.db, E.net, E.media
    _routes(t, E)
    import re
    for name, desc in M.MENU:                 # меню «/»: Telegram примет только латиницу и описание до 256
        t.need(re.fullmatch(r"[a-z0-9_]{1,32}", name) and 0 < len(desc) <= 256, f"меню: «{name}» Telegram не примет")
    t.need(len(M.MENU) <= 100 and len({n for n, _ in M.MENU}) == len(M.MENU), "меню: повторы или больше 100 команд")
    log = []
    _stub_update(E, log)
    for fid, name in (("photo1", "photo.jpg"), ("heic1", "photo.heic"), ("clip1", "clip.mp4"),
                      ("voice1", "voice.oga")):
        net.add_file(fid, os.path.join(fake.MEDIA, name))
    music = media.music_path(media.music_list()[0][0]) if media.music_list()[0] else None
    if music:
        net.add_file("music1", music)
    n_calls = 0

    async def c(label, fn, u, expect=None, **kw):
        nonlocal n_calls
        n_calls += 1
        return await E.call(t, label, fn, u, expect, **kw)

    async def cmd(text, expect=None, reply=None, **kw):
        return await c(text, M.on_text, E.text(text, reply), expect, **kw)

    async def btn(data, expect=None, **kw):
        return await c(f"кнопка {data}", M.on_button, E.button(data), expect, **kw)

    # ---- команды без Claude ----
    for s, exp in [("/start", "/shorts"), ("/help", "/shorts"), ("/помощь", "/shorts"), ("/help@gylym_bot", "/shorts"),
                   ("/shorts", "Напиши тему"), ("/правило", "Напиши правило"),
                   ("/правило капли рисуй маленькими", "📌 Запомнил"), ("/rule Зерек всегда в тюбетейке", "📌"),
                   ("/правила", "1. капли"), ("/rules", "📌"), ("/правило удалить 2", "🗑"),
                   ("/правило удалить х", "Пример"), ("/правило удалить 9", "Нет правила"),
                   ("/вид", "🎨 Общий вид"), ("/look", "🎨"), ("/вид сброс", "по умолчанию"),
                   ("/ютуб", "📮"), ("/youtube", "📮"), ("/памятка", "📸"), ("/memo", "📸"),
                   ("/модель", "🧠"), ("/model fable", "claude-fable"), ("/модель xyz", "Модели:"),
                   ("/модель сброс", "🧠"), ("/автопилот", "🤖"), ("/autopilot 3", "до 3"),
                   ("/автопилот x", "🤖"), ("/автопилот 2", "до 2"), ("/контроль", "🔍"), ("/review", "🔍"), ("/кэш", "♻️ Кэш сцен"), ("/концовка", "концовк"), ("/cache выкл", "выключен"),
                   ("/дорисовать", "🎨"), ("/missing", "🎨"), ("/версия", "🔖"), ("/version", "🔖"),
                   ("/откат", "↩️ К какой версии"), ("/rollback", "↩️"), ("/лог", "📋"), ("/log 5", "📋"),
                   ("/логи", "📋"), ("/logs", "📋"), ("/лог сборка", "🏭"), ("/лог сборка 12", "🏭"),
                   ("/лог тест", "🧪"), ("/обновить", "Уже последняя версия"), ("/update", "Уже последняя"),
                   ("/стоп", "⏸"), ("/stop", "⏸"), ("/отмена", "⏸"), ("/неизвестная", "Не знаю такую команду")]:
        await cmd(s, exp)
    await cmd("/лог файл", quiet=True)
    t.need(any(x["m"] == "sendDocument" for x in net.tg[-3:]), "/лог файл: журнал не пришёл файлом")
    await cmd("/backup", quiet=True)
    await cmd("/копия", quiet=True)
    t.need(sum(x["m"] == "sendDocument" for x in net.tg[-4:]) >= 1, "/копия: база не пришла файлом")
    if hasattr(E.selfupdate, "run_tests"):
        await cmd("/тест", "🧪")
        await cmd("/test", "АВТОТЕСТЫ ПРОЙДЕНЫ")

    # ---- трекер и Claude (записанные ответы) ----
    p_review = E.mk("review")
    p_appr = E.mk("approved")
    p_part = E.mk("approved", part=True)
    p_voiced = E.mk("voiced", voiced=True)
    p_ready = E.mk("ready", voiced=True, video=True)
    p_ready2 = E.mk("ready", voiced=True, video=True)
    E.drain_renders()
    for s, exp in [("/shorts Неге қар ақ?", "🎬 #"), ("/шортс Неге аспан көк?", "🎬 #"),
                   ("/пакет 2", "📦 Готово сценариев: 2"), ("/batch 1", "📦"), ("/план 5", "🗓 Добавил в трекер"),
                   ("/plan 3", "🗓"), ("/список", "💡 Идеи"), ("/list", "💡"), ("/статус", "🔧 В работе"),
                   ("/status", "🔧"), ("/очередь", "✍️ Ждут одобрения"), ("/queue", "📦 Готовые"),
                   ("/видео", "🏭"), ("/video", "🎙"), ("/вид субтитры крупнее", "🎨 Готово"),
                   ("/вид сброс", "по умолчанию"), ("/расписание", "🗓 Публикации"), ("/schedule", "🗓"),
                   ("/расписание с 10.12", "🗓 Новые ролики"), ("/расписание сброс", "🗓 Ставлю"),
                   ("/расписание все", "📤 Пакеты"), ("/музыка", "🎵 Музыка канала"), ("/music", "🎵"),
                   ("/музыка авто", "по настроению"), ("/музыка нет", "без музыки"), ("/музыка xyz", "Такой музыки нет"),
                   ("Неге теңіз тұзды?", "✅ В трекере")]:
        await cmd(s, exp)
    x = net.find("✅ В трекере")
    t.need(x and "Оценка: 4" in x["text"], "проверка темы: оценка недоступна (запасной путь через Claude не сработал)")
    # расходы: после сценариев, плана и /вид счётчик уже есть
    for s, exp in [("/расходы", "На ролик"), ("/расход 1", "За 1 дн."), ("/costs 7", "💰"), ("/cost", "💰")]:
        await cmd(s, exp)
    x = net.find("💰 Расходы")
    t.need(x and "сценарий" in x["text"] and "контент-план" in x["text"] and "$" in x["text"],
           "/расходы: нет разбивки по видам вызовов")
    if music:
        name = os.path.splitext(os.path.basename(music))[0]
        await cmd(f"/музыка {name}", "Для всех роликов")
        await cmd("/музыка авто", "по настроению")
    await cmd(f"/отмена {E.mk('review')}", "отменён")
    await cmd(f"/cancel {E.mk('review')}", "отменён")

    # ---- медиатека: фото, HEIC и видео файлами, видео, кружок ----
    def ph(fid="photo1", **kw):
        return E.msg(photo=[{"file_id": fid, "file_unique_id": fid, "width": 480, "height": 360,
                             "file_size": 9799}], **kw)

    def doc(fid, name, mime, size=10_000, **kw):
        return E.msg(document={"file_id": fid, "file_unique_id": fid, "file_name": name, "mime_type": mime,
                               "file_size": size}, **kw)

    await c("фото", M.on_photo, E.upd("message", ph(caption="горы")), "📷 В медиатеке", media=True)
    await c("видео", M.on_video, E.upd("message", E.msg(video={
        "file_id": "clip1", "file_unique_id": "clip1", "width": 240, "height": 432, "duration": 2,
        "mime_type": "video/mp4", "file_size": 66624})), "📷 В медиатеке", media=True)
    await c("кружок", M.on_video, E.upd("message", E.msg(video_note={
        "file_id": "clip1", "file_unique_id": "clip2", "length": 240, "duration": 2, "file_size": 66624})),
        "📷 В медиатеке", media=True)
    await c("фото файлом", M.on_document, E.upd("message", doc("photo1", "IMG_1.JPG", "image/jpeg")),
            "📷 В медиатеке", media=True)
    await c("HEIC файлом", M.on_document, E.upd("message", doc("heic1", "IMG_2.HEIC", "image/heic")),
            "📷 В медиатеке", media=True)
    await c("видео файлом", M.on_document, E.upd("message", doc("clip1", "clip.mov", "video/quicktime")),
            "📷 В медиатеке", media=True)
    await c("файл 25 МБ", M.on_photo, E.upd("message", E.msg(photo=[{
        "file_id": "big", "file_unique_id": "big", "width": 9000, "height": 9000, "file_size": 25_000_000}])),
        "больше 20 МБ")
    await c("документ .txt", M.on_document, E.upd("message", doc("x", "notes.txt", "text/plain")), "Файлом я принимаю")
    await c("архив 30 МБ", M.on_document, E.upd("message", doc("x", "big.zip", "application/zip", 30_000_000)),
            "слишком большой")
    zp = os.path.join(E.C.DATA, "t3-update.zip")
    import zipfile
    with zipfile.ZipFile(zp, "w") as z:
        z.writestr("bot/__init__.py", "")
    net.add_file("zip1", zp)
    await c("архив обновления", M.on_document, E.upd("message", doc("zip1", "gylym-test.zip", "application/zip")),
            "✅ Проверка пройдена")
    if music:
        await c("музыка файлом", M.on_document, E.upd("message", doc("music1", "Моя мелодия.mp3", "audio/mpeg")),
                "🎵 Сохранила музыку")
        await c("аудио вне записи", M.on_audio, E.upd("message", E.msg(audio={
            "file_id": "music1", "file_unique_id": "m1", "duration": 120, "title": "Тест мелодия",
            "file_name": "t.mp3", "mime_type": "audio/mpeg", "file_size": 1000})), "🎵 Сохранила")
    items = media.recent(50)
    t.need(len(items) >= 6, f"в медиатеке {len(items)} кадров вместо 6")
    m1 = items[-1]["id"] if items else 1
    await cmd("/кадры", "📷 Медиатека")
    t.need(any(x["m"] == "sendPhoto" for x in net.tg[-3:]), "/кадры: нет миниатюр")
    await cmd("/media", "📷")
    await cmd("/kadry", "📷")
    await cmd(f"/кадры {m1}", f"#{m1}")
    await cmd(f"/кадры #{m1} метель на трассе", "📷 Поправила")
    await cmd(f"/кадры описать {m1}", "📷 Описала")
    await cmd(f"/кадры удалить {items[0]['id'] if items else 1}", "🗑 Удалила")
    await cmd("/кадры удалить 99999", "Таких кадров нет")
    await cmd("/кадры 99999", "Такого кадра нет")

    # ---- запись голоса ----
    await c("голосовое вне записи", M.on_voice, E.upd("message", E.msg(voice={
        "file_id": "voice1", "file_unique_id": "v0", "duration": 3})), "не жду озвучку")
    await cmd("/запись", "🎙 Записываем")
    for i in range(3):
        await c(f"голосовое {i + 1}", M.on_voice, E.upd("message", E.msg(voice={
            "file_id": "voice1", "file_unique_id": f"v{i}", "duration": 3})), "принята")
    await c("короткий дубль", M.on_voice, E.upd("message", E.msg(voice={
        "file_id": "voice1", "file_unique_id": "vs", "duration": 0})), "Слишком коротко")
    await c("аудиофайл как дубль", M.on_audio, E.upd("message", E.msg(audio={
        "file_id": "voice1", "file_unique_id": "a1", "duration": 3, "file_name": "take.ogg",
        "mime_type": "audio/ogg"})), "принята")
    await btn(f"a|approve|{E.mk('review')}", "когда закончим с текущим роликом")
    await cmd("/rec", "🎙")
    await cmd("/озвучка", "🎙")
    await cmd("/стоп", "⏸")
    await btn(f"a|redo|{p_part}|0", f"#{p_part}")
    await btn(f"a|redolist|{p_voiced}", "какую фразу")
    await cmd("/стоп", "⏸")

    # ---- кнопки ----
    E.drain_renders()
    for data, exp in [
        (f"a|approve|{p_review}", "одобрен"), (f"a|regen|{E.mk('review')}", "✏️ Переписываю"),
        (f"a|cancel|{E.mk('review')}", "отменён"), (f"a|later|{p_appr}", "⏳ Хорошо"), ("a|noop|0", "⏳ Хорошо"),
        (f"a|preview|{p_appr}", "👀 Собираю превью"), (f"a|preview|{p_appr}", "уже в очереди"),
        (f"a|rec|{p_appr}", "🎙 Записываем"), (f"a|meta|{p_ready}", "📺"),
        (f"a|rebuild|{p_ready2}", "снова на сборке"),
        (f"a|recnext|{p_ready}", "Сначала закончим"),          # финал p_ready2 в очереди — сначала доводим его
        (f"a|recforce|{p_appr}", "придёт посреди записи"), (f"a|keep|{p_ready}", "оставляю как есть"),
        (f"a|keep|{p_appr}", "оставляю как есть"), ("a|keep|0", "оставляю как есть"),
        (f"a|rec|{p_ready}", "уже озвучен"), (f"a|shots|{p_appr}", "реальные кадры к сценам"),
        (f"a|shotsapply|{p_review}", "Кадров пока нет"), (f"a|pubpack|{p_ready}", "→ YouTube"),
        (f"a|pubpack|{p_appr}", "Публиковать можно готовый"), (f"a|days|{p_ready}", "выбери день"),
        (f"a|pubday|{p_ready}|{(datetime.date.today() + datetime.timedelta(days=5)).strftime('%Y%m%d')}",
         "→ YouTube"), ("a|puball|0", "📤"), ("a|batch|2", "📦"),
        (f"a|new|{E.sheets.find_row('Неге аспан көк?') or 2}", "🎬 #"),
        (f"a|sched|{p_ready2}|{(datetime.date.today() + datetime.timedelta(days=3)).strftime('%Y%m%d')}",
         "стоит на"), (f"a|pub|{p_ready}", "опубликованный"), ("a|noapply|0", "не применяю"),
    ]:
        await btn(data, exp)
    await cmd("/стоп", "⏸")
    E.drain_renders()
    if music:
        name = os.path.splitext(os.path.basename(music))[0]
        await btn(f"a|musplay|{name}", quiet=True)
        t.need(any(x["m"] == "sendAudio" for x in net.tg[-3:]), "▶️ музыка не пришла")
        await btn(f"a|musdef|{name}", "Для всех роликов")
        await btn("a|musdef|авто", "по настроению")
    await btn("a|musplay|нет-такой", "Не нашла")
    # кадры к сценам: ответ фото на сообщение сцены, номером из медиатеки, «Встроить»
    p_sh = E.mk("approved")
    await btn(f"a|shots|{p_sh}", "реальные кадры")
    asks = [x for x in net.sent() if x["text"].startswith(f"#{p_sh} · сцена")]
    if t.need(len(asks) >= 3, "📷 Кадры: нет сообщений по сценам"):
        await c("фото ответом на сцену", M.on_photo, E.upd("message", ph(reply=asks[0]["id"])),
                f"→ #{p_sh}, сцена 1", media=True)
        await cmd(f"#{m1}", f"→ #{p_sh}, сцена 2", reply=asks[1]["id"])
        await cmd("вот этот", "ответь его номером", reply=asks[2]["id"])
        await cmd("#99999", "Таких кадров нет", reply=asks[2]["id"])
        t.need(sum("Встроить" in str(x["body"].get("reply_markup") or "") for x in net.sent()[-3:]) <= 1,
               "📷 кнопка «Встроить» под каждым кадром (должна быть одна, под последним)")
        # кадр ещё описывается, а «Встроить все» уже нажата → ждём и встраиваем ВСЕ одним заходом
        await c("фото ответом, ещё не описано", M.on_photo, E.upd("message", ph(reply=asks[2]["id"])), quiet=True)
        await btn(f"a|shotsapply|{p_sh}", "ещё описываю")
        await btn(f"a|shotsapply|{p_sh}", "уже жду")
        k = len(net.tg)
        E.drain_media()
        texts = [x["text"] for x in net.sent(k)]
        t.need(sum("встраиваю" in x for x in texts) == 1 and any("Правлю анимацию" in x for x in texts),
               f"📷 после описания кадра не встроила всё одним заходом: {[x[:60] for x in texts]}")
        await btn(f"a|shotsapply|{p_sh}", "Кадров пока нет")
    await c("фото ответом на сценарий", M.on_photo,
            E.upd("message", ph(reply=db.get(p_review)["review_msg_id"])), "агент сам выберет сцену", media=True)
    # ролик из кадров, описать заново
    n = db.kv_get("mbatch_n", 0)
    await btn(f"a|frommedia|{n}", "🎬 #")
    await btn(f"a|mdesc|{n}", "📷 Описала")
    await btn("a|frommedia|99999", "уже нет в медиатеке")
    # контролёр: замечания → правило, автоисправление
    p_fix = E.mk("approved")
    db.kv_set(f"review_{p_fix}", {"res": fake.ANSWERS["review"], "kind": "preview"})
    db.kv_set(f"last_remark_{p_fix}", "облака всегда пушистые")
    await btn(f"a|rule|{p_fix}", "📌 Запомнил")
    await btn(f"a|autofix|{p_fix}", "🎨 Правлю анимацию")
    await btn(f"a|autofix|{E.mk('approved')}", "Замечаний для исправления нет")
    # ---- ответы (reply) ----
    await cmd("/вид", "🎨")
    await cmd("фон потемнее", "🎨 Готово", reply=db.kv_get("look_msg_id"))
    await cmd("/вид сброс", "по умолчанию")
    flush = next((x for x in net.sent() if "📷 В медиатеке" in x["text"] and f"#{m1} " in x["text"]), None)
    if t.need(flush, "нет сообщения медиатеки для ответа"):
        await cmd("это гора Фудзи", "📷 Поправила", reply=flush["id"])
        await cmd("да, верно", "👍 Хорошо", reply=flush["id"])
    gone = net.find("📷 В медиатеке (1):\n• #" + str(items[0]["id"]) + " ") if items else None
    if gone:                                   # кадр из этого сообщения уже удалён (/кадры удалить)
        await cmd("это снег", "уже нет в медиатеке", reply=gone["id"])
    await cmd("Сделай крючок смешнее", "✏️ Переписываю", reply=db.get(p_review)["review_msg_id"])
    E.drain_renders()
    p_prev = E.mk("approved")
    await cmd("облако крупнее", "🎨 Правлю анимацию", reply=db.get(p_prev)["preview_msg_id"])
    p_vid = E.mk("ready", voiced=True, video=True)
    await cmd("покажи часы", "голос прежний", reply=db.get(p_vid)["video_msg_id"])
    got = E.drain_renders()
    t.need((p_vid, "preview", 0) in got and (p_vid, "final") not in got,
           f"правка готового видео: вместо превью с голосом {got}")
    await btn(f"a|final|{p_vid}", "собираю финал 1080p")
    t.need((p_vid, "final") in E.drain_renders(), "«🏭 Собрать финал»: финал не поставлен")
    await btn(f"a|final|{p_review}", "финал собрать нельзя")
    await cmd("что это?", "Чтобы поправить", reply=999_999)
    # ---- обновление и откат (заглушки вместо git) ----
    E.drain_renders()
    with open(M.UPDATE_ZIP, "wb") as f:
        f.write(b"PK")
    await btn("a|apply|0", "♻️ Обновление применено")
    await btn("a|apply|0", "Архив не найден")
    await btn("a|rollback|0", "↩️ Вернула версию")
    await btn(f"a|rollto|{'a' * 12}", "↩️ Вернула версию")
    await btn("a|rollto|zzz", quiet=True)
    svc.renders.put((p_ready, "final"))                 # идёт сборка — обновление и откат ждут
    with open(M.UPDATE_ZIP, "wb") as f:
        f.write(b"PK")
    await btn("a|apply|0", "Сейчас собирается видео")
    await btn("a|rollback|0", "откат после неё")
    await cmd("/обновить", "обновлюсь после неё")
    E.drain_renders()
    t.need(log.count("restart") == 3, f"перезапусков {log.count('restart')} вместо 3 (применить, откат ×2)")
    await btn("x|чужая|1", quiet=True)
    await btn("a|неизвестно|1", quiet=True)
    # ---- автокадры и ключи (подробно — тест 13) ----
    for s_, exp in [("/автокадры", "выключены"), ("/stock", "включены"), ("/ключ", "Фотобанки"), ("/key", "Pixabay"),
                    ("/ключ pixabay короткий", "Пример")]:
        await cmd(s_, exp)
    # ---- 📚 Бағдарлама (подробно — тест 12) ----
    for s_, exp in [("/бағдарлама", "выбери раздел"), ("/program", "📚"), ("/программа", "📚"),
                    ("/багдарлама 99", "нет урока 99"), ("/урок 19", "Көлеңкені")]:
        await cmd(s_, exp)
    for d_, exp in [("a|cur|", "выбери раздел"), ("a|cur|4-zharatylystanu", "выбери раздел"),
                    ("a|cur|net-takoi", "выбери раздел"), ("a|cursec|4-zharatylystanu|5", "Выбери урок"),
                    ("a|cursec|4-zharatylystanu|99", "выбери раздел"), ("a|curles|4-zharatylystanu|21", "21-сабақ"),
                    ("a|curmore|4-zharatylystanu|21", "21-сабақ"), ("a|curles|4-zharatylystanu|999", "Такого урока нет"),
                    ("a|curq|4-zharatylystanu|21|0", "🎬 #"), ("a|curq|4-zharatylystanu|21|7", "устарел")]:
        await btn(d_, exp)
    # понедельник 9:00: копия базы, уборка старых видео опубликованных, план, напоминание о пакете
    old_pub = E.mk("published", voiced=True, video=True)
    old_video = db.get(old_pub)["video"]
    ancient = time.time() - 40 * 86400
    os.utime(old_video, (ancient, ancient))
    fresh = db.get(p_ready)["video"]
    await c("еженедельное (пн 9:00)", lambda u, ctx: M.weekly(ctx), None, "Время пакета на неделю")
    t.need(not os.path.exists(old_video), "еженедельная уборка: старое видео опубликованного не удалено")
    t.need(os.path.exists(fresh), "еженедельная уборка: удалено свежее видео")
    t.note(f"{n_calls} команд, кнопок и сообщений, ответов {len(net.sent())}")


# ================= 4. сценарист на записанных ответах =================
def _script_problems(A, s):
    out = []
    if not isinstance(s, dict) or not s.get("scenes"):
        return ["нет сцен"]
    for i, sc in enumerate(s["scenes"], 1):
        tpl = sc.get("template")
        if tpl not in A.TEMPLATES:
            out.append(f"сцена {i}: шаблон {tpl}")
            continue
        extra = set(sc) - {"template", "voice", "params", "transition", "media"}
        if extra:
            out.append(f"сцена {i}: лишние поля {sorted(extra)}")
        if not str(sc.get("voice", "")).strip():
            out.append(f"сцена {i}: нет текста фразы")
        if sc.get("transition") and sc["transition"] not in A.TRANSITIONS:
            out.append(f"сцена {i}: переход {sc['transition']}")
        p = sc.get("params") or {}
        bad = set(p) - A.KNOWN_PARAMS.get(tpl, set())
        if bad:
            out.append(f"сцена {i}: выдуманные параметры {sorted(bad)}")
        if p.get("emotion") and p["emotion"] not in A.EMOTIONS:
            out.append(f"сцена {i}: эмоция {p['emotion']}")
        if tpl == "scene":
            for it in p.get("items") or []:
                if set(it) - A.ITEM_KEYS:
                    out.append(f"сцена {i}: свойства элемента {sorted(set(it) - A.ITEM_KEYS)}")
            for a in p.get("actions") or []:
                if str(a.get("do", "")).lower() not in A.VERBS or set(a) - A.ACTION_KEYS:
                    out.append(f"сцена {i}: действие {a}")
    return out


def t4_script(t, E):
    A, net, db = E.agent, E.net, E.db
    script = fake.ANSWERS["script"]
    js = json.dumps(script, ensure_ascii=False)
    db.kv_set("rules", ["тамшыларды кішкентай сал"])
    import requests
    cases = [
        ("верный", [fake.answer(script)], 1, None),
        ("с выдуманными полями", [fake.answer(fake.ANSWERS["script_invented"])], 1,
         ["font", "color", "glow", "sparkle", "dance", "speed", "dragonfruit_qq", "#999", "#777"]),
        ("params объектом, а не строкой", [fake.text(js)], 1, None),
        ("текстом в обёртке ```json", [fake.text("Вот сценарий:\n```json\n" + js + "\n```\nУдачи!")], 1, None),
        ("в лишней обёртке {answer: …}", [fake.text(json.dumps({"answer": script}, ensure_ascii=False))], 1, None),
        ("текстом без JSON", [fake.text("Сейчас напишу сценарий про снег, секунду…"), fake.answer(script)], 2, None),
        ("обрезанный (max_tokens) → повтор с запасом", [fake.text(js[:700], "max_tokens"), fake.answer(script)], 2, None),
        ("params не разобрать → повтор", [fake.text(json.dumps(dict(script, scenes=[dict(script["scenes"][0],
                                                                                         params="{title: ")]),
                                                               ensure_ascii=False)), fake.answer(script)], 2, None),
        ("перегрузка 529 → повтор", [fake.api_error(529, "Overloaded"), fake.answer(script)], 2, None),
        ("лимит 429 → повтор", [fake.api_error(429, "Rate limited"), fake.answer(script)], 2, None),
        ("сбой 500 → повтор", [fake.api_error(500, "Internal error"), fake.answer(script)], 2, None),
        ("обрыв сети → повтор", [requests.ConnectionError("Connection reset by peer"), fake.answer(script)], 2, None),
        ("таймаут → повтор", [requests.ReadTimeout("Read timed out"), fake.answer(script)], 2, None),
    ]
    for name, answers, max_calls, must_miss in cases:
        net.queue[:] = copy.deepcopy(answers)
        k, kw, kl = len(net.claude), len(E.waits), len(E.catch.records)
        try:
            s, msgs = A.write_script("Қар неге ақ?")
        except Exception:
            t.bad(f"{name}: {exc_line()}")
            continue
        calls = len(net.claude) - k
        probs = _script_problems(A, s)
        t.need(not probs, f"{name}: " + "; ".join(probs[:3]))
        t.need(calls <= max_calls, f"{name}: запросов к Claude {calls}, ожидалось не больше {max_calls}")
        t.need(msgs and msgs[-1]["role"] == "assistant", f"{name}: переписка без ответа агента")
        src = fake.ANSWERS["script_invented"] if must_miss else script
        t.need(len(s["scenes"]) == len(src["scenes"]) and s["title"] == src["title"], f"{name}: ответ разобран не так")
        if "→ повтор" in name and ("529" in name or "429" in name or "500" in name or "сети" in name
                                   or "таймаут" in name):
            t.need(len(E.waits) - kw == 1 and E.waits[-1] >= 1, f"{name}: нет паузы перед повтором ({E.waits[kw:]})")
        if "max_tokens" in name and calls == 2:
            t.need(net.claude[k + 1]["max_tokens"] > net.claude[k]["max_tokens"],
                   f"{name}: повтор без запаса ({net.claude[k]['max_tokens']} → {net.claude[k + 1]['max_tokens']})")
        if must_miss:
            miss = " ".join(s.get("missing") or [])
            lost = [w for w in must_miss if w not in miss]
            t.need(not lost, f"{name}: в missing нет {lost}")
        if name == "верный":
            req = net.claude[k]
            t.need(req.get("model") == A.script_model(), f"модель {req.get('model')} вместо {A.script_model()}")
            t.need("тамшыларды кішкентай сал" in str(req.get("system")), "правило автора не дошло до сценариста")
            fmt = (req.get("output_config") or {}).get("format") or {}
            t.need(fmt.get("type") == "json_schema", "сценарист без structured outputs (output_config.format)")
            t.need(not fake.schema_problems(fmt.get("schema")),
                   "схема сценария: " + "; ".join(fake.schema_problems(fmt.get("schema"))[:3]))
            t.need(req.get("max_tokens", 0) >= 16000, f"мало max_tokens у сценариста: {req.get('max_tokens')}")
            t.need(not req.get("tools"), "в запросе остался инструмент answer")
            t.need(len(E.catch.records) == kl, "верный ответ: предупреждения в журнале")
    net.queue.clear()
    # урок из «📚 Бағдарлама» доходит до сценариста (шаг 9): метка и «не пересказ учебника»
    net.queue[:] = [fake.answer(script)]
    k = len(net.claude)
    A.write_script("Неге түсте көлеңке қысқа?", lesson={"label": "4-сынып · Жаратылыстану · 19-сабақ",
                                                         "title": "Көлеңкені өзгертуге бола ма?"})
    body = str(net.claude[k]["messages"]) if len(net.claude) > k else ""
    t.need("19-сабақ" in body and "не пересказывай учебник" in body, "сценарист не получил урок")
    net.queue.clear()
    t.need(A._format_ok, "API «не принял» схему — бот перешёл на разбор текста")
    # схемы всех JSON-ответов проходят лимиты structured outputs
    from bot import review as R, media as MD
    for nm, sch in (("сценарий", A.SCRIPT_SCHEMA), ("контролёр", R.REVIEW_SCHEMA), ("кадр", MD.VISION_SCHEMA),
                    ("идеи кадров", A.SHOTS_SCHEMA), ("план", A.PLAN_SCHEMA)):
        pr = fake.schema_problems(A.strict(sch))
        t.need(not pr, f"схема «{nm}»: " + "; ".join(pr[:3]))
    # ответы, с которыми агент не справляется: ролик отменён, автору — понятная причина, без падения
    fails = [("ответы не по делу", [fake.text("нет"), fake.text("не могу"), fake.text("нет"), fake.text("нет")], 4),
             ("Claude перегружен всё время (529)", [fake.api_error(529, "Overloaded")] * 6, 4),
             ("сети нет совсем", [requests.ConnectionError("Connection reset by peer")] * 6, 4),
             ("ключ не подходит (401) — без повторов", [fake.api_error(401, "invalid x-api-key")], 1)]
    for name, answers, limit in fails:
        net.queue[:] = answers
        k_tg, k_cl = len(net.tg), len(net.claude)
        try:
            pid = E.svc.new_project("Неге аспан көк?")
        except Exception:
            t.bad(f"{name}: new_project упал: {exc_line()}")
            continue
        texts = net.texts(k_tg)
        with db.conn() as cn:
            p = db.get(cn.execute("SELECT MAX(id) FROM projects").fetchone()[0])
        t.need(pid is None and p["stage"] == "cancelled", f"{name}: ролик не отменён ({p['stage']})")
        t.need(any("агент не справился" in x for x in texts), f"{name}: автору нет причины ({texts[-1:]})")
        t.need(len(net.claude) - k_cl <= limit, f"{name}: запросов к Claude {len(net.claude) - k_cl}, ожидалось ≤ {limit}")
        if "529" in name:
            t.need(any("недоступен" in x for x in texts), f"{name}: автору не сказано, что Claude недоступен")
        net.queue.clear()
    # учёт: каждый удачный вызов — строка с деньгами и пометкой ролика, неудачные попытки — без денег
    rows = db.usage_since(0)
    good = [r for r in rows if not str(r["stop"]).startswith("сбой")]
    t.need(good and all(r["cost"] > 0 and r["what"] for r in good), "учёт: нет строк с ценой и видом вызова")
    t.need(any(str(r["stop"]).startswith("сбой") and r["cost"] == 0 for r in rows), "учёт: неудачные попытки не видны")
    t.need(any(r["pid"] for r in rows), "учёт: вызовы не привязаны к ролику")
    t.need(abs(A.cost("claude-sonnet-5-5", {"input_tokens": 1_000_000, "output_tokens": 100_000}) - 3.0) < 1e-9,
           "цена Sonnet посчитана не так")
    net.queue.clear()
    db.kv_set("rules", [])
    t.note(f"{len(cases)} ответов + {len(fails)} сбоя, запросов к Claude {len(net.claude)}, строк учёта {len(rows)}")


# ================= 12. 📚 Бағдарлама: урок → 3 вопроса → сценарий =================
async def t12_program(t, E):
    M, svc, db, net = E.M, E.svc, E.db, E.net
    from bot import curriculum as CU
    import glob
    files = sorted(glob.glob(os.path.join(CU.DIR, "*.json")))
    t.need(files, "нет файлов assets/curriculum")
    for f in files:                                     # каждый файл программы читается и без ошибок
        try:
            b = json.load(open(f, encoding="utf-8"))
        except ValueError as e:
            t.bad(f"{os.path.basename(f)}: не JSON ({e})")
            continue
        pr = CU.check(b)
        t.need(not pr, f"{os.path.basename(f)}: " + "; ".join(pr[:3]))
        t.need(os.path.basename(f) == b.get("key", "") + ".json", f"{os.path.basename(f)}: имя файла ≠ key")
    books = CU.books()
    t.need(len(books) == len(files), f"программ прочитано {len(books)} из {len(files)}")
    key = "4-zharatylystanu"
    b = books.get(key)
    if not t.need(b, "нет программы 4-сынып · Жаратылыстану"):
        return
    nums = [ls["n"] for s in b["sections"] for ls in s["lessons"]]
    t.need(nums == list(range(1, 35)) and len(b["sections"]) == 8, f"уроков {len(nums)}, разделов {len(b['sections'])}")
    t.need(CU.check({"key": "Плохой ключ", "grade": "4", "sections": []}), "проверка не видит сломанный файл")
    t.need(CU.label(key, 19) == "4-сынып · Жаратылыстану · 19-сабақ", f"метка урока: {CU.label(key, 19)}")

    def markup(x):
        return [[bt["callback_data"] for bt in row] for row in ((x or {}).get("body", {}).get("reply_markup") or {})
                .get("inline_keyboard", [])]

    async def press(data, msg_id=None, expect=None):
        m = E.msg(text="…")
        if msg_id:
            m["message_id"] = msg_id
        u = E.upd("callback_query", {"id": str(next(E.seq)), "chat_instance": "t", "data": data,
                                     "from": {"id": E.chat, "is_bot": False, "first_name": "Тест"}, "message": m})
        return await E.call(t, f"кнопка {data}", M.on_button, u, expect)

    for n in (3, 19):                               # тест 3 уже открывал уроки — начинаем с чистого листа
        db.kv_set(f"lesson_q:{key}-{n}", None)
        db.kv_set(f"lesson:{key}-{n}", None)
    # меню → раздел 5 → урок 19: ⭐, вопросы Claude, кнопки
    sent = await E.call(t, "/бағдарлама", M.on_text, E.text("/бағдарлама"), "выбери раздел")
    rows_ = markup(sent[-1]) if sent else []
    t.need(sum(1 for r in rows_ if r[0].startswith("a|cursec|")) == 8, "разделов-кнопок не 8")
    t.need(["a|owntopic|0"] in rows_, "в программе нет кнопки «✨ Өз тақырыбым»")
    sent = await press(f"a|cursec|{key}|5", expect="Выбери урок")
    rows = markup(sent[-1]) if sent else []
    t.need([f"a|curles|{key}|{n}" for n in range(17, 24)] == [r[0] for r in rows[:7]], f"уроки раздела 5: {rows[:2]}")
    btn19 = next((bt["text"] for row in sent[-1]["body"]["reply_markup"]["inline_keyboard"] for bt in row
                  if bt["callback_data"].endswith("|19")), "") if sent else ""
    t.need("⭐" in btn19 and "🎬" not in btn19, f"кнопка урока 19 до роликов: «{btn19}»")
    k = len(net.claude)
    sent = await press(f"a|curles|{key}|19", expect="Неге түсте көлеңке қысқа")
    t.need(len(net.claude) == k + 1, f"запросов к Claude {len(net.claude) - k} вместо 1")
    if len(net.claude) > k:
        req = net.claude[k]
        t.need("Көлеңкені өзгертуге бола ма?" in str(req["messages"]), "Claude не получил тему урока")
        fmt = (req.get("output_config") or {}).get("format") or {}
        t.need(fmt and not fake.schema_problems(fmt.get("schema")), "вопросы по уроку без схемы или схема вне лимитов")
    qmsg = next((x for x in reversed(sent or []) if "Неге түсте" in x["text"]), None)
    if not t.need(qmsg, "нет сообщения с вопросами"):
        return
    t.need([f"a|curq|{key}|19|{i}" for i in range(3)] == markup(qmsg)[0], f"кнопки вопросов: {markup(qmsg)[:1]}")
    # выбор вопроса 1 → обычный путь сценария, ролик помнит урок
    k_tg = len(net.tg)
    await press(f"a|curq|{key}|19|0", qmsg["id"], "4-сынып · Жаратылыстану · 19-сабақ")
    with db.conn() as cn:
        pid = cn.execute("SELECT MAX(id) FROM projects").fetchone()[0]
    p = db.get(pid)
    t.need(p["topic"] == "Неге түсте көлеңке қысқа, ал кешке ұзын?" and p["stage"] == "review",
           f"ролик по уроку: «{p['topic']}», этап {p['stage']}")
    t.need(net.find("🎬 #" + str(pid), k_tg), "сценарий по уроку не пришёл")
    t.need((CU.of(pid) or {}).get("label") == "4-сынып · Жаратылыстану · 19-сабақ", f"ролик не помнит урок: {CU.of(pid)}")
    t.need(CU.count(key, 19) == 1, f"счётчик урока 19: {CU.count(key, 19)} вместо 1")
    # у урока 19 — «🎬1», вопросы второй раз не спрашиваем у Claude
    sent = await press(f"a|cursec|{key}|5")
    btn19 = next((bt["text"] for row in sent[-1]["body"]["reply_markup"]["inline_keyboard"] for bt in row
                  if bt["callback_data"].endswith("|19")), "") if sent else ""
    t.need("🎬1" in btn19, f"у урока 19 нет «🎬1»: «{btn19}»")
    sent = await press(f"a|cursec|{key}|5")
    k = len(net.claude)
    sent = await press(f"a|curles|{key}|19", expect="Роликов по уроку: 1")
    t.need(len(net.claude) == k, "вопросы урока спрошены у Claude повторно")
    # «🔄 Другие 3»: сделанное и предложенное не повторяется; старое сообщение выбирает СВОИ вопросы
    k = len(net.claude)
    sent = await press(f"a|curmore|{key}|19", expect="Неге көлеңке ешқашан түсті")
    if t.need(len(net.claude) == k + 1, "«Другие 3» не спросили Claude"):
        body = str(net.claude[k]["messages"])
        t.need("уже были" in body and "Неге бұлтты күні" in body, "Claude не знает, какие вопросы уже были")
    await press(f"a|curq|{key}|19|1", qmsg["id"], "🎬 #")       # кнопка 2 из ПЕРВОГО сообщения
    with db.conn() as cn:
        pid2 = cn.execute("SELECT MAX(id) FROM projects").fetchone()[0]
    t.need(db.get(pid2)["topic"] == "Неге бұлтты күні көлеңке жоқ?", f"старая кнопка взяла «{db.get(pid2)['topic']}»")
    # свой вопрос и номер — ответом на сообщение с вопросами
    new = next((x for x in reversed(net.sent()) if "Неге көлеңке ешқашан түсті" in x["text"]), None)
    await E.call(t, "свой вопрос ответом", M.on_text, E.text("Неге мысықтың көлеңкесі үлкен?", reply=new["id"]),
                 "19-сабақ")
    await E.call(t, "номер ответом", M.on_text, E.text("3", reply=new["id"]), "Ай көлеңкесі")
    with db.conn() as cn:
        last = [db.get(r[0])["topic"] for r in cn.execute("SELECT id FROM projects ORDER BY id DESC LIMIT 2")]
    t.need(last == ["Ай көлеңкесі Жерге түсе ме?", "Неге мысықтың көлеңкесі үлкен?"], f"ответы: {last}")
    t.need(CU.count(key, 19) == 4, f"счётчик урока 19: {CU.count(key, 19)} вместо 4")
    await E.call(t, "/отмена", M.on_text, E.text(f"/отмена {pid2}"), "отменён")
    t.need(CU.count(key, 19) == 3, "отменённый ролик всё ещё в счётчике урока")
    # Claude не ответил — понятная причина и «🔁 Ещё раз», без падения
    net.queue[:] = [fake.api_error(401, "invalid x-api-key")]
    sent = await E.call(t, "сбой Claude", M.on_button, E.button(f"a|curmore|{key}|3"), "Вопросы по уроку не получились")
    t.need(sent and [f"a|curmore|{key}|3"] in markup(sent[-1]), "после сбоя нет кнопки «🔁 Ещё раз»")
    net.queue.clear()
    # учёт расходов видит вопросы по уроку
    t.need(any(r["what"] == "вопросы по уроку" for r in db.usage_since(0)), "вопросы по уроку не в /расходы")
    t.note(f"программ {len(books)}, уроков {len(nums)}, роликов по уроку 19: {CU.count(key, 19)}")


# ================= 13. автокадры из фотобанков =================
def _stock_script():
    s = copy.deepcopy(fake.ANSWERS["script"])
    s["scenes"][3]["params"]["items"].append({"id": "f", "media": "stock:s1", "label": "тікенек"})
    s["scenes"][1]["media"] = {"id": "stock:s2", "move": "auto"}
    s["scenes"][5] = {"template": "scene", "voice": s["scenes"][5]["voice"],
                      "params": {"items": [{"id": "h", "media": "stock:s3", "label": "ілгек"}]}}
    s["stock"] = [{"ref": "s1", "scene": 4, "query": "dried burdock burr close up", "what": "репей крупно",
                   "kind": "photo", "fallback": "icon:hook"},
                  {"ref": "s2", "scene": 2, "query": "snow crystals macro", "what": "снежинки крупно", "kind": "video",
                   "fallback": "snowflake"},
                  {"ref": "s3", "scene": 6, "query": "nothing at all", "what": "липучка", "kind": "photo",
                   "fallback": "icon:hook"}]
    return s


async def t13_stock(t, E):
    M, svc, db, net, A, media = E.M, E.svc, E.db, E.net, E.agent, E.media
    from bot import stock as ST, publish as PB
    # лицензии: CC0, PD и CC BY — да; SA, NC, ND и непонятное — нет
    for lic, ok in (("CC0", True), ("Public domain", True), ("CC BY 4.0", True), ("CC BY 2.0", True),
                    ("CC BY-SA 4.0", False), ("CC BY-NC 2.0", False), ("CC BY-ND 3.0", False), ("GFDL", False),
                    ("", False), ("All rights reserved", False)):
        t.need(ST.license_ok(lic) == ok, f"лицензия «{lic}»: {not ok} вместо {ok}")
    # сценарист: заказ без описания в stock — убирается, как неизвестный кадр
    bad = copy.deepcopy(fake.ANSWERS["script"])
    bad["scenes"][3]["params"]["items"].append({"id": "z", "media": "stock:zz"})
    bad["stock"] = []
    ps = A.parse_script(bad)
    t.need("stock:zz" not in json.dumps(ps["scenes"]), "незаказанный stock:zz остался в сценарии")
    req = A.SCRIPT_SCHEMA["properties"]
    t.need("stock" in req and "stock" in A.SCRIPT_SCHEMA["required"], "в схеме сценария нет stock")
    t.need("КАДРЫ ИЗ ФОТОБАНКА" in A.SYSTEM and "тек үлкендермен" in A.SYSTEM and "«сен»" in A.SYSTEM,
           "в инструкции сценариста нет автокадров или правил шага 9")
    ST.save_key("PIXABAY_API_KEY", "")
    db.kv_set("stock_auto", True)

    def last_pid():
        with db.conn() as cn:
            return cn.execute("SELECT MAX(id) FROM projects").fetchone()[0]

    def stock_left(p):
        return "stock:" in json.dumps(p["script"], ensure_ascii=False) or \
            "stock:" in json.dumps(p["messages"][-1], ensure_ascii=False)

    # А. без ключа Pixabay — Wikimedia: CC BY-SA пропущен, взят CC BY, подпись автора — в описании
    net.queue[:] = [fake.answer(_stock_script())]
    k_tg, k_cl, k_st = len(net.tg), len(net.claude), len(net.stock)
    pid = svc.new_project("Неге киімге тікенек жабысады?")
    p = db.get(pid or last_pid())
    if not t.need(pid and p["stage"] == "review", f"ролик с автокадрами не дошёл до сценария ({p['stage']})"):
        return
    t.need(not stock_left(p), "в сценарии или переписке остался stock:…")
    sc = p["script"]["scenes"]
    item = next((it for it in sc[3]["params"]["items"] if it.get("id") == "f"), {})
    m1 = media.get(item.get("media")) if isinstance(item.get("media"), int) else None
    t.need(m1 and (m1["source"] or {}).get("site") == "Wikimedia Commons" and m1["source"]["license"] == "CC BY 4.0"
           and m1["source"]["author"] == "Ivan Petrov", f"сцена 4: кадр не тот или без лицензии ({item}, "
                                                        f"{(m1 or {}).get('source')})")
    t.need(m1 and m1["info"].get("what"), "кадр из фотобанка не описан для сценариста")
    md = sc[1].get("media") or {}
    t.need(isinstance(md.get("id"), int) and media.get(md["id"]), f"сцена 2: фон не стал кадром медиатеки ({md})")
    h = sc[5]["params"]["items"][0]
    t.need("media" not in h and h.get("obj") == "icon:hook", f"сцена 6 (ничего не нашлось): не значок ({h})")
    t.need(not any("pixabay" in u for u, _ in net.stock[k_st:]), "без ключа запросы ушли в Pixabay")
    rep = net.find(f"🖼 #{pid}: кадры из фотобанков", k_tg)
    t.need(rep and f"#{m1['id'] if m1 else '?'}" in rep["text"] and "не взяла" in rep["text"],
           f"нет отчёта о кадрах ({(rep or {}).get('text', '')[:120]})")
    t.need(net.find("ищу кадры в фотобанках", k_tg), "автору не сказали, что ищу кадры")
    picks = [c for c in net.claude[k_cl:] if "подбираешь реальные кадры" in str(c.get("system"))]
    t.need(len(picks) == 1, f"подбор кадров: запросов к Claude {len(picks)} вместо 1")
    if picks:
        imgs = [x for x in picks[0]["messages"][0]["content"] if x.get("type") == "image"]
        t.need(len(imgs) == 2, f"раскадровок для выбора {len(imgs)} вместо 2 (третьему заказу нечего показать)")
        fmt = (picks[0].get("output_config") or {}).get("format") or {}
        t.need(fmt and not fake.schema_problems(fmt.get("schema")), "подбор кадров без схемы или схема вне лимитов")
    desc, _ = PB.with_labels(p)
    t.need("Ivan Petrov, CC BY 4.0, Wikimedia Commons" in desc, f"в описании нет подписи автора кадра: {desc[-160:]}")
    t.need(any(r["what"] == "подбор кадров" and r["pid"] == pid for r in db.usage_since(0)), "подбор кадров не в /расходы")

    # Б. /ключ pixabay — ключ сохранён, сообщение удалено, ключ скрыт; кадры и видео из Pixabay
    key = "48213977-5f1c2b8e9d0a4b3c6e7f8a9b0"
    sent = await E.call(t, "/ключ pixabay", M.on_text, E.text(f"/ключ pixabay {key}"), "Ключ Pixabay сохранён")
    t.need(any(x["m"] == "deleteMessage" for x in net.tg[-6:]), "сообщение с ключом не удалено из чата")
    t.need(ST.pixabay_key() == key and os.path.exists(E.C.KEYS_FILE), "ключ не сохранился")
    t.need(key not in E.logbuf.mask(f"ключ {key} и https://pixabay.com/api/?key={key}&q=x"), "ключ Pixabay не скрыт")
    leak = [x for x in net.tg if key in json.dumps(x["body"], ensure_ascii=False) and x["m"] != "deleteMessage"]
    t.need(not leak, f"ключ ушёл в чат: {[(x['m'], x['text'][:80]) for x in leak][:2]}")
    net.queue[:] = [fake.answer(_stock_script())]
    k_st = len(net.stock)
    pid2 = svc.new_project("Тікенек пен липучка")
    p2 = db.get(pid2 or last_pid())
    sc = p2["script"]["scenes"]
    m2 = media.get(sc[1].get("media", {}).get("id")) if isinstance((sc[1].get("media") or {}).get("id"), int) else None
    t.need(m2 and m2["kind"] == "video" and m2["path"].endswith(".mp4") and m2["source"]["site"] == "Pixabay",
           f"сцена 2: видео из Pixabay не взято ({(m2 or {}).get('source')})")
    t.need(any("pixabay.com/api/videos" in u for u, _ in net.stock[k_st:]), "видео не искали в Pixabay")
    t.need(not stock_left(p2), "stock:… остался (Pixabay)")
    t.need("video_author_1 / Pixabay" in PB.with_labels(p2)[0], "в описании нет автора видео с Pixabay")
    # «другой кадр»: тот же заказ на правке — показанные раньше кадры не предлагаются снова
    it4 = next(it for it in sc[3]["params"]["items"] if it.get("id") == "f")
    first_src = media.get(it4["media"])["source"]["src"]
    redo = copy.deepcopy(p2["script"])
    for it in redo["scenes"][3]["params"]["items"]:
        if it.get("id") == "f":
            it["media"] = "stock:s1"
    redo["stock"] = [_stock_script()["stock"][0]]
    net.queue[:] = [fake.answer(redo)]
    svc.revise(pid2, "сцена 4 — другой кадр", "preview")
    E.drain_renders()
    p2 = db.get(pid2)
    it4 = next(it for it in p2["script"]["scenes"][3]["params"]["items"] if it.get("id") == "f")
    m3 = media.get(it4.get("media")) if isinstance(it4.get("media"), int) else None
    t.need(m3 and m3["source"]["src"] != first_src, f"«другой кадр» вернул тот же кадр ({(m3 or {}).get('source')})")
    t.need(not stock_left(p2), "stock:… остался после правки")

    # В. /автокадры выкл — фотобанки не трогаем, вместо кадров значки
    await E.call(t, "/автокадры выкл", M.on_text, E.text("/автокадры выкл"), "выключены")
    net.queue[:] = [fake.answer(_stock_script())]
    k_st, k_tg = len(net.stock), len(net.tg)
    pid3 = svc.new_project("Без автокадров")
    p3 = db.get(pid3 or last_pid())
    t.need(len(net.stock) == k_st, "автокадры выключены, а запросы к фотобанкам были")
    t.need(not stock_left(p3) and "media" not in p3["script"]["scenes"][1], "выключено: кадр-заказ не убран")
    rep = net.find(f"🖼 #{pid3}", k_tg)
    t.need(rep and "выключены" in rep["text"], "выключено: автору не сказано, почему значки")
    await E.call(t, "/автокадры", M.on_text, E.text("/автокадры"), "включены")

    # Г. фотобанки не отвечают — ролик всё равно готов, значки вместо кадров, без падения
    net.stock_down = True
    net.queue[:] = [fake.answer(_stock_script())]
    k_tg = len(net.tg)
    try:
        pid4 = svc.new_project("Фотобанки упали")
        p4 = db.get(pid4 or last_pid())
        t.need(p4["stage"] == "review" and not stock_left(p4), f"фотобанки упали: этап {p4['stage']}")
        rep = net.find(f"🖼 #{p4['id']}", k_tg)
        t.need(rep and "не взяла" in rep["text"], "фотобанки упали: нет отчёта")
    finally:
        net.stock_down = False
    # /ключ без ключа, плохой ключ, удаление
    await E.call(t, "/ключ", M.on_text, E.text("/ключ"), "ключ есть ✅")
    await E.call(t, "/ключ pixabay x", M.on_text, E.text("/ключ pixabay x"), "Пример")
    await E.call(t, "/ключ pixabay удалить", M.on_text, E.text("/ключ pixabay удалить"), "удалён")
    t.need(not ST.pixabay_key(), "ключ не удалился")
    net.queue.clear()
    t.note(f"кадров из фотобанков в медиатеке: {sum(1 for m in media.recent(200) if m.get('source'))}, "
           f"запросов к фотобанкам {len(net.stock)}")


# ================= 14. сборка и очереди переживают сбои и перезапуск =================
async def t14_resilience(t, E):
    M, svc, db, net, media = E.M, E.svc, E.db, E.net, E.media
    import bot.service as S
    E.drain_renders()
    # а) превью — впереди финалов, между собой по порядку
    q = S.RenderQueue()
    for it in ((1, "final"), (2, "final"), (3, "preview", 0), (4, "final"), (5, "preview", 1)):
        q.put(it)
    order = [q.get_nowait()[0] for _ in range(5)]
    t.need(order == [3, 5, 1, 2, 4], f"очередь сборки: {order} вместо [3, 5, 1, 2, 4]")
    # б) предел времени по длине ролика; завод — с nice и timeout (убивает всю группу процессов)
    pid = E.mk("ready", voiced=True, video=True)
    p = db.get(pid)
    tp, tf = svc.build_timeout(p, True), svc.build_timeout(p, False)
    t.need(600 <= tp <= 1500 and 1200 <= tf <= 3600 and tf > tp, f"пределы сборки: превью {tp} с, финал {tf} с")
    long = dict(p, voices=[{"file_id": "v", "duration": 60}] * len(p["script"]["scenes"]))
    t.need(svc.build_timeout(long, False) == 3600, "длинный ролик: предел не 60 мин")
    cmd = svc._factory_cmd("job.json", tf)
    if shutil.which("timeout") and shutil.which("nice"):
        t.need(cmd[:3] == ["nice", "-n", "10"] and "timeout" in cmd and str(tf) in cmd, f"команда завода: {cmd[:7]}")

    real_run = S.subprocess.run

    def factory(code=0, tg=False):
        def run(args, cwd=None, env=None, **kw):
            if code == 0:
                shutil.copy(os.path.join(fake.MEDIA, "clip.mp4"), env["VIDEO_OUT"])
            return subprocess.CompletedProcess(args, code, f"TG_MSG_ID={next(net.ids)}\n" if tg else "OK\n", "")
        return run

    svc_review = svc.__dict__.get("_review")
    svc._review = lambda *x, **k: copy.deepcopy(fake.ANSWERS["review"])
    try:
        # в) финал отправляет бот: подпись, кнопки, номер сообщения для правок ответом
        db.update(pid, stage="voiced", video_msg_id=None)
        S.subprocess.run = factory()
        k = len(net.tg)
        svc.render(pid, "final")
        p = db.get(pid)
        vid = next((x for x in net.tg[k:] if x["m"] == "sendVideo"), None)
        t.need(vid and "финал 1080p" in vid["text"] and "a|pubpack" in str(vid["body"].get("reply_markup")),
               "финал: бот не отправил видео с подписью и кнопками")
        t.need(p["stage"] == "ready" and vid and p["video_msg_id"] == vid["id"], "финал: номер сообщения не сохранён")
        # г) Telegram сбоит (429, 502) → пауза и повтор → дошло
        db.update(pid, stage="voiced")
        net.fail_next["sendVideo"] = [(429, "Too Many Requests: retry after 5"), (502, "Bad Gateway")]
        kw_, k = len(E.waits), len(net.tg)
        svc.render(pid, "final")
        t.need(db.get(pid)["video_msg_id"] == next((x["id"] for x in reversed(net.tg) if x["m"] == "sendVideo"), -1)
               and len(E.waits) - kw_ == 2, f"сбои Telegram: повторов {len(E.waits) - kw_}, видео не дошло")
        # д) Telegram не принял (400) — без повторов, видео на сервере, кнопка «📨 Отправить ещё раз»
        db.update(pid, stage="voiced")
        net.fail_next["sendVideo"] = [(400, "Bad Request: file is too big")]
        kw_, k = len(E.waits), len(net.tg)
        svc.render(pid, "final")
        p = db.get(pid)
        warn = net.find("в Telegram не ушло", k)
        t.need(warn and f"a|resend|{pid}" in str(warn["body"].get("reply_markup")) and p["stage"] == "ready"
               and os.path.exists(p["video"]) and len(E.waits) == kw_, "отказ Telegram: нет кнопки или лишние повторы")
        sent = await E.call(t, "📨 Отправить ещё раз", M.on_button, E.button(f"a|resend|{pid}"), quiet=True)
        last = next((x for x in reversed(net.tg) if x["m"] == "sendVideo"), None)
        t.need(last and db.get(pid)["video_msg_id"] == last["id"], "«📨 Отправить ещё раз» не отправило видео")
        # е) больше 48 МБ — пережать перед отправкой
        shrunk = []
        svc._shrink = lambda path: shrunk.append(path) or path
        svc.TG_LIMIT = 1000
        try:
            svc._send_video(p["video"], "тест", name="t.mp4")
        finally:
            svc.__dict__.pop("_shrink", None)
            svc.__dict__.pop("TG_LIMIT", None)
        t.need(shrunk, "видео больше лимита Telegram не пережато")
        # ж) завод не уложился в предел → «сборка шла дольше N минут», ролик не «на сборке» навсегда
        db.update(pid, stage="voiced")
        S.subprocess.run = factory(code=124)
        svc.build_timeout = lambda p_, pr: 0
        try:
            svc.render(pid, "final")
            t.bad("предел времени: исключения нет")
        except subprocess.TimeoutExpired:
            pass
        finally:
            svc.__dict__.pop("build_timeout", None)
    finally:
        S.subprocess.run = real_run
        if svc_review is None:
            svc.__dict__.pop("_review", None)
        net.fail_next.clear()
    # е2) настоящее пережатие ffmpeg (вне заглушки завода)
    src = _copy_tmp(media, "clip.mp4")
    small = svc._shrink(src)
    t.need(small != src and os.path.exists(small) and media.probe(small)[0], "пережатие ffmpeg не дало видео")
    # з) «Применить», /откат и /обновить ждут любую работу, а не только сборку
    E.drain_renders()
    with open(M.UPDATE_ZIP, "wb") as f:
        f.write(b"PK")
    k = len(net.tg)
    with svc._task("Зерек пишет сценарий #77"):
        M.do_apply()
        M.do_rollback()
    t.need(net.find("Сейчас: Зерек пишет сценарий #77", k) and net.find("откат когда закончу", k),
           "«Применить»/откат не ждут сценарий")
    svc.media_batch.append(1)
    t.need(M.busy() == "описываю присланные кадры", f"кадры в работе не видны: «{M.busy()}»")
    svc.media_batch.clear()
    t.need(M.busy() == "", f"бот свободен, а busy: «{M.busy()}»")
    os.remove(M.UPDATE_ZIP)
    # и) перезапуск: оборванный сценарий — отменён с «🔁 Написать заново»; присланные кадры — дописываются
    wr = db.create("Оборванная тема", None)
    db.update(wr, stage="writing")
    net.add_file("photo1", os.path.join(fake.MEDIA, "photo.jpg"))
    m_done = media.store(_copy_tmp(media, "photo.jpg"), "photo", ".jpg", "уже описан")
    i_new = db.inbox_add("photo", "photo1", ".jpg", "метель", None, 4242)
    i_done = db.inbox_add("photo", "x", ".jpg", "", None, None)
    db.inbox_set(i_done, state="done", mid=m_done["id"])
    i_stuck = db.inbox_add("photo", "bad", ".jpg", "", None, None)
    db.inbox_tried(i_stuck)
    db.inbox_tried(i_stuck)
    real_start = threading.Thread.start
    threading.Thread.start = lambda self_: None
    k = len(net.tg)
    try:
        s2 = S.Service(svc.ui)
    finally:
        threading.Thread.start = real_start
    t.need(db.get(wr)["stage"] == "cancelled", "после перезапуска сценарий остался «writing»")
    w = net.find(f"#{wr} «Оборванная тема»: сценарий не дописался", k)
    t.need(w and f"a|rewrite|{wr}" in str(w["body"].get("reply_markup")), "нет сообщения с «🔁 Написать заново»")
    t.need(net.find("После перезапуска: дописываю присланные кадры (1)", k), "нет сообщения о кадрах после перезапуска")
    items = list(s2.media_q.queue)
    t.need(len(items) == 1 and items[0][6] == i_new, f"в очереди кадров после перезапуска: {items}")
    t.need(not [x for x in db.inbox_list("new") if x["id"] == i_stuck], "кадр, дважды обрывавший работу, не убран")
    E.svc_media = s2
    while not s2.media_q.empty():                       # как фоновый поток нового сервиса
        it = s2.media_q.get_nowait()
        s2._media_one(*it)
        s2.media_q.task_done()
    s2._flush_media()
    summ = net.find("📷 В медиатеке (2)", k)
    t.need(summ and f"#{m_done['id']} " in summ["text"], "сводка после перезапуска без уже описанного кадра")
    t.need(not db.inbox_list("new") and not db.inbox_list("done"), "входящие после сводки не очищены")
    net.queue[:] = [fake.answer(fake.ANSWERS["script"])]
    await E.call(t, "🔁 Написать заново", M.on_button, E.button(f"a|rewrite|{wr}"), "🎬 #")
    with db.conn() as cn:
        last = db.get(cn.execute("SELECT MAX(id) FROM projects").fetchone()[0])
    t.need(last["topic"] == "Оборванная тема" and last["stage"] == "review", "«Написать заново» не написал сценарий")
    net.queue.clear()
    t.note(f"превью до {tp // 60} мин, финал до {tf // 60} мин; Telegram: повтор, отказ, пережатие; перезапуск")


def _copy_tmp(media, name):
    dst = os.path.join(media.MEDIA_DIR, f"tmp_test_{name}")
    shutil.copy(os.path.join(fake.MEDIA, name), dst)
    return dst


# ================= 15. поиск роликов: отсев, спрос, идея визуала; «✨ Өз тақырыбым» =================
async def t15_research(t, E):
    M, svc, db, net, C = E.M, E.svc, E.db, E.net, E.C
    from bot import ideas
    old_key = C.YOUTUBE_API_KEY
    C.YOUTUBE_API_KEY = "test-youtube-key"
    try:
        k_yt, k_cl, k_tg = len(net.yt), len(net.claude), len(net.tg)
        svc.add_idea_checked("Дзюдода неге құлау қауіпсіз?")
        x = net.find("✅ В трекере", k_tg)
        txt = (x or {}).get("text", "")
        t.need("📈 Спрос: средний" in txt and "подошло 3 из 4" in txt, f"спрос посчитан не так: {txt[:200]}")
        t.need("Karate" not in txt and "💡 Идея визуала" in txt, "каратэ не отсеяно или нет идеи визуала")
        qs = [y.get("q", "") for y in net.yt[k_yt:]]
        t.need(any(q.endswith("for kids science experiment") for q in qs), f"запрос не на английском + for kids: {qs}")
        t.need(all(y.get("safeSearch") == "strict" for y in net.yt[k_yt:]), "поиск без safeSearch=strict")
        flt = [c for c in net.claude[k_cl:] if "отбираешь референсы" in str(c.get("system"))]
        t.need(len(flt) == 1 and flt[0].get("model") == E.agent.HAIKU, "отсев референсов не через Haiku")
        k_yt = len(net.yt)
        r = ideas.research("Дзюдода неге құлау қауіпсіз?")
        t.need(len(net.yt) == k_yt and r and r.get("kept") == 3, "повторный поиск не из кэша")
        # сценарий получает идею визуала, автор видит спрос
        net.queue[:] = [fake.answer(fake.ANSWERS["script"])]
        k_cl, k_tg = len(net.claude), len(net.tg)
        pid = svc.new_project("Неге түсте көлеңке қысқа?")
        req = next((c for c in net.claude[k_cl:] if "сценарист детского научного" in str(c.get("system"))), {})
        t.need("наглядно показывают в похожих роликах" in str(req.get("messages")), "идея визуала не дошла до сценариста")
        x = net.find(f"🎬 #{pid}", k_tg)
        t.need(x and "📈 Спрос" in x["text"], "в сообщении сценария нет спроса")
        # «✨ Өз тақырыбым»: кнопка → ответом тема → сразу сценарий
        sent = await E.call(t, "✨ Өз тақырыбым", M.on_button, E.button("a|owntopic|0"), "ОТВЕТЬ на это сообщение")
        own = next((x for x in sent if "Өз тақырыбым" in x["text"]), None)
        net.queue[:] = [fake.answer(fake.ANSWERS["script"])]
        if own:
            await E.call(t, "своя тема ответом", M.on_text, E.text("Наурыз көже неге жеті дәмнен?", reply=own["id"]),
                         "🎬 #")
            with db.conn() as cn:
                last = db.get(cn.execute("SELECT MAX(id) FROM projects").fetchone()[0])
            t.need(last["topic"] == "Наурыз көже неге жеті дәмнен?", f"своя тема: «{last['topic']}»")
        net.queue.clear()
        sent = await E.call(t, "/start", M.on_text, E.text("/start"), "/shorts")
        t.need(sent and "a|owntopic|0" in str(sent[-1]["body"].get("reply_markup")), "под /start нет «✨ Өз тақырыбым»")
    finally:
        C.YOUTUBE_API_KEY = old_key
    t.note("спрос и отсев (каратэ — мимо), кэш, идея визуала в сценарии, своя тема")


# ================= 16. экономия API (шаг 6) =================
async def t16_economy(t, E):
    svc, db, net, A = E.svc, E.db, E.net, E.agent
    u = {"input_tokens": 1000, "cache_creation_input_tokens": 2000, "cache_creation": {"ephemeral_1h_input_tokens": 2000},
         "cache_read_input_tokens": 10000, "output_tokens": 500}
    t.need(abs(A.cost("claude-sonnet-5-5", u) - 0.016) < 1e-9, f"цена с кэшем 1 ч: {A.cost('claude-sonnet-5-5', u)}")

    def cached(req):
        sy = req.get("system")
        return isinstance(sy, list) and sy and (sy[-1].get("cache_control") or {}).get("ttl") == "1h"
    k = len(net.claude)
    net.queue[:] = [fake.answer(fake.ANSWERS["script"])]
    A.write_script("Қар неге ақ?")
    t.need(len(net.claude) > k and cached(net.claude[k]), "инструкция сценариста без кэша на 1 час")
    k = len(net.claude)
    E.review.ai_review(os.path.join(fake.MEDIA, "clip.mp4"), fake.ANSWERS["script"], [])
    t.need(len(net.claude) > k and cached(net.claude[k]), "инструкция контролёра без кэша на 1 час")
    # правка анимации — Sonnet, без истории, только изменённые сцены; текст — модель из /модель
    db.kv_set("agent_model", A.MODELS["fable"])
    pid = E.mk("approved", voiced=False)
    before = db.get(pid)["script"]
    k = len(net.claude)
    svc.revise(pid, "пусть Зерек удивится в начале", "preview")
    E.drain_renders()
    req = net.claude[k] if len(net.claude) > k else {}
    t.need(req.get("model") == A.ANIM_MODEL and len(req.get("messages") or []) == 1
           and "Верни ТОЛЬКО изменённые сцены" in str(req.get("messages")), "правка анимации не сценами / не Sonnet")
    after = db.get(pid)["script"]
    t.need(after["scenes"][0]["params"].get("emotion") == "surprised" and after["scenes"][1:] == before["scenes"][1:]
           and [x["voice"] for x in after["scenes"]] == [x["voice"] for x in before["scenes"]],
           "правка сценами: изменилось не то")
    t.need(db.get(pid)["messages"][-1]["role"] == "assistant", "история после правки сценами не сохранилась")
    k = len(net.claude)
    net.queue[:] = [fake.answer(fake.ANSWERS["script"])]
    svc.revise(pid, "крючок смешнее")
    t.need(len(net.claude) > k and net.claude[k].get("model") == A.MODELS["fable"], "правка текста не той моделью")
    db.kv_set("agent_model", None)
    # мелкие задачи — Haiku
    from bot import curriculum as CU
    k = len(net.claude)
    CU.questions("4-zharatylystanu", 21)
    A.shot_ideas(fake.ANSWERS["script"])
    svc.look_change("субтитры крупнее")
    models = [c.get("model") for c in net.claude[k:]]
    t.need(models and all(m == A.HAIKU for m in models), f"мелкие задачи не через Haiku: {models}")
    # финал с той же картинкой, что проверенное превью, — без Claude; картинка другая — с Claude
    pid = E.mk("ready", voiced=True, video=True)
    p = db.get(pid)
    db.kv_set(f"review_ok_{pid}", svc.vis_hash(p["script"]))
    k = len(net.claude)
    res = svc._review(pid, p["video"], "нет.json", final=True)
    t.need(len(net.claude) == k and res and "повторно не смотрел" in res["summary"], "финал проверялся Claude заново")
    db.kv_set(f"review_ok_{pid}", "другая")
    svc._review(pid, p["video"], "нет.json", final=True)
    t.need(len(net.claude) == k + 1, "финал с новой картинкой не проверен Claude")
    # автопилот: изменённые сцены — контролёру
    pid = E.mk("approved")
    svc._silent_fix(pid, "Исправь по замечаниям контролёра: сцена 1: крупнее")
    t.need(db.kv_get(f"focus_{pid}") == [1], f"автопилот не запомнил изменённые сцены: {db.kv_get(f'focus_{pid}')}")
    t.note("кэш 1 ч, правка сценами (Sonnet), Fable — только текст, Haiku для мелочей, финал без повторной проверки")


# ================= 17. копии и порядок (шаг 7) =================
def t17_backups(t, E):
    svc, db, C = E.svc, E.db, E.C
    import datetime
    import sqlite3
    bdir = svc.BACKUPS
    os.makedirs(bdir, exist_ok=True)
    for i in range(20):
        d = (datetime.date.today() - datetime.timedelta(days=30 + i)).isoformat()
        open(os.path.join(bdir, f"bot-{d}.db"), "wb").close()
    db.kv_set("shot_ask_999999", {"pid": 1, "scene": 0})
    db.kv_set("rules_keep_test", [1])
    with db.conn() as cn:
        cn.execute("UPDATE kv SET ts=? WHERE k IN ('shot_ask_999999', 'rules_keep_test')", (time.time() - 100 * 86400,))
    old_build = os.path.join(C.DATA, "build", "9999-final")
    os.makedirs(old_build, exist_ok=True)
    os.utime(old_build, (time.time() - 3 * 86400,) * 2)
    tmpf = os.path.join(E.media.MEDIA_DIR, "tmp_old.jpg")
    open(tmpf, "wb").close()
    os.utime(tmpf, (time.time() - 3 * 86400,) * 2)
    svc.daily()
    today = os.path.join(bdir, f"bot-{datetime.date.today().isoformat()}.db")
    ok = os.path.exists(today)
    if ok:
        n = sqlite3.connect(today).execute("SELECT COUNT(*) FROM projects").fetchone()[0]
        t.need(n > 0, "копия базы пустая")
    t.need(ok, "ежедневная копия базы не сделана")
    t.need(len([f for f in os.listdir(bdir) if f.startswith("bot-")]) == svc.KEEP_BACKUPS, "старые копии не убраны")
    t.need(db.kv_get("shot_ask_999999") is None and db.kv_get("rules_keep_test") == [1], "уборка kv: не то удалено")
    t.need(not os.path.exists(old_build) and not os.path.exists(tmpf), "брошенная сборка или недокачанный файл не убраны")
    lock = os.path.join(C.DATA, "requirements-lock.txt")
    t.need(os.path.exists(lock) and "==" in open(lock, encoding="utf-8").read(), "версии библиотек не записаны")
    # расходы за неделю выше обычного — предупреждение
    now = time.time()
    with db.conn() as cn:
        cn.execute("DELETE FROM usage")
        for wk, cost in ((0, 6.0), (1, 1.0), (2, 1.2), (3, 0.9)):
            cn.execute("INSERT INTO usage(ts,model,what,cost,stop) VALUES(?,?,?,?,?)",
                       (now - wk * 7 * 86400 - 3600, "claude-sonnet-5-5", "сценарий", cost, "end_turn"))
    k = len(E.net.tg)
    t.need(svc.spend_alert() and E.net.find("💰 Расходы на Claude за неделю", k), "нет предупреждения о расходах")
    with db.conn() as cn:
        cn.execute("UPDATE usage SET cost=1.1 WHERE cost=6.0")
    t.need(not svc.spend_alert(), "предупреждение при обычных расходах")
    # видео опубликованного ролика урока не удаляется уборкой (нужно для сборника)
    from bot import curriculum as CU
    pid = E.mk("published", voiced=True, video=True)
    CU.add_video("4-zharatylystanu", 22, pid)
    v = db.get(pid)["video"]
    os.utime(v, (now - 60 * 86400,) * 2)
    svc.cleanup()
    t.need(os.path.exists(v), "уборка удалила видео ролика урока")
    t.note("копия базы, 14 дней, уборка kv/сборок/файлов, версии библиотек, предупреждение о расходах")


# ================= 18. сборник по уроку (шаг 11) =================
async def t18_compilation(t, E):
    M, svc, db, net = E.M, E.svc, E.db, E.net
    import bot.service as S
    from bot import curriculum as CU, dl, publish as PB, compilation as CP
    key, n = "4-zharatylystanu", 21
    db.kv_set(f"lesson:{key}-{n}", None)
    shorts = []
    for i in range(3):
        pid = E.mk("ready", voiced=True, video=True, topic=f"Тест Shorts {i + 1}")
        CU.add_video(key, n, pid)
        shorts.append(pid)
    sent = await E.call(t, "/сборник", M.on_text, E.text("/сборник"), "Выбери урок")
    t.need(sent and f"a|comp|{key}|{n}" in str(sent[-1]["body"].get("reply_markup")), "в списке нет урока 21")
    await E.call(t, "/сборник 24", M.on_text, E.text("/сборник 24"), "готовых Shorts: 0")
    k_tg = len(net.tg)
    await E.call(t, "📼 урок 21", M.on_button, E.button(f"a|comp|{key}|{n}"), "📼 Сборник из Shorts")
    with db.conn() as cn:
        cid = cn.execute("SELECT MAX(id) FROM projects").fetchone()[0]
    p = db.get(cid)
    t.need(p["stage"] == "review" and len(p["script"]["scenes"]) == CP.expected(3) == 11,
           f"сценарий сборника: этап {p['stage']}, фраз {len(p['script']['scenes'])}")
    t.need(CP.meta(cid) and CP.meta(cid)["shorts"] == shorts, "сборник не помнит свои Shorts")
    t.need(not any(x["id"] == cid for x in svc.lesson_finished(key, n)), "сборник считается Shorts урока")
    # запись — как обычно; сборка: связки — заводом (заглушка), куски — настоящим ffmpeg в 16:9
    db.update(cid, stage="voiced", voices=[{"file_id": f"v{i}", "duration": 2} for i in range(11)])
    real_run = S.subprocess.run
    calls = []

    def run(args, cwd=None, env=None, **kw):
        if any("factory.render" in str(a) for a in args):
            calls.append(json.load(open(args[-1], encoding="utf-8")))
            shutil.copy(os.path.join(fake.MEDIA, "clip.mp4"), env["VIDEO_OUT"])
            return subprocess.CompletedProcess(args, 0, "OK\n", "")
        return real_run(args, cwd=cwd, env=env, **kw)
    host, start = dl.host, dl.start
    dl.host, dl.start = (lambda: "203.0.113.5"), (lambda: True)
    S.subprocess.run = run
    k_tg = len(net.tg)
    try:
        svc.render(cid, "final")
    except Exception:
        t.bad(f"сборка сборника: {exc_line()}")
    finally:
        S.subprocess.run = real_run
        dl.host, dl.start = host, start
    p = db.get(cid)
    t.need(p["stage"] == "ready" and p.get("video") and os.path.exists(p["video"]), f"сборник не готов ({p['stage']})")
    plan = CP.plan(3)
    t.need(len(calls) == sum(1 for x in plan if x[0] != "short"), f"заводу кусков {len(calls)}")
    t.need(any(c["scenes"][0].get("sub") == "Ойлан!" and c["scenes"][0].get("dur") == 4 for c in calls),
           "нет паузы «Ойлан!»")
    if p.get("video") and os.path.exists(p["video"]):
        w, h, dur = E.media.probe(p["video"])
        t.need((w, h) == (1920, 1080), f"сборник не 16:9: {w}×{h}")
        t.need(abs(dur - 2.5 * len(plan)) < 2.5, f"длина {dur:.1f} с вместо ≈{2.5 * len(plan):.1f}")
    msg = net.find(f"📼 #{cid} готов", k_tg)
    t.need(msg and "http://203.0.113.5:8765/dl/" in msg["text"], "нет ссылки на полное качество")
    tc = (CP.meta(cid) or {}).get("timecodes", "")
    t.need(tc.startswith("0:00 Кіріспе") and "1-сұрақ:" in tc and "Викторина" in tc, f"таймкоды: {tc[:120]}")
    t.need(any(x["m"] == "sendVideo" for x in net.tg[k_tg:]), "копия сборника не отправлена")
    token = re.search(r"/dl/([^/\s]+)/", (msg or {}).get("text", ""))
    t.need(token and dl.lookup(token.group(1)) and dl.lookup(token.group(1))[0] == p["video"] and not dl.lookup("x"),
           "ссылка не ведёт к файлу сборника")
    import datetime as _dt
    pkg = PB.package(p, _dt.date.today() + _dt.timedelta(days=3))
    t.need("#shorts" not in pkg and "0:00 Кіріспе" in pkg and "Связанное видео" in pkg and "21-сабақ" in pkg,
           "пакет публикации сборника не тот")
    # сценарий с другим числом фраз — понятная ошибка, а не кривое видео
    db.update(cid, stage="voiced", script=dict(p["script"], scenes=p["script"]["scenes"][:5]))
    try:
        svc.render(cid, "final")
        t.bad("сборник с 5 фразами собрался")
    except RuntimeError as e:
        t.need("фраз" in str(e), f"ошибка без понятной причины: {e}")
    t.note(f"сборник 3 Shorts: {len(plan)} кусков, 16:9, таймкоды, ссылка, пакет")


# ================= 5. правки: текст фраз и голос сохраняются =================
def t5_revise(t, E):
    svc, db, net, A = E.svc, E.db, E.net, E.agent
    E.drain_renders()
    s0 = fake.ANSWERS["script"]

    def changed(voice_idx=None, scenes=None, emotion="laugh", look=None):
        s = copy.deepcopy(s0)
        s["scenes"][0]["params"]["emotion"] = emotion            # картинка поменялась
        if voice_idx is not None:
            s["scenes"][voice_idx]["voice"] += " Өте қызық!"
        if scenes:
            s["scenes"] = s["scenes"][:scenes]
        if look:
            s["look_request"] = look
        return fake.answer(s)

    # а) озвучен полностью, правка анимации — голос весь прежний, сразу пересборка
    pid = E.mk("ready", voiced=True, video=True)
    before = db.get(pid)["voices"]
    net.queue[:] = [changed()]
    k = len(net.tg)
    svc.revise(pid, "облако сделай больше", "video")
    p = db.get(pid)
    t.need(p["stage"] == "voiced", f"правка видео: этап {p['stage']} вместо voiced")
    t.need(p["voices"] == before, "правка видео: голос потерян")
    t.need(p["script"]["scenes"][0]["params"].get("emotion") == "laugh", "правка видео: новый сценарий не сохранён")
    t.need([s["voice"] for s in p["script"]["scenes"]] == [s["voice"] for s in s0["scenes"]], "правка видео: текст фраз изменился")
    got = E.drain_renders()
    t.need((pid, "preview", 0) in got and (pid, "final") not in got,
           f"правка видео: вместо быстрого превью с голосом — {got}")
    t.need(db.kv_get(f"hold_{pid}"), "правка видео: финал не ждёт кнопку")
    t.need(any("голос прежний" in x for x in net.texts(k)), "правка видео: нет сообщения «голос прежний»")
    job = svc._job(db.get(pid), preview=True)
    t.need(all(sc.get("audio_file_id") or sc.get("audio_path") for sc in job["scenes"]),
           "превью озвученного ролика собирается без голоса")
    svc.build_final(pid)
    t.need((pid, "final") in E.drain_renders() and not db.kv_get(f"hold_{pid}"), "«🏭 Собрать финал» не сработал")
    # б) агент всё-таки изменил фразу 2 — перезаписать только её, остальной голос сохранён
    pid = E.mk("ready", voiced=True, video=True)
    before = db.get(pid)["voices"]
    net.queue[:] = [changed(voice_idx=1)]
    k = len(net.tg)
    svc.revise(pid, "добавь восклицание", "video")
    p = db.get(pid)
    t.need(p["stage"] == "approved", f"изменилась фраза: этап {p['stage']} вместо approved")
    t.need(p["voices"][1] is None and p["voices"][0] == before[0] and p["voices"][2:] == before[2:],
           "изменилась фраза: голос сохранился не так")
    t.need(any("изменился текст фраз 2" in x for x in net.texts(k)), "изменилась фраза: автору не сказали, какую перезаписать")
    E.drain_renders()
    # б2) знак препинания в фразе (а не слова) и сцены переставлены — голос остаётся при своей фразе
    pid = E.mk("ready", voiced=True, video=True)
    before = db.get(pid)["voices"]
    s = copy.deepcopy(s0)
    s["scenes"][0]["voice"] = s["scenes"][0]["voice"].rstrip("!.?") + "?"
    s["scenes"][1], s["scenes"][2] = s["scenes"][2], s["scenes"][1]
    net.queue[:] = [fake.answer(s)]
    svc.revise(pid, "в первой фразе в конце вопросительный знак", "video")
    p = db.get(pid)
    t.need(p["stage"] == "voiced" and p["voices"][0] == before[0] and p["voices"][1] == before[2]
           and p["voices"][2] == before[1], f"«!»→«?» или перестановка сцен сбросили голос: {p['stage']}")
    E.drain_renders()
    # в) правка текста на этапе сценария
    pid = E.mk("review")
    old_mid = db.get(pid)["review_msg_id"]
    net.queue[:] = [changed(voice_idx=0)]
    svc.revise(pid, "крючок смешнее")
    p = db.get(pid)
    t.need(p["stage"] == "review" and p["review_msg_id"] != old_mid and len(p["messages"]) == 4,
           "правка сценария: не сохранилась")
    # г) автопилот: агент тронул текст — текст фраз возвращается прежний
    pid = E.mk("approved")
    net.queue[:] = [changed(voice_idx=2)]
    ok = svc._silent_fix(pid, "Исправь по замечаниям контролёра: сцена 1: крупнее")
    p = db.get(pid)
    t.need(ok and [s["voice"] for s in p["script"]["scenes"]] == [s["voice"] for s in s0["scenes"]],
           "автопилот: текст фраз изменился")
    t.need(p["script"]["scenes"][0]["params"].get("emotion") == "laugh", "автопилот: правка анимации потерялась")
    # д) автопилот: агент выкинул сцены — правку не берём
    pid = E.mk("approved")
    net.queue[:] = [changed(scenes=4)]
    t.need(not svc._silent_fix(pid, "Исправь") and len(db.get(pid)["script"]["scenes"]) == len(s0["scenes"]),
           "автопилот: принял сценарий с другим числом сцен")
    # е) правка с пожеланием к общему виду
    pid = E.mk("approved")
    net.queue[:] = [changed(look="субтитры крупнее")]
    svc.revise(pid, "субтитры крупнее во всех роликах", "preview")
    t.need(E.LOOK.load().get("subtitle_size") == fake.ANSWERS["look"]["changes"]["subtitle_size"],
           "правка с look_request: общий вид не изменился")
    E.svc.look_reset()
    E.drain_renders()
    # ж) когда править нельзя
    k = len(net.tg)
    svc.revise(E.mk("rendering", voiced=True), "что угодно", "video")
    svc.revise(E.mk("published", voiced=True, video=True), "что угодно", "video")
    texts = " ".join(net.texts(k))
    t.need("сейчас собирается" in texts and "уже нельзя править" in texts, "правка во время сборки/после публикации")
    net.queue.clear()
    for rec in E.catch.records:
        if rec.levelno >= logging.ERROR:
            t.bad("в журнале " + LogCatch.text(rec))
    t.note("голос сохраняется, текст фраз не меняется, 7 случаев")


# ================= 8. медиатека: JPEG, HEIC, видео =================
def t8_media(t, E):
    from PIL import Image
    svc, net, media, db = E.svc, E.net, E.media, E.db
    rot = os.path.join(E.C.DATA, "t8-rot.jpg")
    im = Image.open(os.path.join(fake.MEDIA, "photo.jpg"))
    exif = im.getexif()
    exif[0x0112] = 6                                       # «повернуть на 90°» — как пишет телефон
    im.save(rot, "JPEG", exif=exif)
    bad = os.path.join(E.C.DATA, "t8-bad.heic")
    with open(bad, "wb") as f:
        f.write(b"\0" * 2000)
    files = [("t8jpg", "photo", ".jpg", "photo.jpg", (480, 360)), ("t8heic", "photo", ".heic", "photo.heic", (300, 400)),
             ("t8mp4", "video", ".mp4", "clip.mp4", (240, 432)), ("t8rot", "photo", ".jpg", rot, (360, 480))]
    for fid, kind, ext, name, _ in files:
        net.add_file(fid, name if os.path.isabs(name) else os.path.join(fake.MEDIA, name))
    net.add_file("t8bad", bad)
    threading.Thread(target=svc._media_worker, daemon=True).start()       # настоящий фоновый разбор, как в боте
    k, last = len(net.tg), (media.recent(1) or [{"id": 0}])[0]["id"]
    for i, (fid, kind, ext, _, _) in enumerate(files):
        svc.on_media(kind, fid, ext, 10_000, "тест" if i == 0 else "", None, 900 + i)
    svc.on_media("photo", "t8bad", ".heic", 2000, "", None, 990)
    svc.media_q.join()
    end = time.time() + 15
    while time.time() < end and not any("📷 В медиатеке" in x for x in net.texts(k)):
        time.sleep(0.2)
    texts = net.texts(k)
    t.need(any("📷 В медиатеке (4)" in x for x in texts), "нет сводки «📷 В медиатеке (4)»: " + str(texts[-2:])[:200])
    t.need(any("Кадр не сохранился" in x and "HEIC" in x for x in texts), "битый HEIC: нет понятной причины")
    got = [m for m in reversed(media.recent(10)) if m["id"] > last]
    t.need(len(got) == 4, f"сохранено кадров {len(got)} вместо 4")
    for m, (fid, kind, ext, name, wh) in zip(got, files):
        label = os.path.basename(name)
        t.need(m["kind"] == kind, f"{label}: вид {m['kind']}")
        t.need((m["w"], m["h"]) == wh, f"{label}: размер {m['w']}×{m['h']} вместо {wh[0]}×{wh[1]}")
        t.need(m["path"] and os.path.exists(m["path"]) and m["path"].startswith(E.media.MEDIA_DIR),
               f"{label}: файла нет в медиатеке")
        t.need(m["thumb"] and os.path.exists(m["thumb"]), f"{label}: нет миниатюры")
        t.need((m["info"] or {}).get("title") == fake.ANSWERS["vision"]["title"], f"{label}: нет описания Claude")
        if kind == "video":
            t.need(abs((m["dur"] or 0) - 2.5) < 0.3, f"{label}: длина {m['dur']}")
    t.need(not [f for f in os.listdir(media.MEDIA_DIR) if f.startswith("tmp_")], "остались временные файлы")
    k = len(net.tg)
    svc.on_media("video", "t8big", ".mp4", 25_000_000)
    t.need(any("больше 20 МБ" in x for x in net.texts(k)), "файл 25 МБ: нет объяснения")
    t.note("JPEG, HEIC, видео, поворот по EXIF, битый HEIC, 25 МБ")


# ================= 9. пакет публикации =================
def t9_publish(t, E):
    svc, db, net, publish = E.svc, E.db, E.net, E.publish
    s = copy.deepcopy(fake.ANSWERS["script"])
    s.update(title="Су <қайнайды> & «мұз»", youtube_title='Неге "су" қайнайды? <b>жоқ</b> & т.б.',
             description="a < b & c > d, «тырнақша» және 'бір'", tags=["<тег>", "&", "ғылым"])
    now = publish.now()

    def check(pid, label):
        k = len(net.tg)
        svc.pubpack(pid)
        x = next((x for x in net.sent(k) if x["m"] == "sendMessage" and "→ YouTube" in x["text"]), None)
        if not t.need(x, f"{label}: нет пакета"):
            return None
        t.need(x["body"].get("parse_mode") == "HTML", f"{label}: без parse_mode HTML")
        probs, code = fake.html_problems(x["text"])
        t.need(not probs, f"{label}: HTML не примет Telegram: {probs[:3]}")
        btns = [b["callback_data"] for row in (x["body"].get("reply_markup") or {}).get("inline_keyboard", [])
                for b in row]
        ymd = next((b.split("|")[3] for b in btns if b.startswith(f"a|sched|{pid}|")), None)
        if not t.need(ymd, f"{label}: нет кнопки «✅ Запланировала»"):
            return None
        day = datetime.datetime.strptime(ymd, "%Y%m%d").date()
        at = datetime.datetime.combine(day, datetime.time(publish.PUB_HOUR), now.tzinfo)
        t.need(at > now, f"{label}: дата публикации {day:%d.%m} {publish.PUB_HOUR}:00 уже прошла")
        t.need(publish.human(day) in x["text"], f"{label}: дата в тексте не та")
        return day, code, x["text"]

    pid = E.mk("ready", voiced=True, video=True, script=s)
    got = check(pid, "новый ролик")
    if got:
        day, code, text = got
        t.need(code and code[0] == s["youtube_title"] + " #shorts", f"название в пакете: {code[:1]}")
        t.need(len(code) >= 2 and code[1] == s["description"], "описание в пакете не то")
        t.need(day == publish.free_days(1)[0], "предложен не ближайший свободный день")
        t.need(any(x["m"] == "copyMessage" for x in net.tg[-3:]), "видео не повторено перед пакетом")
    # ролик уже стоял в расписании, но тот день прошёл — пакет предлагает новый день
    old = E.mk("published", voiced=True, video=True)
    publish.take(now.date() - datetime.timedelta(days=3), old)
    check(old, "день прошёл")
    # занятые дни не предлагаются
    busy = E.mk("ready", voiced=True, video=True)
    d1 = publish.free_days(1)[0]
    publish.take(d1, busy)
    t.need(d1 not in publish.free_days(5), "занятый день снова предложен")
    got = check(busy, "уже стоит")
    t.need(got and got[0] == d1, "ролик со своим днём: предложен другой день")
    try:
        publish.schedule_text()
    except Exception:
        t.bad("/расписание: " + exc_line())
    t.note("HTML без ошибок, дата публикации впереди (и когда старый день прошёл)")


# ================= 10. ключи не утекают =================
FAKE_SECRETS = {
    "GITHUB_TOKEN": "ghp_TESTfakeTOKENforAUTOTESTS0123456789abcd",
    "ANTHROPIC_API_KEY": "sk-ant-api03-TESTfakeKEYforAUTOTESTS-0123456789abcdef",
    "GEMINI_API_KEY": "AIzaSyTEST-fake-gemini-key-012345678901",
    "YOUTUBE_API_KEY": "AIzaSyTEST-fake-youtube-key-01234567890",
    "SMTP_PASSWORD": "Pa55-w0rd-very-secret",
    "MY_SERVICE_TOKEN": "tok_abcdefghijklmnopqrstuv",
}


def t10_secrets(t, E):
    import requests
    C, logbuf, net, svc, M = E.C, E.logbuf, E.net, E.svc, E.M
    os.environ.update(FAKE_SECRETS)
    tok = C.TELEGRAM_BOT_TOKEN
    real_tok = "8123456789:AAHfakeTokenForAutotests_abcdefghijk12"
    secrets = list(FAKE_SECRETS.values()) + [tok, real_tok, real_tok.replace(":", "%3A"), "s3cr3t-pass",
                                             "eyJhbGciOiJIUzI1NiJ9.e30.abc", "MIIEvQIBADANBgkqhkiG9w0"]
    samples = [
        f"HTTPSConnectionPool(host='api.telegram.org'): Max retries exceeded with url: /file/bot{real_tok}/x.jpg",
        f"GET https://api.telegram.org/bot{real_tok.replace(':', '%3A')}/getFile",
        f"x-api-key: {FAKE_SECRETS['ANTHROPIC_API_KEY']}",
        f"https://www.googleapis.com/youtube/v3/search?q=snow&key={FAKE_SECRETS['YOUTUBE_API_KEY']}",
        "https://user:s3cr3t-pass@github.com/biggalymzhan-netizen/gylym-alemi-factory.git",
        "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.e30.abc",
        '{"private_key": "-----BEGIN PRIVATE KEY-----\\nMIIEvQIBADANBgkqhkiG9w0\\n-----END PRIVATE KEY-----\\n"}',
        f"remote: {FAKE_SECRETS['GITHUB_TOKEN']} smtp={FAKE_SECRETS['SMTP_PASSWORD']} svc={FAKE_SECRETS['MY_SERVICE_TOKEN']}",
        f"Claude 401: invalid x-api-key {FAKE_SECRETS['ANTHROPIC_API_KEY']}; gemini {FAKE_SECRETS['GEMINI_API_KEY']}",
        f"токен бота {tok}",
    ]
    for s in samples:
        m = logbuf.mask(s)
        leak = [x for x in secrets if x in m]
        t.need(not leak, f"mask пропустил ключ: «{m[:90]}»")
    try:
        from bot import guard
        m = guard._mask(samples[0])
        t.need(real_tok not in m, "guard._mask пропустил токен")
    except Exception:
        t.bad("guard._mask: " + exc_line())
    env = E.selfupdate._probe_env(E.C.DATA)
    leak = [k for k, v in env.items() if v in FAKE_SECRETS.values()]
    t.need(not leak, f"в окружении проверки остались ключи: {leak}")
    # сквозь бота: ошибка с адресом и токеном → в чат, журнал и /лог без ключей
    k = len(net.tg)
    err = f"HTTPSConnectionPool(host='api.telegram.org', port=443): Max retries exceeded with url: /file/bot{tok}/photos/f.jpg"

    def boom():
        raise requests.ConnectionError(err + f" key={FAKE_SECRETS['GEMINI_API_KEY']}")

    async def go():
        await M.run(boom)
        await E.settle(30)
    asyncio.run(go())
    net.raise_on["t10"] = err
    svc.on_media("photo", "t10", ".jpg", 1000)
    svc.media_q.join()
    net.reject["sendPhoto"] = f"Bad Request: wrong file, token {tok}"
    E.M.ui.photo(os.path.join(fake.MEDIA, "photo.jpg"), f"подпись {FAKE_SECRETS['GITHUB_TOKEN']}")
    net.reject.clear()
    E.M.ui.send(f"/лог: {FAKE_SECRETS['SMTP_PASSWORD']}")
    out = net.sent(k)
    texts = [json.dumps(x["body"], ensure_ascii=False) for x in out]
    t.need(any("⚠️ Ошибка" in x for x in texts), "ошибка задачи не дошла до чата")
    t.need(any("Кадр не сохранился" in x for x in texts), "ошибка медиатеки не дошла до чата")
    t.need(any("не принял" in x for x in texts), "отказ Telegram не дошёл до чата")
    for x in texts:
        leak = [s for s in secrets if s in x]
        t.need(not leak, f"ключ ушёл в чат: «{x[:120]}»")
    for name in ("bot.log", "errors.jsonl"):
        p = os.path.join(logbuf.logs_dir(), name)
        if t.need(os.path.exists(p), f"нет журнала {name}"):
            body = open(p, encoding="utf-8").read()
            leak = [s for s in secrets if s in body]
            t.need(not leak, f"ключ в журнале {name}")
    t.note(f"{len(samples)} видов ключей, чат, bot.log, errors.jsonl")


# ================= 11. запись по одному ролику =================
async def t11_one_by_one(t, E):
    """29.11: два одобренных ролика, первый озвучен — бот сразу стал просить фразы второго; посреди записи
    пришло видео первого с замечаниями, Гала стала править первый, и запись второго оборвалась.
    Теперь: фразы ОДНОГО ролика → сборка → видео и проверка → правки → «🎙 Следующий ролик»."""
    import bot.service as S
    M, svc, db, net = E.M, E.svc, E.db, E.net
    E.drain_renders()
    db.kv_set("session", None)
    db.kv_set("rec_last", None)
    for p in db.list_stage("approved", "voiced", "rendering"):          # ролики прошлых тестов не мешают
        db.update(p["id"], stage="cancelled")
    net.add_file("voice1", os.path.join(fake.MEDIA, "voice.oga"))
    a, b, c = E.mk("approved", topic="Первый"), E.mk("approved", topic="Второй"), E.mk("approved", topic="Третий")
    n = len(db.get(a)["script"]["scenes"])
    takes = itertools.count()

    async def say(label, expect=None):
        return await E.call(t, label, M.on_voice, E.upd("message", E.msg(voice={
            "file_id": "voice1", "file_unique_id": f"t11-{next(takes)}", "duration": 3})), expect)

    async def cmd(text, expect=None, reply=None):
        return await E.call(t, text, M.on_text, E.text(text, reply), expect)

    async def btn(data, expect=None):
        return await E.call(t, f"кнопка {data}", M.on_button, E.button(data), expect)

    def asked(sent, pid):
        return [x["text"] for x in sent if x["text"].startswith(f"🎙 #{pid} «")]

    def buttons(sent):
        return [x2["callback_data"] for x in sent for row in (x["body"].get("reply_markup") or {}).get(
            "inline_keyboard", []) for x2 in row]

    def finals(pid):
        return [it for it in list(svc.renders.queue) if it[0] == pid and it[1] == "final"]

    def build(pid, during=None):
        """Сборка финала как в боте (render → проверка), только завод и взгляд Claude — заглушки."""
        def run(args, cwd=None, env=None, **kw):
            if during:
                during()                                  # что Гала нажала, пока видео собиралось
            shutil.copy(os.path.join(fake.MEDIA, "clip.mp4"), env["VIDEO_OUT"])
            return subprocess.CompletedProcess(args, 0, f"TG_MSG_ID={next(net.ids)}\n", "")
        real_run = S.subprocess.run
        S.subprocess.run, svc._review = run, (lambda *x, **k: copy.deepcopy(fake.ANSWERS["review"]))
        k = len(net.tg)
        try:
            E.drain_renders()
            svc.render(pid, "final")
        except Exception:
            t.bad(f"сборка #{pid}: {exc_line()}")
        finally:
            S.subprocess.run = real_run
            svc.__dict__.pop("_review", None)
        return net.sent(k)

    # 1) /запись — фразы только первого; после его последней фразы второй сам НЕ начинается
    sent = await cmd("/запись", f"🎙 Записываем #{a}")
    t.need(asked(sent, a) and not asked(sent, b), "/запись: просит фразы не того ролика")
    got = []
    for i in range(n):
        got += await say(f"фраза {i + 1} первого", "принята")
    t.need(len(asked(got, a)) == n - 1, f"первый ролик: бот попросил {len(asked(got, a))} фраз из {n - 1}")
    t.need(not asked(got, b) and not asked(got, c), "после последней фразы первого бот сразу начал следующий ролик")
    t.need(any("собираю видео" in x["text"] and "Следующий ролик" in x["text"] for x in got),
           "после последней фразы нет «собираю видео… следующий ролик — после»")
    t.need(db.get(a)["stage"] == "voiced" and db.kv_get("session") is None and len(finals(a)) == 1,
           "первый ролик не ушёл на сборку или запись не остановилась")
    # 2) пока собирается: голос никуда не пишется; /запись и «🎙» второго — сначала доводим первый
    before = db.get(b)["voices"]
    await say("голосовое во время сборки", "собирается видео")
    t.need(db.get(b)["voices"] == before, "голосовое во время сборки записалось во второй ролик")
    sent = await cmd("/запись", "Сначала закончим")
    t.need(not asked(sent, b) and f"a|recforce|{b}" in buttons(sent), "/запись во время сборки: начал второй "
           "или нет кнопки «Всё равно записать»")
    await btn(f"a|rec|{b}", "Сначала закончим")
    # 3) видео первого готово → проверка с «🛠 Исправить», «👌 Оставить» и «🎙 Следующий ролик»
    sent = build(a)
    t.need(db.get(a)["stage"] == "ready", f"после сборки первый на этапе {db.get(a)['stage']}")
    rv = next((x for x in sent if x["text"].startswith("🔍 Контролёр")), None)
    if t.need(rv, "после видео нет проверки контролёра"):
        bs = buttons([rv])
        t.need({f"a|autofix|{a}", f"a|keep|{a}", f"a|recnext|{a}"} <= set(bs),
               f"под проверкой видео не те кнопки: {bs}")
    t.need(not asked(sent, b), "вместе с видео бот начал запись второго")
    # 4) правка первого ответом на видео: голос прежний → пересборка; второй не начинается
    sent = await cmd("облако крупнее", "голос прежний", reply=db.get(a)["video_msg_id"])
    t.need(not asked(sent, b) and db.get(a)["stage"] == "voiced" and not finals(a)
           and any(it[0] == a and it[1] == "preview" for it in list(svc.renders.queue)),
           "правка готового видео: нет быстрого превью (или сразу финал)")
    E.drain_renders()                                             # превью «собралось» — Гала жмёт «🏭 Собрать финал»
    await btn(f"a|final|{a}", "собираю финал")
    t.need(len(finals(a)) == 1, "«🏭 Собрать финал»: финал не поставлен (или дважды)")
    await btn(f"a|recnext|{a}", "Сначала закончим")              # старая кнопка, пока первый пересобирается
    await btn(f"a|rebuild|{a}", "снова на сборке")
    t.need(len(finals(a)) == 1, "«🔁 Собрать ещё раз» поставил вторую сборку того же ролика")
    sent = build(a)
    t.need(f"a|recnext|{a}" in buttons(sent), "после пересборки нет «🎙 Следующий ролик»")
    # 5) «👌 Оставить» → «🎙 Следующий ролик» → второй ролик
    sent = await btn(f"a|keep|{a}", "оставляю как есть")
    t.need(f"a|recnext|{a}" in buttons(sent), "«👌 Оставить» не предложил следующий ролик")
    await btn(f"a|rec|{a}", "уже озвучен")                       # старая «🎙 Записать сейчас» под первым
    sent = await btn(f"a|recnext|{a}", f"🎙 Записываем #{b}")
    t.need(asked(sent, b) and "фраза 1/" in asked(sent, b)[-1], "«🎙 Следующий ролик»: нет первой фразы второго")
    # 6) пауза посреди второго → /запись продолжает его же, а не третий
    await say("фраза 1 второго", "принята")
    await say("фраза 2 второго", "принята")
    await cmd("/стоп", "⏸")
    sent = await cmd("/запись", f"#{b}")
    t.need(asked(sent, b) and "фраза 3/" in asked(sent, b)[-1] and not asked(sent, c),
           "после паузы /запись не продолжил второй ролик с фразы 3")
    got = []
    for i in range(2, n):
        got += await say(f"фраза {i + 1} второго", "принята")
    t.need(db.get(b)["stage"] == "voiced" and not asked(got, c), "второй не ушёл на сборку или начался третий")
    t.need(any("ждут записи: 1" in x["text"] for x in got), "не сказано, сколько роликов ждут записи")
    # 7) «🔁 Перезаписать» во время сборки: устаревшее видео не становится готовым, новое — одна сборка
    sent = build(b, during=lambda: svc.redo(b, 0))
    texts = [x["text"] for x in sent]
    t.need(any("старым дублем" in x for x in texts), "«🔁» во время сборки: нет предупреждения про старый дубль")
    t.need(db.get(b)["stage"] == "approved" and not any(x.startswith("🔍 Контролёр") for x in texts),
           f"устаревшее видео стало готовым ({db.get(b)['stage']}) или его проверял контролёр")
    t.need(asked(sent, b) and "фраза 1/" in asked(sent, b)[-1], "после «🔁» бот не попросил фразу 1 заново")
    await say("фраза 1 второго заново", "собираю видео")
    t.need(db.get(b)["stage"] == "voiced" and len(finals(b)) == 1, "после перезаписи: не одна сборка второго")
    svc._queue_final(b)
    t.need(len(finals(b)) == 1, "тот же финал встал в очередь дважды")
    # 8) сборка упала с исключением → ролик не «на сборке» навсегда: «🔁 Собрать ещё раз»
    E.drain_renders()
    db.update(b, stage="rendering")
    k_tg, k_log = len(net.tg), len(E.catch.records)

    def boom(pid, kind="final", auto_round=0):
        if pid == -1:
            raise SystemExit                              # выход из фонового цикла после проверки
        raise RuntimeError("тестовый сбой сборки")
    svc.render = boom
    try:
        th = threading.Thread(target=svc._render_worker, daemon=True)
        th.start()
        svc.renders.put((b, "final"))
        svc.renders.put((-1, "final"))
        th.join(10)
    finally:
        svc.__dict__.pop("render", None)
    E.catch.records[k_log:] = []                            # log.error о сбое — ожидаемый
    fail = next((x for x in net.sent(k_tg) if "сборка упала" in x["text"]), None)
    t.need(fail and f"a|rebuild|{b}" in buttons([fail]) and db.get(b)["stage"] == "voiced",
           "упавшая сборка: ролик остался «на сборке» без кнопки «🔁 Собрать ещё раз»")
    # 9) перезапуск бота (обновление): прежняя запись сама не продолжается — /запись покажет, что дальше
    db.kv_set("session", {"queue": [c], "pid": c, "idx": 0})
    real_start = threading.Thread.start
    threading.Thread.start = lambda self_: None               # новый сервис — без своих потоков
    try:
        S.Service(svc.ui)
    except Exception:
        t.bad("перезапуск сервиса: " + exc_line())
    finally:
        threading.Thread.start = real_start
    t.need(db.kv_get("session") is None, "после перезапуска бота осталась прежняя запись")
    await say("голосовое после перезапуска", "не жду озвучку")
    # конец: третий ролик ждёт записи; всё прибрано
    E.drain_renders()
    db.kv_set("session", None)
    t.need(db.get(c)["stage"] == "approved" and not db.get(c)["voices"], "третий ролик тронут раньше времени")
    t.note(f"2 ролика по {n} фраз: сборка, проверка, правка, «👌», «🎙 Следующий», пауза, «🔁» во время сборки, сбой")


# ================= 19. правки без потерь и быстрый круг (аудит 08, архив 1) =================
def t19_audit_fixes(t, E):
    """Аудит 08: правка готового видео — превью с голосом, финал кнопкой; правки, пришедшие во время правки, не
    теряются; устаревшее превью не проверяется и не шлётся; правка сценами не теряет кадр/переход; дубль — на сервере."""
    import bot.service as S
    svc, db, net, A = E.svc, E.db, E.net, E.agent
    E.drain_renders()
    s0 = fake.ANSWERS["script"]
    # а) дубль скачивается при приёме в data/voices, точная длина; завод берёт файл с сервера
    net.add_file("voice-t19", os.path.join(fake.MEDIA, "voice.oga"))
    lvl, secs = svc._take("voice-t19")
    path = S.voice_file("voice-t19")
    t.need(os.path.exists(path) and secs and secs > 0, f"дубль не сохранён на сервере или нет длины ({secs})")
    pid = E.mk("ready", voiced=True, video=True)
    voices = db.get(pid)["voices"]
    voices[0] = {"file_id": "voice-t19", "duration": 3, "secs": secs}
    db.update(pid, voices=voices)
    job = svc._job(db.get(pid), preview=True)
    t.need(job["scenes"][0].get("audio_path") == path and not job["scenes"][0].get("audio_file_id"),
           "превью: голос не с сервера")
    t.need(job["scenes"][1].get("audio_file_id"), "превью: дубль без файла на сервере не взят из Telegram")
    # б) две правки, пришедшие во время первой, — одной правкой следом; ничего не теряется
    pid = E.mk("approved")
    calls, real = [], A.revise
    k = len(net.tg)

    def slow(messages, request, script=None, remarks=()):
        calls.append(request)
        if len(calls) == 1:                         # пока Claude думает над первой — Гала шлёт ещё две
            svc.revise(pid, "второе: облако левее", "preview")
            svc.revise(pid, "третье: солнце ярче", "preview")
        s = copy.deepcopy(script)
        s["scenes"][0].setdefault("params", {})["emotion"] = f"v{len(calls)}"
        return s, list(messages)
    A.revise = slow
    try:
        svc.revise(pid, "первое: Зерек крупнее", "preview")
    finally:
        A.revise = real
    t.need(len(calls) == 2 and "облако левее" in calls[1] and "солнце ярче" in calls[1],
           f"замечания во время правки: {len(calls)} вызовов, второй — «{calls[1][-120:] if len(calls) > 1 else ''}»")
    t.need(any("выполню сразу после" in x for x in net.texts(k)), "автору не сказали, что замечание принято в очередь")
    t.need(db.get(pid)["script"]["scenes"][0]["params"].get("emotion") == "v2" and not svc._revising,
           "после второй правки сценарий не тот или ролик «завис» в правке")
    t.need(len([it for it in E.drain_renders() if it[0] == pid and it[1] == "preview"]) == 1,
           "после двух правок подряд — не одно превью")
    # в) превью собралось до правки — не проверяется и не шлётся, ставится заново
    pid = E.mk("approved")
    made = svc.build_print(db.get(pid))
    s = copy.deepcopy(db.get(pid)["script"])
    s["scenes"][1].setdefault("params", {})["emotion"] = "sad"
    db.update(pid, script=s)                          # правка пришла, пока превью собиралось
    k, reviewed = len(net.tg), []
    real_review = svc._review
    svc._review = lambda *a, **kw: reviewed.append(1)
    try:
        svc.after_preview(pid, os.path.join(fake.MEDIA, "clip.mp4"), "", [], 0, made=made)
    finally:
        svc._review = real_review
    sent = net.sent(k)
    t.need(not reviewed and not any(x.get("m") == "sendVideo" for x in sent),
           "устаревшее превью проверялось или ушло автору")
    t.need((pid, "preview", 0) in E.drain_renders(), "устаревшее превью: новое не поставлено")
    # г) автопилот не правит по замечаниям к старой версии
    t.need(svc._silent_fix(pid, "Исправь", made=made) is None, "автопилот правил ролик, который уже изменился")
    # д) правка сценами: не присланные кадр, переход и params остаются; «none» убирает кадр; restructure → полный
    sc0 = dict(copy.deepcopy(s0["scenes"][0]), media={"id": "12", "move": "zoom-in"}, transition="fade")
    base = dict(copy.deepcopy(s0), scenes=[sc0] + copy.deepcopy(s0["scenes"][1:]))
    keep_params = json.dumps(sc0["params"], ensure_ascii=False) if isinstance(sc0["params"], dict) else sc0["params"]
    net.queue[:] = [fake.answer({"changed": [{"n": 1, "template": sc0["template"], "voice": sc0["voice"],
                                             "params": keep_params}],
                                 "missing": [], "look_request": "", "stock": [], "note": "т", "restructure": False})]
    new = A._patch(base, "подпись крупнее")
    t.need(new["scenes"][0].get("media", {}).get("id") in ("12", 12) and new["scenes"][0].get("transition") == "fade",
           f"правка сценами потеряла кадр или переход: {new['scenes'][0].get('media')}, {new['scenes'][0].get('transition')}")
    net.queue[:] = [fake.answer({"changed": [{"n": 1, "template": sc0["template"], "voice": sc0["voice"],
                                             "params": keep_params, "media": {"id": "none"}}],
                                 "missing": [], "look_request": "", "stock": [], "note": "т", "restructure": False})]
    t.need("media" not in A._patch(base, "убери фото")["scenes"][0], "«media: none» не убрал кадр")
    net.queue[:] = [fake.answer({"changed": [], "missing": [], "look_request": "", "stock": [], "note": "т",
                                 "restructure": True})]
    try:
        A._patch(base, "добавь сцену про дождь")
        t.bad("restructure не привёл к полному сценарию")
    except A.NeedFull:
        pass
    # е) правка ТЕКСТА — сценами: нетронутые фразы и их голос остаются
    pid = E.mk("approved", voiced=True)
    before = db.get(pid)["voices"]
    sc1 = copy.deepcopy(s0["scenes"][1])
    sc1["voice"] += " Өте қызық!"
    if isinstance(sc1.get("params"), dict):
        sc1["params"] = json.dumps(sc1["params"], ensure_ascii=False)
    net.queue[:] = [fake.answer({"changed": [dict(sc1, n=2)], "missing": [], "look_request": "", "stock": [],
                                 "note": "т", "restructure": False})]
    n0 = len(net.claude)
    svc.revise(pid, "во второй фразе добавь восклицание")
    p = db.get(pid)
    body = net.claude[n0] if len(net.claude) > n0 else {}
    t.need("Верни ТОЛЬКО изменённые сцены" in json.dumps(body, ensure_ascii=False), "правка текста не сценами")
    t.need(p["voices"][1] is None and p["voices"][0] == before[0] and p["voices"][2:] == before[2:],
           "правка текста: голос нетронутых фраз потерян")
    E.drain_renders()
    # ж) «Другой вариант» — полный сценарий, не патч
    pid = E.mk("review")
    n0 = len(net.claude)
    svc.revise(pid, "Напиши совсем другой вариант на ту же тему: другой крючок и объяснения.")
    body = net.claude[n0] if len(net.claude) > n0 else {}
    t.need(body and "Верни ТОЛЬКО изменённые сцены" not in json.dumps(body, ensure_ascii=False),
           "«Другой вариант» пошёл патчем")
    # з) учёт: длительность запроса к Claude пишется, /расходы показывает
    rows = db.usage_since(0)
    t.need(any(r.get("secs") is not None for r in rows), "в учёте нет длительности запросов")
    k = len(net.tg)
    svc.costs("7")
    t.need(any("в среднем ждали" in x for x in net.texts(k)), "/расходы не показывает время ответа")
    pids = [r["pid"] for r in rows if r.get("pid")]
    if pids:
        k = len(net.tg)
        svc.costs(f"#{pids[-1]}")
        txt = "\n".join(net.texts(k))
        t.need(f"💰 #{pids[-1]}" in txt and "На что" in txt, f"/расходы #N: {txt[:200]}")
    k = len(net.tg)
    svc.costs("#99999")
    t.need(any("не записано" in x for x in net.texts(k)), "/расходы #N для ролика без расходов")
    # и) перезапуск: финал, ждущий кнопку, сам не собирается
    pid = E.mk("voiced", voiced=True)
    db.kv_set(f"hold_{pid}", True)
    E.drain_renders()
    svc._resume_finals()
    t.need((pid, "final") not in E.drain_renders(), "после перезапуска финал «ждущего кнопку» собирается сам")
    db.update(pid, stage="cancelled")
    E.drain_renders()
    t.note("дубль на сервере, превью с голосом, 3 замечания → 2 правки, устаревшее превью, кадр/переход в патче, "
           "текст сценами, «Другой вариант» целиком, время Claude, перезапуск")


# ================= 20. автопилот по делу, проверка своим потоком, границы сцен (аудит 08, архив 2) =================
def t20_autopilot(t, E):
    import bot.service as S
    svc, db, net, R = E.svc, E.db, E.net, E.review
    E.drain_renders()
    # а) границы сцен: настоящие из timing.json важнее оценки
    job = {"scenes": [{"dur": 3}, {"dur": 3}, {"dur": 3}], "_starts": [0, 4.2, 8.9]}
    t.need(R.scene_starts(job) == [0, 4.2, 8.9] and R.scene_at(R.scene_starts(job), 8.5) == 2,
           "контролёр не берёт настоящие границы сцен")
    t.need(R.scene_starts({"scenes": [{"dur": 3}, {"dur": 3}]}) == [0, 3.35], "без timing.json — прежняя оценка")
    # б) короткая статика — мелочь; важное без правки — не для автопилота
    t.need(R.short_still("картинка почти не двигается 3–8 с (5 с)") and
           not R.short_still("картинка почти не двигается 3–10 с (7 с)"), "порог статики не 6 с")
    t.need(not R.fixable({"issues": [{"scene": 2, "level": "важно", "problem": "нужен новый рисунок", "fix": ""}]})
           and R.fixable({"issues": [{"scene": 2, "level": "важно", "problem": "картинка почти не двигается 0–9 с (9 с)",
                                     "fix": ""}]}), "fixable: не то условие")

    def preview_once(pid, rnd, res, made=None):
        """after_preview с заданным разбором контролёра; → (правил ли автопилот, ушло ли превью автору)."""
        fixed, real_r, real_f = [], svc._review, svc._silent_fix
        svc._review = lambda *a, **k: copy.deepcopy(res)
        svc._silent_fix = lambda p, req, made=None: fixed.append(req) or True
        k = len(net.tg)
        try:
            svc.after_preview(pid, os.path.join(fake.MEDIA, "clip.mp4"), "", [], rnd, made=made)
        finally:
            svc._review, svc._silent_fix = real_r, real_f
        return bool(fixed), any(x.get("m") == "sendVideo" for x in net.sent(k))

    bad = {"verdict": "fix", "summary": "", "issues": [{"scene": 2, "level": "важно", "problem": "мелко",
                                                         "fix": "сцена 2: крупнее"}]}
    db.kv_set("autopilot", 2)
    pid = E.mk("approved")
    t.need(preview_once(pid, 0, bad) == (True, False), "автопилот не взялся за важное с правкой")
    t.need(preview_once(pid, 1, bad) == (False, True), "второй круг по тем же сценам — автопилот крутится впустую")
    E.drain_renders()
    # в) после правки автора — не больше 1 круга
    pid = E.mk("approved")
    svc._user_edit.add(pid)
    t.need(preview_once(pid, 0, bad)[0], "после правки автора автопилот не сделал 1 круг")
    other = copy.deepcopy(bad)
    other["issues"][0]["scene"] = 3
    t.need(preview_once(pid, 1, other) == (False, True) and pid not in svc._user_edit,
           "после правки автора автопилот сделал больше 1 круга")
    E.drain_renders()
    # г) проверка превью — своим потоком: сборка не ждёт Claude, превью доходит до автора
    pid = E.mk("approved")
    real_run, real_review, real_w = S.subprocess.run, svc._review, svc._rworker
    seen = []

    def run(args, cwd=None, env=None, **kw):
        shutil.copy(os.path.join(fake.MEDIA, "clip.mp4"), env["VIDEO_OUT"])
        return subprocess.CompletedProcess(args, 0, "", "")
    S.subprocess.run = run
    svc._review = lambda *a, **k: seen.append(threading.current_thread().name) or {"verdict": "ok", "summary": "",
                                                                                    "issues": []}
    th = threading.Thread(target=svc._review_worker, daemon=True, name="review-test")
    th.start()
    svc._rworker = th
    k = len(net.tg)
    try:
        svc.render(pid, "preview")
        t.need(svc.busy_text() in ("контролёр проверяет превью", ""), f"busy: {svc.busy_text()}")
        svc.reviews.join()
    finally:
        S.subprocess.run, svc._review = real_run, real_review
        svc._rworker = real_w
    t.need(seen == ["review-test"], f"контролёр шёл не своим потоком: {seen}")
    t.need(any(x.get("m") == "sendVideo" for x in net.sent(k)), "превью после проверки своим потоком не пришло")
    t.need(not os.path.exists(os.path.join(E.C.DATA, "build", f"{pid}-preview")), "папка сборки не убрана")
    # д) превью 15 кадров/с, финал 30
    from factory import render as FR
    t.need(FR.FRAME_RATE.get("draft") == 15 and FR.FRAME_RATE.get("final", 30) == 30, "кадры/с превью не 15")
    # е) /кэш: выключен по умолчанию, включается командой, попадает в задание завода
    db.kv_set("scene_cache", None)
    pid = E.mk("approved")
    t.need(not svc._job(db.get(pid), preview=True).get("scene_cache"), "кэш сцен включён по умолчанию")
    k = len(net.tg)
    svc.scene_cache("вкл")
    j = svc._job(db.get(pid))
    t.need(j.get("scene_cache") and j.get("cache_dir") == svc.SCENE_CACHE and any("ВКЛЮЧЁН" in x for x in net.texts(k)),
           "/кэш вкл не сработал")
    svc.scene_cache("выкл")
    svc.scene_cache("очистить")
    t.need(not db.kv_get("scene_cache"), "/кэш выкл не сработал")
    E.drain_renders()
    t.note("границы сцен из timing.json, статика < 6 с — мелочь, автопилот не крутит те же сцены, "
           "после правки — 1 круг, контролёр своим потоком, превью 15 к/с, /кэш")


# ================= 22. постоянная концовка =================
def t22_outro(t, E):
    """Концовка записывается один раз (/концовка #N или «📌» под последней фразой) и подставляется во все ролики."""
    svc, db, net, A = E.svc, E.db, E.net, E.agent
    E.drain_renders()
    db.kv_set("outro", None)
    src = E.mk("ready", voiced=True, video=True)
    wait_review = E.mk("review")
    s = copy.deepcopy(db.get(wait_review)["script"])
    s["scenes"][-1]["voice"] = "Жазылып қой, келесі сұрақта кездесеміз!"      # сценарист написал иначе
    db.update(wait_review, script=s)
    k = len(net.tg)
    svc.outro(f"#{src}")
    o = db.kv_get("outro") or {}
    take = db.get(src)["voices"][-1]
    t.need(o.get("text") == db.get(src)["script"]["scenes"][-1]["voice"] and o.get("file_id") == take["file_id"],
           f"/концовка #N не сохранила фразу и голос: {o}")
    t.need(any("Постоянная концовка" in x for x in net.texts(k)), "/концовка #N: нет ответа")
    t.need(db.get(wait_review)["script"]["scenes"][-1]["voice"] == o["text"],
           "сценарий, ждущий одобрения, не получил постоянную концовку")
    t.need("ПОСТОЯННАЯ КОНЦОВКА" in A.system() and o["text"] in A.system(), "сценарист не знает о концовке")
    # новый сценарий — текст концовки подставляется, после одобрения голос уже есть
    sc2 = copy.deepcopy(fake.ANSWERS["script"])
    sc2["scenes"][-1]["voice"] = "Сау бол!"
    svc._fix_outro(sc2)
    t.need(sc2["scenes"][-1]["voice"] == o["text"], "новый сценарий: концовка не подставлена")
    svc.approve(wait_review)
    p = db.get(wait_review)
    t.need(p["voices"] and p["voices"][-1] and p["voices"][-1]["file_id"] == o["file_id"],
           "после одобрения голос концовки не подставлен")
    t.need(svc._missing(p) == 0, "запись не начинается с первой фразы")
    # после записи всех фраз, кроме концовки, ролик сразу озвучен
    voices = list(p["voices"])
    for i in range(len(voices) - 1):
        voices[i] = {"file_id": f"v22-{i}", "duration": 3}
    db.update(wait_review, voices=voices)
    t.need(svc._missing(db.get(wait_review)) is None, "концовка всё ещё ждёт записи")
    # кнопка «📌» под последней фразой, если она отличается от сохранённой
    other = E.mk("approved", part=True)
    s3 = copy.deepcopy(db.get(other)["script"])
    s3["scenes"][-1]["voice"] = "Жаңа концовка!"
    n = len(s3["scenes"])
    db.update(other, script=s3, voices=[{"file_id": f"o-{i}", "duration": 3} for i in range(n - 1)] + [None])
    db.kv_set("session", {"queue": [other], "pid": other, "idx": n - 1})
    k = len(net.tg)
    svc.on_voice("voice-new-outro", 3)
    sent = net.sent(k)
    t.need(any("a|outro|" in json.dumps(x, ensure_ascii=False) for x in sent), "нет кнопки «📌 Это постоянная концовка»")
    svc.set_outro(other)
    t.need((db.kv_get("outro") or {}).get("text") == "Жаңа концовка!", "«📌» не сменила концовку")
    svc.outro("выкл")
    t.need(not db.kv_get("outro") and "ПОСТОЯННАЯ" not in A.system(), "/концовка выкл не сработала")
    E.drain_renders()
    for x in (src, wait_review, other):
        db.update(x, stage="cancelled")
    t.note("/концовка #N, сценарии с концовкой, голос после одобрения, «📌», выкл")
