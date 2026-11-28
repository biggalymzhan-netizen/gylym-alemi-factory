"""Telegram-бот «Ғылым әлемі» на сервере.  Запуск:  python -m bot.main"""
import asyncio
import datetime
import json
import logging
import os
import zoneinfo

import requests
from telegram import Update
from telegram.ext import Application, CallbackQueryHandler, ContextTypes, MessageHandler, filters

from . import config as C, db, media, publish, selfupdate, sheets
from .service import Service

logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("bot")

HELP = """🐆 Ғылым әлемі — команды

Ролики:
/shorts Тема — один сценарий по теме
/пакет 7 — сценарии пачкой из идей трекера
/запись — записать голос для всех одобренных
/стоп — пауза записи
/очередь — что в работе и готовые заготовки

Идеи:
/план 30 — контент-план по школьной программе
/список — идеи в очереди
Просто текст — добавлю тему в трекер и проверю конкурентов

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

Публикация (18:00 по Астане, по ролику в день):
«📤 Публикация» под готовым видео — название, описание, дата; ставишь в приложении YouTube
/расписание — план; /расписание с 10.12 — начинать с даты; /расписание все — пакеты для всех готовых
/ютуб — как подать заявку на автопубликацию

Контроль и вид:
после каждого превью и видео приходит проверка («🔍 Контролёр») — кнопка «🛠 Исправить по замечаниям»
/модель — кто пишет сценарии: sonnet (по умолчанию), opus или fable (умнее и дороже)
/автопилот 2 — контролёр и агент сами исправляют важное до 2 кругов, превью приходит уже исправленным (0 — выкл)
/вид — общий вид всех роликов (субтитры, Зерек, фон, скорость…); изменить — ответь на сообщение своими словами
/правило <текст> — требование ко всем роликам (сценарист и контролёр учитывают всегда); /правила — список
/контроль — вкл/выкл проверку глазами Claude (технические проверки всегда)
/дорисовать — чего не хватило заводу (пришли этот список Claude в чат — доделает пачкой)
/копия — прислать резервную копию базы

Обновление бота (можно с телефона):
перешли боту архив обновления (.zip) от Claude → «✅ Применить»
/версия — что сейчас стоит
/откат — вернуть предыдущую версию
/обновить — забрать свежий код с GitHub"""


def _markup(buttons):
    return {"inline_keyboard": [[{"text": t, "callback_data": d} for t, d in row] for row in buttons]}


class TelegramUI:
    """Синхронная отправка (вызывается из рабочих потоков)."""
    api = property(lambda self: f"https://api.telegram.org/bot{C.TELEGRAM_BOT_TOKEN}")

    def photo(self, path, caption=""):
        try:
            with open(path, "rb") as f:
                requests.post(f"{self.api}/sendPhoto", data={"chat_id": C.TELEGRAM_CHAT_ID, "caption": caption[:1000]},
                              files={"photo": f}, timeout=60)
        except Exception as e:
            log.warning("photo: %s", e)

    def audio(self, path, caption="", buttons=None):
        data = {"chat_id": C.TELEGRAM_CHAT_ID, "caption": caption[:1000]}
        if buttons:
            data["reply_markup"] = json.dumps(_markup(buttons))
        try:
            with open(path, "rb") as f:
                requests.post(f"{self.api}/sendAudio", data=data, files={"audio": (os.path.basename(path), f)},
                              timeout=120)
        except Exception as e:
            log.warning("audio: %s", e)

    def copy(self, message_id):
        """Повторить своё же сообщение (видео) — без повторной загрузки файла."""
        try:
            requests.post(f"{self.api}/copyMessage", json={"chat_id": C.TELEGRAM_CHAT_ID,
                                                           "from_chat_id": C.TELEGRAM_CHAT_ID,
                                                           "message_id": message_id}, timeout=30)
        except Exception as e:
            log.warning("copy: %s", e)

    def send(self, text, buttons=None, html=False):
        body = {"chat_id": C.TELEGRAM_CHAT_ID, "text": text[:4000]}
        if html:
            body["parse_mode"] = "HTML"
        if buttons:
            body["reply_markup"] = _markup(buttons)
        try:
            r = requests.post(f"https://api.telegram.org/bot{C.TELEGRAM_BOT_TOKEN}/sendMessage",
                              json=body, timeout=30).json()
            if not r.get("ok"):
                log.warning("Telegram не принял сообщение: %s | текст: %s", r.get("description"), text[:120])
            return r.get("result", {}).get("message_id")
        except Exception as e:
            log.warning("send: %s", e)
            return None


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
            ui.send(f"⚠️ Ошибка ({getattr(fn, '__name__', '')}): {e}")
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
        ui.send(HELP)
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
    elif cmd in ("/автопилот", "/autopilot"):
        parts = text.split()
        try:
            n = int(parts[1]) if len(parts) > 1 else (0 if svc.autopilot_rounds() else 2)
        except ValueError:
            n = 2
        svc.set_autopilot(n)
    elif cmd in ("/контроль", "/review"):
        svc.toggle_review()
    elif cmd in ("/дорисовать", "/missing"):
        svc.missing_list()
    elif cmd in ("/копия", "/backup"):
        await run(svc.backup)
    elif cmd in ("/версия", "/version"):
        ui.send("🔖 Версия: " + selfupdate.version())
    elif cmd in ("/откат", "/rollback"):
        ui.send("Вернуть предыдущую версию?\nСейчас: " + selfupdate.version(),
                [[("↩️ Да, откатить", "a|rollback|0")]])
    elif cmd in ("/обновить", "/update"):
        await run(do_pull)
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
    """Не перезапускаться посреди сборки видео."""
    return svc.renders.unfinished_tasks > 0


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
    ui.send(f"🔍 Проверяю обновление «{name}»…")
    log.info("проверка обновления %s", name)
    try:
        files = selfupdate.check(UPDATE_ZIP)
        log.info("проверка пройдена: %s", files)
    except Exception as e:
        log.warning("проверка не прошла: %s", e)
        ui.send(f"❌ Обновление не прошло проверку, ничего не менял.\n{e}")
        return
    db.kv_set("update_name", name)
    ui.send(f"✅ Проверка пройдена. Файлов: {len(files)}\n" + "\n".join("• " + x for x in files[:15]) +
            "\n\nПрименить? Бот перезапустится (≈15 секунд).",
            [[("✅ Применить", "a|apply|0"), ("✖️ Не надо", "a|noapply|0")]])


