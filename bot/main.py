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

from . import config as C, db, selfupdate, sheets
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

Контроль и вид:
после каждого превью и видео приходит проверка («🔍 Контролёр») — кнопка «🛠 Исправить по замечаниям»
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


class TelegramUI:
    """Синхронная отправка (вызывается из рабочих потоков)."""
    def send(self, text, buttons=None):
        body = {"chat_id": C.TELEGRAM_CHAT_ID, "text": text[:4000]}
        if buttons:
            body["reply_markup"] = {"inline_keyboard": [[{"text": t, "callback_data": d} for t, d in row]
                                                        for row in buttons]}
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
    v = update.message.voice or update.message.audio
    await run(lambda: _locked(svc.on_voice, v.file_id, v.duration or 0))


# ---------------- ОБНОВЛЕНИЕ ИЗ TELEGRAM ----------------
UPDATE_ZIP = os.path.join(C.DATA, "update.zip")


def busy():
    """Не перезапускаться посреди сборки видео."""
    return svc.renders.unfinished_tasks > 0


async def on_document(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not mine(update):
        return
    doc = update.message.document
    if not (doc.file_name or "").lower().endswith(".zip"):
        ui.send("Я принимаю файлом только архив обновления (.zip).")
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


MENU = [("help", "Все команды"), ("shorts", "Сценарий по теме: /shorts Тема"), ("plan", "Контент-план: /plan 30"),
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
    app.add_handler(MessageHandler(filters.VOICE | filters.AUDIO, on_voice))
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
