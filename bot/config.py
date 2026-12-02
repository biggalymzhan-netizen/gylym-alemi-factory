"""Настройки бота. Ключи берутся из файла .env на сервере (не из кода)."""
import os

try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"))
except ImportError:
    pass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.environ.get("DATA_DIR", os.path.join(ROOT, "data"))
os.makedirs(DATA, exist_ok=True)

# --- ключи, присланные боту командой /ключ (data/keys.json: не в git, не в базе и не в /копия) ---
KEYS_FILE = os.path.join(DATA, "keys.json")
try:
    import json as _json
    for _k, _v in (_json.load(open(KEYS_FILE, encoding="utf-8")) or {}).items():
        if _v and not os.environ.get(_k):
            os.environ[_k] = str(_v)
except (OSError, ValueError, AttributeError):
    pass

# --- ключи (.env) ---
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = str(os.environ.get("TELEGRAM_CHAT_ID", ""))
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
YOUTUBE_API_KEY = os.environ.get("YOUTUBE_API_KEY", "")
GOOGLE_CREDENTIALS = os.environ.get("GOOGLE_CREDENTIALS", os.path.join(ROOT, "google.json"))

# --- трекер (Google Таблица) ---
SPREADSHEET_ID = os.environ.get("SPREADSHEET_ID", "1g6E4gJVPzDlXzMdCRmfgeOYrMb4GotisZQX3g_cHutI")
SHEET_NAME = os.environ.get("SHEET_NAME", "Untitled")
COL_ID, COL_TOPIC, COL_DATE, COL_STATUS, COL_RELEVANCE, COL_SOURCES = 1, 2, 3, 4, 5, 6
COL_NOTES = 10
ALL_STATUSES = ["Идея", "Исследование", "Сценарий", "Озвучка", "Монтаж", "Опубликовано"]

# --- агент ---
AGENT_MODEL = os.environ.get("AGENT_MODEL", "claude-sonnet-5-5")
TIMEZONE = os.environ.get("TZ_NAME", "Asia/Almaty")

# --- рендер ---
VIDEOS_DIR = os.path.join(DATA, "videos")
os.makedirs(VIDEOS_DIR, exist_ok=True)
DB_PATH = os.path.join(DATA, "bot.db")
