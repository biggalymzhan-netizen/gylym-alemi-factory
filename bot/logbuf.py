"""Журнал бота, который видно с телефона (/лог), и маскировка ключей.

- Всё, что бот пишет в журнал, идёт ещё и в data/logs/bot.log (3 файла по 2 МБ, старые стираются сами).
- Предупреждения и ошибки — ещё и в data/logs/errors.jsonl: их показывает /лог (30 последних).
- Вывод каждой сборки видео — в data/logs/builds/: /лог сборка (последняя), /лог сборка 12 (ролика #12).
- Ключи (Telegram, Claude, Google, GitHub) не попадают ни в журнал, ни в файлы, ни в чат: mask() меняет их на ***.
Только стандартная библиотека: модулем пользуется и сторож (guard.py), даже когда остальной код сломан.
"""
import datetime
import glob
import json
import logging
import logging.handlers
import os
import re
import threading
import time
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
_lock = threading.Lock()


def data_dir():
    return os.environ.get("DATA_DIR") or os.path.join(ROOT, "data")


def logs_dir(*sub):
    d = os.path.join(data_dir(), "logs", *sub)
    os.makedirs(d, exist_ok=True)
    return d


def local_time(ts=None, fmt="%d.%m %H:%M"):
    """Время по Астане (как в остальном боте), даже если часы сервера в UTC."""
    ts = time.time() if ts is None else ts
    try:
        import zoneinfo
        tz = zoneinfo.ZoneInfo(os.environ.get("TZ_NAME", "Asia/Almaty"))
        return datetime.datetime.fromtimestamp(ts, tz).strftime(fmt)
    except Exception:
        return time.strftime(fmt, time.localtime(ts))


# ---------------- маскировка ключей ----------------
SECRET_NAMES = ("TELEGRAM_BOT_TOKEN", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "YOUTUBE_API_KEY", "GITHUB_TOKEN",
                "PIXABAY_API_KEY")
_HINTS = ("TOKEN", "SECRET", "PASSWORD", "PASSWD", "API_KEY", "APIKEY", "ACCESS_KEY", "PRIVATE_KEY")

_PATTERNS = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S), "[ключ скрыт]"),
    (re.compile(r"(?:(?<=bot)|(?<![\w-]))\d{6,12}(?::|%3A)[A-Za-z0-9_-]{30,}"), "***"),     # токен бота (и в адресе /bot…)
    (re.compile(r"sk-ant-[A-Za-z0-9_-]{8,}"), "sk-ant-***"),                                 # Anthropic
    (re.compile(r"AIza[0-9A-Za-z_-]{20,}"), "AIza***"),                                     # Google (Gemini, YouTube)
    (re.compile(r"(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]{16,}"), "gh***"),                  # GitHub
    (re.compile(r"(https?://)[^/\s:@]+:[^/\s@]+@"), r"\1***@"),                             # логин:пароль в адресе
    (re.compile(r"(?i)([?&](?:key|token|access_token|api_key|apikey|secret|sig|signature)=)[^&\s\"'<>]+"), r"\1***"),
    (re.compile(r"(?i)(authorization['\"]?\s*[:=]\s*['\"]?(?:basic|bearer|token)\s+)[A-Za-z0-9+/=._~-]+"), r"\1***"),
    (re.compile(r"(?i)(x-api-key['\"]?\s*[:=]\s*['\"]?)[^'\"\s,}]+"), r"\1***"),
    (re.compile(r"(?i)(\"private_key(?:_id)?\"\s*:\s*\")[^\"]*"), r"\1***"),
]


def _secret_values():
    vals = set()
    for k, v in os.environ.items():
        if not v:
            continue
        ku = k.upper()
        if (ku in SECRET_NAMES and len(v) >= 6) or (len(v) >= 12 and any(h in ku for h in _HINTS)):
            vals.add(v)
    return sorted(vals, key=len, reverse=True)


def mask(text):
    """Текст без ключей: значения ключей из .env и всё, что похоже на ключ, → ***."""
    if text is None:
        return ""
    s = text if isinstance(text, str) else str(text)
    if not s:
        return s
    for v in _secret_values():
        if v in s:
            s = s.replace(v, "***")
    for rx, rep in _PATTERNS:
        s = rx.sub(rep, s)
    return s


class MaskFormatter(logging.Formatter):
    """Обычный формат журнала, но без ключей и со временем по Астане."""

    def formatTime(self, record, datefmt=None):
        return local_time(record.created, datefmt or "%Y-%m-%d %H:%M:%S")

    def format(self, record):
        return mask(super().format(record))


