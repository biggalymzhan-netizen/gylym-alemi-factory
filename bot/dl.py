"""Ссылка на скачивание большого файла с сервера (шаг 11): сборник 16:9 весит 100–300 МБ, а бот может прислать
в Telegram не больше 50 МБ. Для полного качества — временная ссылка http://<адрес сервера>:<порт>/dl/<секрет>/<имя>.

Маленький HTTP-сервер запускается только при первой ссылке и отдаёт ТОЛЬКО выданные файлы, по длинному случайному
секрету, 48 часов. Адрес сервера — PUBLIC_HOST в .env или узнаётся сам (api.ipify.org). Порт — DOWNLOAD_PORT (8765).
"""
import http.server
import logging
import os
import secrets
import shutil
import threading
import time
import urllib.parse

import requests

log = logging.getLogger(__name__)
PORT = int(os.environ.get("DOWNLOAD_PORT", "8765") or 8765)
TTL = 48 * 3600
_files = {}                 # секрет → (путь, имя, до какого времени)
_server = None
_host = None
_lock = threading.Lock()


def lookup(token):
    """Путь к выданному файлу по секрету или None (нет, истёк, файла уже нет)."""
    with _lock:
        x = _files.get(token)
        if x and x[2] < time.time():
            _files.pop(token, None)
            x = None
    return x if x and os.path.exists(x[0]) else None


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "gylym"

    def do_GET(self):
        parts = urllib.parse.urlparse(self.path).path.strip("/").split("/")
        x = lookup(parts[1]) if len(parts) >= 2 and parts[0] == "dl" else None
        if not x:
            self.send_error(404)
            return
        path, name, _ = x
        self.send_response(200)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Content-Length", str(os.path.getsize(path)))
        self.send_header("Content-Disposition", f'attachment; filename="{name}"')
        self.end_headers()
        with open(path, "rb") as f:
            shutil.copyfileobj(f, self.wfile, 1 << 16)

    def log_message(self, fmt, *args):             # без адресов и секретов в журнале
        pass


def host():
    global _host
    if _host:
        return _host
    _host = os.environ.get("PUBLIC_HOST", "").strip()
    if not _host:
        try:
            _host = requests.get("https://api.ipify.org", timeout=10).text.strip()
        except Exception as e:
            log.warning("адрес сервера не узнать: %s", e)
    return _host


def start():
    global _server
    with _lock:
        if _server:
            return True
        try:
            _server = http.server.ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
        except OSError as e:
            log.warning("ссылка на скачивание: порт %s занят или закрыт: %s", PORT, e)
            return False
        threading.Thread(target=_server.serve_forever, daemon=True).start()
        return True


def link(path, name):
    """Временная ссылка на файл или '' (не вышло — причина в журнале)."""
    h = host()
    if not h or not start():
        return ""
    token = secrets.token_urlsafe(24)
    with _lock:
        _files[token] = (path, name, time.time() + TTL)
    return f"http://{h}:{PORT}/dl/{token}/{urllib.parse.quote(name)}"
