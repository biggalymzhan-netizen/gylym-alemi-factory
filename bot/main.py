"""Telegram-бот «Ғылым әлемі» на сервере.  Запуск:  python -m bot.guard  (сторож, он запускает этот файл)
или по-старому  python -m bot.main."""
import os
import sys

if __name__ == "__main__" and not os.environ.get("GYLYM_GUARDED"):
    try:                       # служба ещё запускает bot.main напрямую — учёт запусков и автооткат делаем здесь
        from bot import guard as _guard
        _guard.boot()
    except Exception as _e:
        print("guard:", _e, file=sys.stderr)

import asyncio
import datetime
import json
import logging
import re
import threading
import zoneinfo

import requests
from telegram import Update
from telegram.ext import Application, CallbackQueryHandler, ContextTypes, MessageHandler, filters

from . import config as C, db, guard, logbuf, media, publish, selfupdate, sheets
from .service import Service

logbuf.setup()             # журнал: экран + data/logs (для /лог), ключи везде скрыты
log = logging.getLogger("bot")

HELP = """🐆 Ғылым әлемі — команды

Ролики:
/бағдарлама — 📚 темы по школьной программе: класс → раздел → урок → 3 вопроса из жизни → сценарий
  (/бағдарлама 19 — сразу урок 19; свой вопрос — ответь на сообщение с вопросами)
/shorts Тема — один сценарий по теме
/сборник — 📼 длинное видео 16:9 по уроку из его готовых Shorts (+ вступление, связки, итог, викторина)
/пакет 7 — сценарии пачкой из идей трекера
/запись — записать голос: по одному ролику (фразы → видео → правки → «🎙 Следующий ролик»)
/стоп — пауза записи
/очередь — что в работе и готовые заготовки

Идеи:
/план 30 — контент-план по школьной программе
/список — идеи в очереди
Просто текст — добавлю тему в трекер: спрос и идея визуала по похожим роликам (YouTube, без мусора)
«✨ Өз тақырыбым» (под /start) — своя тема не из учебника: ответом на сообщение — сразу сценарий

Правка сценария — ответь (reply) на сообщение со сценарием.
👀 Превью — посмотреть анимацию без голоса (кнопка под сценарием).
Правка анимации — ответь текстом на превью или на готовое видео, своими словами:
«капли сделай крошечными внутри облака и наведи лупу», «на слове мұз вода пусть превратится в лёд»,
«покажи часы», «стрелку от облака к земле», «пусть Зерек удивится». Завод умеет почти всё:
1280 значков, любые места и размеры, появление на нужном слове, движение, превращения, лупа, лучи, стрелки.

Реальные кадры и музыка:
пришли боту фото или видео (можно с подписью) — Claude опишет и положит в медиатеку; фото лучше файлом
не так понял кадр — ответь на сообщение о нём (или на само видео), что на кадре
/кадры — медиатека (/кадры 12 — подробно, /кадры 12 метель на трассе — подпись, /кадры удалить 12, /кадры описать 12)
«📷 Кадры» под сценарием — ответь фото/видео на сообщение нужной сцены
«🎬 Ролик из этих кадров» — Зерек сам придумает вопрос по присланным кадрам
/музыка — музыка роликов (своя канала или пришли аудиофайл); /памятка — как снимать
Кадры из фотобанков — бот ищет сам, когда сценаристу нужен реальный предмет (репей, вулкан…); под сценарием —
«🖼 кадры из фотобанков». Не тот — ответь на превью «сцена 2 — другой кадр» / «без фото».
/автокадры — вкл/выкл; /ключ — фотобанки (/ключ pixabay <ключ> — бесплатный ключ Pixabay, сообщение удалю)

Публикация (18:00 по Астане, по ролику в день):
«📤 Публикация» под готовым видео — название, описание, дата; ставишь в приложении YouTube
/расписание — план; /расписание с 10.12 — начинать с даты; /расписание все — пакеты для всех готовых
/ютуб — как подать заявку на автопубликацию

Контроль и вид:
после каждого превью и видео приходит проверка («🔍 Контролёр») — кнопка «🛠 Исправить по замечаниям»
/модель — кто пишет сценарии: sonnet (по умолчанию), opus или fable (умнее и дороже)
/расходы — сколько ушло на Claude: сегодня, неделя, месяц, на что и на ролик (/расходы 7 — за неделю, /расходы #12 — один ролик)
/автопилот 2 — контролёр и агент сами исправляют важное до 2 кругов, превью приходит уже исправленным (0 — выкл)
/вид — общий вид всех роликов (субтитры, Зерек, фон, скорость…); изменить — ответь на сообщение своими словами
/правило <текст> — требование ко всем роликам (сценарист и контролёр учитывают всегда); /правила — список
/контроль — вкл/выкл проверку глазами Claude (технические проверки всегда)
/кэш вкл — пересобирать только изменённые сцены (быстрее); /кэш выкл, /кэш очистить
/концовка — постоянная последняя фраза: записать один раз (/концовка #20 — взять из ролика), /концовка выкл
/дорисовать — чего не хватило заводу (пришли этот список Claude в чат — доделает пачкой)
/копия — прислать резервную копию базы
/лог — последние ошибки и предупреждения (/лог сборка — журнал сборки видео, /лог файл — весь журнал,
/лог тест — отчёт автотестов)

Обновление бота (можно с телефона):
перешли боту архив обновления (.zip) от Claude → проверка и автотесты на копии (2–4 минуты) → «✅ Применить»
/тест — автотесты текущей версии на копии (сценарист, правки, все кнопки, мини-сборка…), бот работает дальше
/версия — что сейчас стоит
/откат — вернуть одну из прежних версий (список кнопками)
/обновить — забрать свежий код с GitHub"""