# ---------------- ошибки для /лог ----------------
def errors_path():
    return os.path.join(logs_dir(), "errors.jsonl")


def _where(tb):
    """Последнее место в нашем коде (bot/ или factory/), где случилась ошибка: «service.py:440 render»."""
    best = ""
    for fr in traceback.extract_tb(tb):
        f = fr.filename.replace("\\", "/")
        if "/bot/" in f or "/factory/" in f:
            best = f"{os.path.basename(f)}:{fr.lineno} {fr.name}"
    return best


_TB_FILE = re.compile(r'File "([^"]+)", line (\d+), in (\S+)')


def _from_tb_text(text):
    """Текст трассировки (log.error(traceback.format_exc())) → (последняя строка, место в нашем коде)."""
    lines = [x for x in text.strip().splitlines() if x.strip()]
    last = lines[-1].strip() if lines else text.strip()
    where = ""
    for m in _TB_FILE.finditer(text):
        f = m.group(1).replace("\\", "/")
        if "/bot/" in f or "/factory/" in f:
            where = f"{os.path.basename(f)}:{m.group(2)} {m.group(3)}"
    return last, where


def add_error(level, src, msg, exc_info=None):
    """Записать предупреждение/ошибку для /лог (переживает перезапуск бота)."""
    msg = str(msg or "")
    exc, where = "", ""
    if exc_info and exc_info[0] is not None:
        exc = "".join(traceback.format_exception_only(exc_info[0], exc_info[1])).strip().splitlines()[-1]
        where = _where(exc_info[2])
    if "Traceback (most recent call last)" in msg:
        head = msg.split("Traceback (most recent call last)")[0].strip().rstrip(":").strip()
        last, w = _from_tb_text(msg)
        msg, exc, where = head, exc or last, where or w
    entry = {"t": round(time.time()), "lvl": level, "src": src, "msg": mask(msg)[:700]}
    if exc:
        entry["exc"] = mask(exc)[:400]
    if where:
        entry["at"] = where
    line = json.dumps(entry, ensure_ascii=False)
    with _lock:
        path = errors_path()
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
        try:
            if os.path.getsize(path) > 400_000:            # файл не растёт бесконечно: оставляем 300 последних
                keep = open(path, encoding="utf-8").read().splitlines()[-300:]
                with open(path, "w", encoding="utf-8") as f:
                    f.write("\n".join(keep) + "\n")
        except OSError:
            pass


class ErrorFile(logging.Handler):
    """WARNING и выше — в errors.jsonl, их показывает /лог."""

    def __init__(self):
        super().__init__(logging.WARNING)

    def emit(self, record):
        try:
            add_error(record.levelname, record.name, record.getMessage(), record.exc_info)
        except Exception:
            pass                                            # журнал не должен ронять бота


def errors(n=30):
    """Последние n записей (подряд одинаковые склеены: «×5»)."""
    try:
        lines = open(errors_path(), encoding="utf-8").read().splitlines()[-400:]
    except OSError:
        return []
    out = []
    for ln in lines:
        try:
            e = json.loads(ln)
        except ValueError:
            continue
        key = (e.get("src"), e.get("msg"), e.get("exc"))
        if out and (out[-1].get("src"), out[-1].get("msg"), out[-1].get("exc")) == key:
            out[-1]["n"] = out[-1].get("n", 1) + 1
            out[-1]["t"] = e.get("t", out[-1]["t"])
        else:
            out.append(e)
    return out[-n:]


def errors_text(n=30, limit=3800):
    items = errors(n)
    tail = ("\n\n/лог сборка — журнал последней сборки видео (/лог сборка 12 — ролика #12)"
            "\n/лог файл — весь журнал файлом (ключи скрыты)")
    if not items:
        return "📋 Ошибок и предупреждений нет 👍" + tail
    lines = []
    for e in items:
        icon = "❌" if e.get("lvl") in ("ERROR", "CRITICAL") else "⚠️"
        body = e.get("msg") or ""
        if e.get("exc") and e["exc"] not in body:
            body = (body + " — " if body else "") + e["exc"]
        if e.get("at"):
            body += f" [{e['at']}]"
        if e.get("n", 1) > 1:
            body += f" (×{e['n']})"
        lines.append(f"{local_time(e.get('t'))} {icon} {e.get('src', '')}: {body[:350]}")
    head = f"📋 Последние ошибки и предупреждения ({len(lines)}, новые внизу):\n"
    while len(lines) > 1 and len(head) + sum(len(x) + 1 for x in lines) + len(tail) > limit:
        lines.pop(0)
    return head + "\n".join(lines) + tail


