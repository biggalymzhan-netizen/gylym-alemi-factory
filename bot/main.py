"""Telegram-бот «Ғылым әлемі» на сервере.  Запуск:  python -m bot.main"""
import asyncio
import datetime
import json
import logging
import zoneinfo

import requests
from telegram import Update
from telegram.ext import Application, CallbackQueryHandler, ContextTypes, MessageHandler, filters

from . import config as C, db, sheets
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
Правка анимации — ответь текстом на превью или на готовое видео."""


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
            return r.get("result", {}).get("message_id")
        except Exception as e:
            log.warning("send: %s", e)
            return None


ui = TelegramUI()
svc = None


def mine(update: Update):
    chat = update.effective_chat
    return chat and str(chat.id) == C.TELEGRAM_CHAT_ID


async def run(fn, *args):
    """Долгую работу — в отдельный поток, чтобы бот не «замирал»."""
    async def job():
        try:
            await asyncio.to_thread(fn, *args)
        except Exception as e:
            log.exception("job")
            ui.send(f"⚠️ Ошибка: {e}")
    asyncio.create_task(job())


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
    elif act in ("later", "noop"):
        try:
            await q.edit_message_reply_markup(reply_markup=None)   # убрать кнопки, чтобы было видно, что нажато
        except Exception:
            pass
        await run(svc.later, pid)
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
    app.add_handler(MessageHandler(filters.TEXT, on_text))
    app.add_handler(CallbackQueryHandler(on_button))
    tz = zoneinfo.ZoneInfo(C.TIMEZONE)
    app.job_queue.run_daily(weekly, time=datetime.time(9, 0, tzinfo=tz), days=(1,))  # понедельник
    ui.send("🟢 Бот запущен на сервере. /help")
    app.run_polling(allowed_updates=["message", "callback_query"], drop_pending_updates=False)


if __name__ == "__main__":
    main()