def _markup(buttons):
    return {"inline_keyboard": [[{"text": t, "callback_data": d} for t, d in row] for row in buttons]}


class TelegramUI:
    """Синхронная отправка (вызывается из рабочих потоков). Всё, что уходит в чат, — без ключей.
    Если Telegram что-то не принял — об этом короткое сообщение (раньше было видно только в журнале сервера)."""
    api = property(lambda self: f"https://api.telegram.org/bot{C.TELEGRAM_BOT_TOKEN}")

    def _rejected(self, what, r, text=""):
        desc = (r or {}).get("description") or "без объяснения"
        log.warning("Telegram не принял %s: %s | %s", what, desc, (text or "")[:120])
        note = f"⚠️ Telegram не принял {what}: {desc}" + (f"\nНачало: «{text[:150]}»" if text else "") + \
            "\nПодробно: /лог"
        try:
            requests.post(f"{self.api}/sendMessage", json={"chat_id": C.TELEGRAM_CHAT_ID,
                                                           "text": logbuf.mask(note)[:4000]}, timeout=30)
        except Exception:
            pass

    def _post(self, method, what, text="", timeout=60, **kw):
        try:
            r = requests.post(f"{self.api}/{method}", timeout=timeout, **kw).json()
        except Exception as e:
            log.warning("%s: %s", what, e)            # сети нет — в чат уже не написать, остаётся /лог
            return None
        if not r.get("ok"):
            self._rejected(what, r, text)
            return None
        return r.get("result")

    def photo(self, path, caption=""):
        caption = logbuf.mask(caption)[:1000]
        try:
            with open(path, "rb") as f:
                return self._post("sendPhoto", "фото", caption, data={"chat_id": C.TELEGRAM_CHAT_ID, "caption": caption},
                                  files={"photo": f})
        except OSError as e:
            log.warning("photo: %s", e)

    def audio(self, path, caption="", buttons=None):
        caption = logbuf.mask(caption)[:1000]
        data = {"chat_id": C.TELEGRAM_CHAT_ID, "caption": caption}
        if buttons:
            data["reply_markup"] = json.dumps(_markup(buttons))
        try:
            with open(path, "rb") as f:
                return self._post("sendAudio", "аудио", caption, timeout=120, data=data,
                                  files={"audio": (os.path.basename(path), f)})
        except OSError as e:
            log.warning("audio: %s", e)

    def document(self, path, caption=""):
        caption = logbuf.mask(caption)[:1000]
        try:
            with open(path, "rb") as f:
                return self._post("sendDocument", "файл", caption, timeout=120,
                                  data={"chat_id": C.TELEGRAM_CHAT_ID, "caption": caption},
                                  files={"document": (os.path.basename(path), f)})
        except OSError as e:
            log.warning("document: %s", e)

    def copy(self, message_id):
        """Повторить своё же сообщение (видео) — без повторной загрузки файла."""
        return self._post("copyMessage", "повтор видео", timeout=30,
                          json={"chat_id": C.TELEGRAM_CHAT_ID, "from_chat_id": C.TELEGRAM_CHAT_ID,
                                "message_id": message_id})

    def unbutton(self, message_id):
        """Убрать кнопки у старого сообщения (молча: если сообщение старое или удалено — не страшно)."""
        try:
            requests.post(f"{self.api}/editMessageReplyMarkup", timeout=15,
                          json={"chat_id": C.TELEGRAM_CHAT_ID, "message_id": message_id,
                                "reply_markup": {"inline_keyboard": []}})
        except Exception as e:
            log.warning("unbutton: %s", e)

    def send(self, text, buttons=None, html=False):
        text = logbuf.mask(text)[:4000]
        body = {"chat_id": C.TELEGRAM_CHAT_ID, "text": text}
        if html:
            body["parse_mode"] = "HTML"
        if buttons:
            body["reply_markup"] = _markup(buttons)
        res = self._post("sendMessage", "сообщение", text, timeout=30, json=body)
        return res.get("message_id") if isinstance(res, dict) else None