# ---------------- журнал сборок ----------------
def save_build(pid, kind, ok, out="", err="", secs=None, note=""):
    """Сохранить вывод завода (для /лог сборка). Возвращает путь или None."""
    try:
        d = logs_dir("builds")
        path = os.path.join(d, f"{pid}-{kind}.log")
        head = (f"#{pid} {'превью' if kind == 'preview' else kind} · {'готово' if ok else 'ОШИБКА'} · "
                f"{local_time()}" + (f" · {secs:.0f} с" if secs else ""))
        body = (out or "").strip()
        if (err or "").strip():
            body += ("\n--- ошибки ---\n" if body else "") + err.strip()
        if note:
            body = note + ("\n" + body if body else "")
        with open(path, "w", encoding="utf-8") as f:
            f.write(head + "\n\n" + mask(body)[-200_000:] + "\n")
        old = sorted(glob.glob(os.path.join(d, "*.log")), key=os.path.getmtime)[:-30]
        for x in old:
            os.remove(x)
        return path
    except Exception:
        return None


def build_text(pid=None, limit=3800):
    files = sorted(glob.glob(os.path.join(logs_dir("builds"), "*.log")), key=os.path.getmtime)
    if pid:
        files = [f for f in files if os.path.basename(f).startswith(f"{pid}-")]
    if not files:
        return f"🏭 Журнала сборки #{pid} нет." if pid else "🏭 Журналов сборки пока нет."
    text = open(files[-1], encoding="utf-8").read()
    head, _, body = text.partition("\n\n")
    body = body.strip() or "(завод ничего не написал)"
    room = limit - len(head) - 40
    if len(body) > room:
        body = "…" + body[-room:]
    return f"🏭 Сборка {head}\n\n{body}"


_ERR_LINE = re.compile(r"^(?:[\w.]+(?:Error|Exception|Exit|Interrupt|Expired)\b|Error\b|ERROR\b|❌)")


def reason(text, limit=300):
    """Короткая причина из вывода программы: последняя строка с ошибкой (или просто последняя строка)."""
    lines = [x.strip() for x in str(text or "").strip().splitlines() if x.strip()]
    if not lines:
        return "причина неизвестна"
    for x in reversed(lines):
        if _ERR_LINE.match(x):
            return mask(x)[:limit]
    return mask(lines[-1])[:limit]


def log_file():
    p = os.path.join(logs_dir(), "bot.log")
    return p if os.path.exists(p) else None


# ---------------- автотесты ----------------
def tests_path():
    return os.path.join(logs_dir(), "tests.log")


def save_tests(text):
    """Полный отчёт последних автотестов (для /лог тест)."""
    try:
        with open(tests_path(), "w", encoding="utf-8") as f:
            f.write(f"{local_time()}\n{mask(text)[-300_000:]}\n")
    except OSError:
        pass


def tests_text(limit=3800):
    try:
        text = open(tests_path(), encoding="utf-8").read().strip()
    except OSError:
        return "🧪 Автотестов ещё не было. Запустить: /тест"
    when, _, body = text.partition("\n")
    head, _, details = body.partition("--- подробности ---")
    out = f"🧪 Автотесты ({when}):\n{head.strip()}"
    if details.strip():
        room = limit - len(out) - 30
        out += "\n\nПодробности:\n" + (details.strip()[:room] + ("…" if len(details.strip()) > room else ""))
    return out


# ---------------- настройка журнала ----------------
def setup(level=logging.INFO):
    """Журнал бота: экран (journalctl) + data/logs/bot.log + ошибки для /лог. Везде без ключей."""
    root = logging.getLogger()
    if getattr(root, "_gylym_logbuf", False):
        return
    root._gylym_logbuf = True
    root.setLevel(level)
    fmt = MaskFormatter(FORMAT)
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    root.addHandler(sh)
    try:
        fh = logging.handlers.RotatingFileHandler(os.path.join(logs_dir(), "bot.log"), maxBytes=2_000_000,
                                                  backupCount=2, encoding="utf-8")
        fh.setFormatter(fmt)
        root.addHandler(fh)
        root.addHandler(ErrorFile())
    except OSError as e:
        root.warning("журнал в файл не пишется: %s", e)
    logging.getLogger("httpx").setLevel(logging.WARNING)      # в его строках адрес с токеном бота