def do_apply():
    if not os.path.exists(UPDATE_ZIP):
        ui.send("Архив не найден — перешли его ещё раз.")
        return
    if busy():
        ui.send("⏳ Сейчас собирается видео. Нажми «Применить» ещё раз, когда оно придёт.",
                [[("✅ Применить", "a|apply|0")]])
        return
    try:
        files, push, changed = selfupdate.apply(UPDATE_ZIP, db.kv_get("update_name", ""))
    except Exception as e:
        ui.send(f"❌ Не удалось применить, бот работает на старой версии.\n{e}")
        return
    os.remove(UPDATE_ZIP)
    if not changed:
        ui.send("ℹ️ " + push)
        return
    ui.send(f"♻️ Обновление применено ({len(files)} файлов). {push}\nПерезапускаюсь…")
    selfupdate.restart_later()


def do_rollback():
    if busy():
        ui.send("⏳ Сейчас собирается видео — откат после неё.")
        return
    try:
        last, push = selfupdate.rollback()
    except Exception as e:
        ui.send(f"❌ Откат не получился: {e}")
        return
    ui.send(f"↩️ Отменено: «{last}». {push}\nПерезапускаюсь…")
    selfupdate.restart_later()


def do_pull():
    if busy():
        ui.send("⏳ Сейчас собирается видео — обновлюсь после неё. Повтори /обновить позже.")
        return
    try:
        changed = selfupdate.pull()
    except Exception as e:
        ui.send(f"❌ С GitHub не обновилось: {e}")
        return
    if not changed:
        ui.send("Уже последняя версия: " + selfupdate.version())
        return
    ui.send(f"⬇️ С GitHub пришло файлов: {len(changed)}. Перезапускаюсь…")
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
    pid = int(p[2]) if len(p) > 2 and p[2].lstrip("-").isdigit() else 0
    if act == "approve":
        await run(lambda: _locked(svc.approve, pid))
    elif act == "regen":
        await run(svc.revise, pid, "Напиши совсем другой вариант на ту же тему: другой крючок и объяснения.")
    elif act == "cancel":
        await run(lambda: _locked(svc.cancel, pid))
    elif act in ("apply", "rollback", "noapply"):
        try:
            await q.edit_message_reply_markup(reply_markup=None)
        except Exception:
            pass
        if act == "apply":
            await run(do_apply)
        elif act == "rollback":
            await run(do_rollback)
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
    elif act == "redo":
        await run(lambda: _locked(svc.redo, pid, int(p[3])))
    elif act == "redolist":
        await run(svc.redo_list, pid)
    elif act == "rebuild":
        await run(svc.rebuild, pid)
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
    elif act == "musplay" and len(p) > 2:
        await run(svc.music_play, p[2])
    elif act == "musdef" and len(p) > 2:
        await run(svc.music_menu, p[2])


MENU = [("help", "Все команды"), ("shorts", "Сценарий по теме: /shorts Тема"), ("media", "Медиатека: фото и видео"),
        ("schedule", "Расписание публикаций"), ("music", "Музыка роликов"), ("memo", "Как снимать для канала"),
        ("youtube", "Заявка на автопубликацию"), ("plan", "Контент-план: /plan 30"),
        ("batch", "Пакет сценариев: /batch 7"), ("rec", "Записать голос для одобренных"), ("stop", "Пауза записи"),
        ("queue", "Что в работе и готовое"), ("list", "Идеи в очереди"), ("review", "Вкл/выкл проверку Claude"),
        ("missing", "Чего не хватало заводу"), ("look", "Общий вид роликов"), ("rules", "Правила для всех роликов"), ("autopilot", "Автопилот качества"), ("version", "Версия бота"), ("update", "Обновить с GitHub"),
        ("rollback", "Откатить обновление"), ("backup", "Резервная копия базы")]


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


def main():
    global svc
    if not C.TELEGRAM_BOT_TOKEN or not C.TELEGRAM_CHAT_ID:
        raise SystemExit("Нет TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID в .env")
    # Telegram отдаёт сообщения только одному получателю — webhook должен быть выключен
    try:
        requests.get(f"https://api.telegram.org/bot{C.TELEGRAM_BOT_TOKEN}/deleteWebhook", timeout=30)
    except Exception as e:
        log.warning("deleteWebhook: %s", e)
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
    setup_menu()
    ui.send(f"🟢 Бот запущен на сервере. /help\n🔖 {selfupdate.version()}")
    app.run_polling(allowed_updates=["message", "callback_query"], drop_pending_updates=False)


if __name__ == "__main__":
    main()