ui = TelegramUI()
svc = None


def mine(update: Update):
    chat = update.effective_chat
    return chat and str(chat.id) == C.TELEGRAM_CHAT_ID


JOBS = set()      # ссылки на фоновые задачи: без них Python может «потерять» задачу вместе с её ошибкой


async def run(fn, *args):
    """Долгую работу — в отдельный поток, чтобы бот не «замирал». Любая ошибка — в журнал и в чат."""
    async def job():
        try:
            await asyncio.to_thread(fn, *args)
        except BaseException as e:
            log.exception("job %s", getattr(fn, "__name__", fn))
            ui.send(f"⚠️ Ошибка ({getattr(fn, '__name__', '')}): {e}\nПодробно: /лог")
    t = asyncio.create_task(job())
    JOBS.add(t)
    t.add_done_callback(JOBS.discard)


def num_arg(text, default):
    parts = text.split()
    try:
        return max(1, min(int(parts[1]), 30))
    except (IndexError, ValueError):
        return default


async def on_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not mine(update):
        return
    msg = update.message
    text = (msg.text or "").strip()
    cmd = text.split()[0].lower().split("@")[0] if text.startswith("/") else ""

    if cmd in ("/start", "/help", "/помощь"):
        ui.send(HELP, [[("📚 Бағдарлама", "a|cur|"), ("✨ Өз тақырыбым", "a|owntopic|0")]])
    elif cmd in ("/сборник", "/compilation", "/сборка"):
        await run(svc.compilation_menu, text.split(None, 1)[1] if len(text.split()) > 1 else "")
    elif cmd in ("/ключ", "/key", "/keys"):
        arg = text.split(None, 1)[1] if len(text.split()) > 1 else ""
        if len(arg.split()) > 1:               # в сообщении ключ — убираем его из чата
            try:
                await ctx.bot.delete_message(chat_id=msg.chat_id, message_id=msg.message_id)
            except Exception as e:
                log.warning("не удалось удалить сообщение с ключом: %s", e)
        await run(svc.keys, arg)
    elif cmd in ("/автокадры", "/stock"):
        svc.toggle_stock(text.split(None, 1)[1] if len(text.split()) > 1 else "")
    elif cmd in ("/бағдарлама", "/багдарлама", "/программа", "/program", "/урок", "/lesson"):
        await run(svc.program, text.split(None, 1)[1] if len(text.split()) > 1 else "")
    elif cmd in ("/shorts", "/шортс"):
        topic = text.split(maxsplit=1)[1].strip() if len(text.split(maxsplit=1)) > 1 else ""
        if not topic:
            ui.send("Напиши тему: /shorts Почему небо голубое?")
        else:
            await run(svc.new_project, topic)
    elif cmd in ("/пакет", "/batch"):
        await run(svc.batch, num_arg(text, 7))
    elif cmd in ("/план", "/plan"):
        await run(svc.plan, num_arg(text, 30))
    elif cmd in ("/правило", "/rule"):
        parts = text.split(maxsplit=2)
        if len(parts) >= 3 and parts[1].lower() in ("удалить", "delete", "del"):
            try:
                svc.del_rule(int(parts[2]))
            except ValueError:
                ui.send("Пример: /правило удалить 2")
        else:
            svc.add_rule(text.split(maxsplit=1)[1] if len(text.split(maxsplit=1)) > 1 else "")
    elif cmd in ("/правила", "/rules"):
        svc.list_rules()
    elif cmd in ("/вид", "/look"):
        if len(text.split()) > 1 and text.split()[1].lower() in ("сброс", "reset"):
            svc.look_reset()
        elif len(text.split()) > 1:
            await run(svc.look_change, text.split(None, 1)[1])
        else:
            svc.look_show()
    elif cmd in ("/кадры", "/media", "/kadry"):
        await run(svc.media_list, text.split(None, 1)[1] if len(text.split()) > 1 else "")
    elif cmd in ("/музыка", "/music"):
        await run(svc.music_menu, text.split(None, 1)[1] if len(text.split()) > 1 else "")
    elif cmd in ("/расписание", "/schedule"):
        await run(svc.schedule, text.split(None, 1)[1] if len(text.split()) > 1 else "")
    elif cmd in ("/ютуб", "/youtube"):
        ui.send(publish.AUDIT_GUIDE)
    elif cmd in ("/памятка", "/memo"):
        ui.send(publish.SHOOT_MEMO)
    elif cmd in ("/модель", "/model"):
        svc.set_model(text.split(None, 1)[1] if len(text.split()) > 1 else "")
    elif cmd in ("/расходы", "/расход", "/costs", "/cost"):
        await run(svc.costs, text.split(None, 1)[1] if len(text.split()) > 1 else "")
    elif cmd in ("/автопилот", "/autopilot"):
        parts = text.split()
        try:
            n = int(parts[1]) if len(parts) > 1 else (0 if svc.autopilot_rounds() else 2)
        except ValueError:
            n = 2
        svc.set_autopilot(n)
    elif cmd in ("/концовка", "/outro"):
        await run(svc.outro, text.split(None, 1)[1] if len(text.split()) > 1 else "")
    elif cmd in ("/кэш", "/cache"):
        await run(svc.scene_cache, text.split(None, 1)[1] if len(text.split()) > 1 else "")
    elif cmd in ("/контроль", "/review"):
        svc.toggle_review()
    elif cmd in ("/дорисовать", "/missing"):
        svc.missing_list()
    elif cmd in ("/копия", "/backup"):
        await run(svc.backup)
    elif cmd in ("/версия", "/version"):
        ui.send("🔖 Версия: " + selfupdate.version())
    elif cmd in ("/откат", "/rollback"):
        rollback_menu()
    elif cmd in ("/лог", "/log", "/логи", "/logs"):
        arg = text.split(None, 1)[1].strip().lower() if len(text.split()) > 1 else ""
        if arg.startswith(("сборк", "build")):
            m = re.search(r"\d+", arg)
            ui.send(logbuf.build_text(int(m.group()) if m else None))
        elif arg.startswith(("тест", "test")):
            ui.send(logbuf.tests_text())
        elif arg in ("файл", "file", "весь", "всё", "все"):
            await run(send_log_file)
        else:
            ui.send(logbuf.errors_text(int(arg) if arg.isdigit() else 30))
    elif cmd in ("/обновить", "/update"):
        await run(do_pull)
    elif cmd in ("/тест", "/тесты", "/test", "/tests"):
        await run(do_tests)
    elif cmd in ("/запись", "/rec", "/озвучка"):
        await run(lambda: _locked(svc.start_recording))
    elif cmd in ("/стоп", "/stop"):
        svc.stop_recording()
    elif cmd in ("/очередь", "/queue", "/видео", "/video"):
        await run(svc.queue_summary)
    elif cmd in ("/отмена", "/cancel"):
        n = text.split()[1] if len(text.split()) > 1 else ""
        if n.isdigit():
            await run(svc.cancel, int(n))
        else:
            svc.stop_recording()
    elif cmd in ("/список", "/list"):
        await run(lambda: ui.send("💡 Идеи в очереди:\n" + ("\n".join(
            f"• {t}" for _, t, _, _ in sheets.rows_with_status("Идея")) or "пусто — /план")))
    elif cmd in ("/статус", "/status"):
        await run(lambda: ui.send("🔧 В работе:\n" + ("\n".join(
            f"• {t} ({s})" for _, t, s, _ in sheets.rows_with_status("Сценарий", "Озвучка", "Монтаж")) or "ничего")))
    elif cmd:
        ui.send("Не знаю такую команду. /help")
    elif msg.reply_to_message and msg.reply_to_message.message_id == db.kv_get("look_msg_id"):
        await run(svc.look_change, text)
    elif msg.reply_to_message and svc.own_topic_ask(msg.reply_to_message.message_id):
        await run(svc.new_project, text)
    elif msg.reply_to_message and svc.lesson_ask(msg.reply_to_message.message_id):
        await run(svc.program_own, msg.reply_to_message.message_id, text)
    elif msg.reply_to_message and svc.shot_ask(msg.reply_to_message.message_id):
        await run(svc.attach_existing, svc.shot_ask(msg.reply_to_message.message_id), text)
    elif msg.reply_to_message and svc.media_for_msg(msg.reply_to_message.message_id):
        await run(svc.media_note, msg.reply_to_message.message_id, text)
    elif msg.reply_to_message:
        p, kind = db.by_any_msg(msg.reply_to_message.message_id)
        if p:
            await run(svc.revise, p["id"], text, kind)
        else:
            ui.send("Чтобы поправить, ответь на сообщение со сценарием (🎬 #…), на превью или на готовое видео.")
    else:
        await run(svc.add_idea_checked, text)


