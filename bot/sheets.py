"""Трекер тем в Google Таблице (через сервисный аккаунт Google)."""
import datetime
import logging
from . import config as C

log = logging.getLogger(__name__)
_ws = None


def ws():
    global _ws
    if _ws is None:
        import gspread
        gc = gspread.service_account(filename=C.GOOGLE_CREDENTIALS)
        _ws = gc.open_by_key(C.SPREADSHEET_ID).worksheet(C.SHEET_NAME)
    return _ws


def _topics():
    return ws().col_values(C.COL_TOPIC)   # индекс 0 = строка 1 (заголовок)


def find_row(topic):
    for i, t in enumerate(_topics(), start=1):
        if i > 1 and t.strip() == topic.strip():
            return i
    return None


def next_empty_row():
    vals = _topics()
    for i, t in enumerate(vals, start=1):
        if i > 1 and not t.strip():
            return i
    return max(2, len(vals) + 1)


def add_idea(topic, relevance="", notes="", status="Идея"):
    row = find_row(topic)
    if row:
        return row
    row = next_empty_row()
    today = datetime.date.today().isoformat()
    values = [row - 1, topic, today, status, relevance, "", "", "", "", notes]
    ws().update(range_name=f"A{row}:J{row}", values=[values])
    return row


def set_status(row, status):
    if row:
        try:
            ws().update_cell(row, C.COL_STATUS, status)
        except Exception as e:
            log.warning("set_status: %s", e)


def set_cell(row, col, value):
    if row:
        ws().update_cell(row, col, value)


def topic_at(row):
    return ws().cell(row, C.COL_TOPIC).value


def rows_with_status(*statuses):
    """[(row, topic, status, relevance)] — по порядку в таблице."""
    data = ws().get_all_values()
    out = []
    for i, r in enumerate(data, start=1):
        if i == 1 or len(r) < C.COL_STATUS:
            continue
        topic, status = r[C.COL_TOPIC - 1].strip(), r[C.COL_STATUS - 1].strip()
        rel = r[C.COL_RELEVANCE - 1] if len(r) >= C.COL_RELEVANCE else ""
        if topic and status in statuses:
            out.append((i, topic, status, rel))
    return out


def all_topics():
    return [t for t in _topics()[1:] if t.strip()]