def _locked(fn, *a):
    with svc.lock:
        return fn(*a)


async def on_voice(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not mine(update):
        return
    v = update.message.voice
    await run(lambda: _locked(svc.on_voice, v.file_id, v.duration or 0))


async def on_audio(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Аудиофайл: во время записи (короткий) — это дубль голоса, иначе — музыка для роликов."""
    if not mine(update):
        return
    a = update.message.audio
    if svc.session() and (a.duration or 0) < 90 and "музык" not in (update.message.caption or "").lower():
        await run(lambda: _locked(svc.on_voice, a.file_id, a.duration or 0))
        return
    name = a.title or os.path.splitext(a.file_name or "")[0] or "music"
    ext = os.path.splitext(a.file_name or "")[1].lower() or ".mp3"
    await run(svc.on_music, a.file_id, name, ext, a.file_size or 0)


def _reply_id(msg):
    return msg.reply_to_message.message_id if msg.reply_to_message else None


async def on_photo(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not mine(update):
        return
    msg = update.message
    ph = msg.photo[-1]                      # самый большой размер
    svc.on_media("photo", ph.file_id, ".jpg", ph.file_size or 0, msg.caption or "", _reply_id(msg), msg.message_id)


async def on_video(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not mine(update):
        return
    msg = update.message
    v = msg.video or msg.video_note
    mime = getattr(v, "mime_type", "") or ""
    ext = ".mov" if "quicktime" in mime else ".webm" if "webm" in mime else ".mp4"
    svc.on_media("video", v.file_id, ext, v.file_size or 0, msg.caption or "", _reply_id(msg), msg.message_id)


# ---------------- ОБНОВЛЕНИЕ ИЗ TELEGRAM ----------------
UPDATE_ZIP = os.path.join(C.DATA, "update.zip")


def busy():
    """Что сейчас нельзя прерывать перезапуском: сборка, сценарий, правка, кадры ('' — можно)."""
    return svc.busy_text()


def _after(b):
    return "после неё" if b == "собирается видео" else "когда закончу"


async def on_document(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not mine(update):
        return
    doc = update.message.document
    name = (doc.file_name or "").lower()
    ext = os.path.splitext(name)[1]
    mime = doc.mime_type or ""
    msg = update.message
    if ext in media.PHOTO_EXT or (mime.startswith("image/") and not name.endswith(".zip")):
        svc.on_media("photo", doc.file_id, ext or ".jpg", doc.file_size or 0, msg.caption or "", _reply_id(msg),
                     msg.message_id)
        return
    if ext in media.VIDEO_EXT or mime.startswith("video/"):
        svc.on_media("video", doc.file_id, ext or ".mp4", doc.file_size or 0, msg.caption or "", _reply_id(msg),
                     msg.message_id)
        return
    if ext in media.AUDIO_EXT or mime.startswith("audio/"):
        await run(svc.on_music, doc.file_id, os.path.splitext(doc.file_name or "music")[0], ext or ".mp3",
                  doc.file_size or 0)
        return
    if not name.endswith(".zip"):
        ui.send("Файлом я принимаю: фото и видео (в медиатеку), музыку и архив обновления (.zip).")
        return
    if doc.file_size and doc.file_size > 20_000_000:
        ui.send("Архив слишком большой (больше 20 МБ).")
        return
    f = await ctx.bot.get_file(doc.file_id)
    await f.download_to_drive(UPDATE_ZIP)
    await run(check_update, doc.file_name)


def check_update(name):
    ui.send(f"🔍 Проверяю обновление «{name}» на копии: проба запуска и автотесты (2–4 минуты)…")
    log.info("проверка обновления %s", name)
    try:
        files = selfupdate.check(UPDATE_ZIP)
        log.info("проверка пройдена: %s", files)
    except Exception as e:
        log.warning("проверка не прошла: %s", e)
        ui.send(f"❌ Обновление не прошло проверку, ничего не менял.\n{e}")
        return
    db.kv_set("update_name", name)
    probe = selfupdate.last_probe.replace("Проба:", "🧪 Проба запуска на копии базы:") if selfupdate.last_probe else ""
    tests = getattr(selfupdate, "last_tests", "")
    ui.send(f"✅ Проверка пройдена. Файлов: {len(files)}\n" + "\n".join("• " + x for x in files[:15]) +
            (f"\n{probe} — без ошибок." if probe else "") +
            (f"\n🧪 {tests} — все прошли." if tests else "") +
            "\n\nПрименить? Бот перезапустится (≈15 секунд).",
            [[("✅ Применить", "a|apply|0"), ("✖️ Не надо", "a|noapply|0")]])


def do_apply():
    if not os.path.exists(UPDATE_ZIP):
        ui.send("Архив не найден — перешли его ещё раз.")
        return
    b = busy()
    if b:
        ui.send("⏳ Сейчас собирается видео. Нажми «Применить» ещё раз, когда оно придёт." if b == "собирается видео"
                else f"⏳ Сейчас: {b}. Нажми «Применить» ещё раз, когда закончу (обычно 1–2 минуты).",
                [[("✅ Применить", "a|apply|0")]])
        return
    ui.send("⏳ Проверяю ещё раз на копии и применяю (" +
            ("до пары минут" if selfupdate.tested(UPDATE_ZIP) else "2–4 минуты, с автотестами") + ")…")
    try:
        files, push, changed = selfupdate.apply(UPDATE_ZIP, db.kv_get("update_name", ""))
    except Exception as e:
        log.warning("обновление не применено: %s", e)
        ui.send(f"❌ Не применено, бот работает на прежней версии.\n{e}")
        return
    os.remove(UPDATE_ZIP)
    if not changed:
        ui.send("ℹ️ " + push)
        return
    ui.send(f"♻️ Обновление применено ({len(files)} файлов). {push}\nПерезапускаюсь…")
    selfupdate.restart_later()


def rollback_menu():
    """/откат: прежние версии кнопками (новые сверху). Отменённые откатом в список не попадают,
    поэтому второй /откат ведёт ещё на шаг назад."""
    vs = selfupdate.versions(8)
    if not vs:
        ui.send("Прежних версий нет — откатывать некуда.\nСейчас: " + selfupdate.version())
        return
    ui.send("↩️ К какой версии вернуться? Сейчас:\n" + selfupdate.version() +
            "\n\nНажми нужную — бот перезапустится (≈15 с). Новую версию потом можно вернуть, "
            "переслав её архив ещё раз.",
            [[(f"{i}) {v['date']} · {v['name'][:34]}", f"a|rollto|{v['sha'][:12]}")] for i, v in enumerate(vs, 1)])


def send_log_file():
    path = logbuf.log_file()
    if not path:
        ui.send("Журнала пока нет.")
        return
    ui.document(path, "📋 Журнал бота (ключи скрыты). Можно переслать Claude.")


def do_rollback(target=None):
    b = busy()
    if b:
        ui.send(f"⏳ Сейчас {b} — откат {_after(b)}.")
        return
    try:
        v, push, changed = selfupdate.rollback(target)
    except Exception as e:
        ui.send(f"❌ Откат не получился: {e}")
        return
    if not changed:
        ui.send(f"ℹ️ Версия «{v['name']}» уже стоит.")
        return
    ui.send(f"↩️ Вернула версию «{v['name']}» ({v['date']}). {push}\nПерезапускаюсь…")
    selfupdate.restart_later()


TESTS_LOCK = threading.Lock()


def do_tests():
    """/тест: автотесты текущей версии на копии кода и базы. Бот всё это время работает как обычно."""
    if not TESTS_LOCK.acquire(blocking=False):
        ui.send("🧪 Автотесты уже идут — пришлю итог.")
        return
    try:
        ui.send("🧪 Запускаю автотесты на копии кода и базы (2–4 минуты, бот работает дальше)…")
        ok, text = selfupdate.run_tests()
        ui.send(text + ("" if ok else "\nПодробно: /лог тест"))
    finally:
        TESTS_LOCK.release()


def do_pull():
    b = busy()
    if b:
        ui.send(f"⏳ Сейчас {b} — обновлюсь {_after(b)}. Повтори /обновить позже.")
        return
    try:
        changed, note = selfupdate.pull()
    except Exception as e:
        ui.send(f"❌ С GitHub не обновилось: {e}")
        return
    if not changed:
        ui.send("Уже последняя версия: " + selfupdate.version())
        return
    ui.send(f"⬇️ С GitHub пришло файлов: {len(changed)}." + (f"\n{note}" if note else "") +
            "\nПерезапускаюсь… Если новая версия не запустится 3 раза подряд, сторож сам вернёт прежнюю.")
    selfupdate.restart_later()


async def on_button(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if not mine(update):
        return
    await q.answer()
    p = (q.data or "").split("|")
    if p[0] != "a":
        return
    act = p[1]
    pid = int(p[2]) if len(p) > 2 and p[2].lstrip("-").isdigit() and len(p[2]) < 12 else 0
    if act == "approve":
        await run(lambda: _locked(svc.approve, pid))
    elif act == "regen":
        await run(svc.revise, pid, "Напиши совсем другой вариант на ту же тему: другой крючок и объяснения.")
    elif act == "cancel":
        await run(lambda: _locked(svc.cancel, pid))
    elif act in ("apply", "rollback", "noapply", "rollto"):
        try:
            await q.edit_message_reply_markup(reply_markup=None)
        except Exception:
            pass
        if act == "apply":
            await run(do_apply)
        elif act == "rollback":                       # кнопка из старых сообщений — предыдущая версия
            await run(do_rollback)
        elif act == "rollto":
            if len(p) > 2 and re.fullmatch(r"[0-9a-f]{7,40}", p[2]):
                await run(do_rollback, p[2])
        else:
            ui.send("Хорошо, не применяю.")
    elif act in ("later", "noop"):
        try:
            await q.edit_message_reply_markup(reply_markup=None)   # убрать кнопки, чтобы было видно, что нажато
        except Exception:
            pass
        await run(svc.later, pid)
    elif act == "rule":
        try:
            await q.edit_message_reply_markup(reply_markup=None)
        except Exception:
            pass
        svc.rule_from_remark(pid)
    elif act == "autofix":
        try:
            await q.edit_message_reply_markup(reply_markup=None)
        except Exception:
            pass
        await run(svc.autofix, pid)
    elif act == "preview":
        await run(svc.preview, pid)
    elif act == "rec":
        await run(lambda: _locked(svc.start_recording, pid))
    elif act == "recnext":                     # «🎙 Следующий ролик» под проверкой готового видео
        await run(lambda: _locked(svc.start_recording))
    elif act == "recforce":                    # записать, хотя видео другого ролика ещё собирается
        await run(lambda: _locked(svc.start_recording, pid, True))
    elif act == "keep":                        # «👌 Оставить» под проверкой
        try:
            await q.edit_message_reply_markup(reply_markup=None)
        except Exception:
            pass
        await run(svc.keep, pid)
    elif act == "redo":
        await run(lambda: _locked(svc.redo, pid, int(p[3])))
    elif act == "outro":                       # «📌 Это постоянная концовка» под принятой последней фразой
        await run(lambda: _locked(svc.set_outro, pid))
    elif act == "redolist":
        await run(svc.redo_list, pid)
    elif act == "rebuild":
        await run(svc.rebuild, pid)
    elif act == "final":                       # «🏭 Собрать финал» под превью с голосом
        await run(svc.build_final, pid)
    elif act == "resend":                      # финал собран, но в Telegram не ушёл
        await run(svc.resend, pid)
    elif act == "rewrite":                     # сценарий оборвался при перезапуске
        await run(svc.rewrite, pid)
    elif act == "meta":
        await run(svc.meta, pid)
    elif act == "pub":
        await run(svc.published, pid)
    elif act == "batch":
        await run(svc.batch, pid or 7)
    elif act == "new":          # из трекера: row
        await run(lambda: svc.new_project(sheets.topic_at(pid), pid))
    elif act == "frommedia":
        await run(svc.new_from_media, pid)
    elif act == "mdesc":
        await run(svc.describe_again, db.kv_get(f"mbatch_{pid}") or [])
    elif act == "shots":
        await run(svc.shots, pid)
    elif act == "shotsapply":
        try:
            await q.edit_message_reply_markup(reply_markup=None)
        except Exception:
            pass
        await run(svc.apply_shots, pid)
    elif act == "pubpack":
        await run(svc.pubpack, pid)
    elif act == "puball":
        await run(svc.schedule, "все")
    elif act == "days":
        await run(svc.pub_days, pid)
    elif act == "pubday" and len(p) > 3:
        import datetime as _dt
        await run(svc.pubpack, pid, _dt.datetime.strptime(p[3], "%Y%m%d").date())
    elif act == "sched" and len(p) > 3:
        try:
            await q.edit_message_reply_markup(reply_markup=None)
        except Exception:
            pass
        await run(svc.scheduled, pid, p[3])
    elif act == "comp" and len(p) > 3 and p[3].isdigit():   # 📼 сборник по уроку
        await run(svc.comp_start, p[2], int(p[3]))
    elif act == "complink":
        await run(svc.comp_link, pid)
    elif act == "owntopic":                     # ✨ Өз тақырыбым — своя тема
        svc.own_topic()
    elif act == "cur":                          # 📚 Бағдарлама: класс/предмет → разделы
        if len(p) > 2 and p[2]:
            await run(svc.program_book, p[2])
        else:
            await run(svc.program)
    elif act == "cursec" and len(p) > 3 and p[3].isdigit():
        await run(svc.program_section, p[2], int(p[3]))
    elif act in ("curles", "curmore") and len(p) > 3 and p[3].isdigit():
        await run(svc.program_lesson, p[2], int(p[3]), act == "curmore")
    elif act == "curq" and len(p) > 4 and p[3].isdigit() and p[4].isdigit():
        mid = q.message.message_id if q.message else None
        await run(svc.program_pick, p[2], int(p[3]), int(p[4]), mid)
    elif act == "musplay" and len(p) > 2:
        await run(svc.music_play, p[2])
    elif act == "musdef" and len(p) > 2:
        await run(svc.music_menu, p[2])


MENU = [("help", "Все команды"), ("program", "📚 Темы по школьной программе"),
        ("shorts", "Сценарий по теме: /shorts Тема"), ("compilation", "📼 Сборник по уроку (16:9)"), ("media", "Медиатека: фото и видео"),
        ("schedule", "Расписание публикаций"), ("music", "Музыка роликов"), ("memo", "Как снимать для канала"),
        ("youtube", "Заявка на автопубликацию"), ("plan", "Контент-план: /plan 30"),
        ("batch", "Пакет сценариев: /batch 7"), ("rec", "Записать голос (по одному ролику)"), ("stop", "Пауза записи"),
        ("queue", "Что в работе и готовое"), ("list", "Идеи в очереди"), ("review", "Вкл/выкл проверку Claude"),
        ("missing", "Чего не хватало заводу"), ("look", "Общий вид роликов"), ("rules", "Правила для всех роликов"), ("autopilot", "Автопилот качества"), ("cache", "Кэш сцен: быстрая пересборка"), ("outro", "Постоянная концовка"), ("version", "Версия бота"), ("update", "Обновить с GitHub"),
        ("rollback", "Откатить обновление"), ("backup", "Резервная копия базы"),
        ("stock", "Автокадры из фотобанков вкл/выкл"), ("key", "Ключ фотобанка Pixabay"),
        ("costs", "Расходы на Claude"), ("log", "Последние ошибки (журнал)"), ("test", "Автотесты бота на копии")]


def setup_menu():
    """Меню команд по кнопке «/» (удобно с телефона) и уборка старых кнопок прежнего бота."""
    api = f"https://api.telegram.org/bot{C.TELEGRAM_BOT_TOKEN}"
    try:
        requests.post(f"{api}/setMyCommands", json={"commands": [{"command": c, "description": d} for c, d in MENU]},
                      timeout=20)
        if not db.kv_get("old_keyboard_removed"):
            requests.post(f"{api}/sendMessage", json={"chat_id": C.TELEGRAM_CHAT_ID,
                                                      "text": "🧹 Убрал старые кнопки прежнего бота.",
                                                      "reply_markup": {"remove_keyboard": True}}, timeout=20)
            db.kv_set("old_keyboard_removed", True)
    except Exception as e:
        log.warning("menu: %s", e)


async def weekly(ctx: ContextTypes.DEFAULT_TYPE):
    await run(svc.weekly)


async def daily(ctx: ContextTypes.DEFAULT_TYPE):
    await run(svc.daily)


def build_app():
    """Сервис и все обработчики — как при запуске. Отдельно от main(), чтобы проба обновления (bot/guard.py)
    проверяла ровно то же самое на копии базы."""
    global svc
    svc = Service(ui)
    app = Application.builder().token(C.TELEGRAM_BOT_TOKEN).build()
    app.add_handler(MessageHandler(filters.VOICE, on_voice))
    app.add_handler(MessageHandler(filters.AUDIO, on_audio))
    app.add_handler(MessageHandler(filters.PHOTO, on_photo))
    app.add_handler(MessageHandler(filters.VIDEO | filters.VIDEO_NOTE, on_video))
    app.add_handler(MessageHandler(filters.Document.ALL, on_document))
    app.add_handler(MessageHandler(filters.TEXT, on_text))
    app.add_handler(CallbackQueryHandler(on_button))
    tz = zoneinfo.ZoneInfo(C.TIMEZONE)
    app.job_queue.run_daily(weekly, time=datetime.time(9, 0, tzinfo=tz), days=(1,))  # понедельник
    app.job_queue.run_daily(daily, time=datetime.time(3, 30, tzinfo=tz))             # каждую ночь: копия, уборка
    return app


def main():
    if not C.TELEGRAM_BOT_TOKEN or not C.TELEGRAM_CHAT_ID:
        raise SystemExit("Нет TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID в .env")
    # Telegram отдаёт сообщения только одному получателю — webhook должен быть выключен
    try:
        requests.get(f"https://api.telegram.org/bot{C.TELEGRAM_BOT_TOKEN}/deleteWebhook", timeout=30)
    except Exception as e:
        log.warning("deleteWebhook: %s", e)
    app = build_app()
    setup_menu()
    crash = None
    try:
        crash = guard.started()           # версия дошла до работы — сторож больше не откатит её сам
    except Exception as e:
        log.warning("guard: %s", e)
    note = f"\n⚠️ Перед этим бот упал: {crash.get('msg', '')}\nПодробно: /лог" if crash else ""
    ui.send(f"🟢 Бот запущен на сервере. /help\n🔖 {selfupdate.version()}{note}")
    app.run_polling(allowed_updates=["message", "callback_query"], drop_pending_updates=False)


if __name__ == "__main__":
    main()
