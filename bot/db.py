"""База проектов (роликов) на SQLite.

Этапы проекта (stage):
  writing   — агент пишет сценарий
  review    — сценарий ждёт одобрения
  approved  — одобрен, ждёт записи голоса
  voiced    — все сцены озвучены, ждёт сборки
  rendering — собирается
  ready     — готовая заготовка (видео собрано)
  published — опубликовано
  cancelled — отменён
"""
import json
import sqlite3
import time
from .config import DB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  topic TEXT NOT NULL,
  row INTEGER,
  stage TEXT NOT NULL,
  script TEXT,
  messages TEXT,
  voices TEXT,
  review_msg_id INTEGER,
  video TEXT,
  created REAL,
  updated REAL
);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS usage (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL, model TEXT, what TEXT, pid INTEGER,
  input INTEGER, output INTEGER, cache_read INTEGER, cache_write INTEGER,
  cost REAL, stop TEXT
);
CREATE INDEX IF NOT EXISTS usage_ts ON usage(ts);
CREATE TABLE IF NOT EXISTS inbox (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT, file_id TEXT, ext TEXT, caption TEXT, reply_to INTEGER, msg_id INTEGER,
  created REAL, tries INTEGER DEFAULT 0, state TEXT DEFAULT 'new', mid INTEGER
);
"""


def conn():
    c = sqlite3.connect(DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    return c


def init():
    with conn() as c:
        c.executescript(SCHEMA)
        cols = {r["name"] for r in c.execute("PRAGMA table_info(projects)")}
        for col in ("preview_msg_id", "video_msg_id"):      # добавлены позже — дописать в старую базу
            if col not in cols:
                c.execute(f"ALTER TABLE projects ADD COLUMN {col} INTEGER")
        if "ts" not in {r["name"] for r in c.execute("PRAGMA table_info(kv)")}:   # шаг 7: возраст ключа — для уборки
            c.execute("ALTER TABLE kv ADD COLUMN ts REAL")
            c.execute("UPDATE kv SET ts=?", (time.time(),))
        if "secs" not in {r["name"] for r in c.execute("PRAGMA table_info(usage)")}:   # аудит 08: сколько ждали Claude
            c.execute("ALTER TABLE usage ADD COLUMN secs REAL")


def _row(r):
    if r is None:
        return None
    d = dict(r)
    for k in ("script", "messages", "voices"):
        d[k] = json.loads(d[k]) if d.get(k) else ([] if k != "script" else None)
    return d


def create(topic, row=None):
    now = time.time()
    with conn() as c:
        cur = c.execute("INSERT INTO projects(topic,row,stage,voices,messages,created,updated) VALUES(?,?,?,?,?,?,?)",
                        (topic, row, "writing", "[]", "[]", now, now))
        return cur.lastrowid


def get(pid):
    with conn() as c:
        return _row(c.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone())


def by_review_msg(msg_id):
    with conn() as c:
        return _row(c.execute("SELECT * FROM projects WHERE review_msg_id=?", (msg_id,)).fetchone())


def by_any_msg(msg_id):
    """Проект и вид сообщения, на которое ответили: 'script', 'preview' или 'video'."""
    with conn() as c:
        for col, kind in (("review_msg_id", "script"), ("preview_msg_id", "preview"), ("video_msg_id", "video")):
            r = c.execute(f"SELECT * FROM projects WHERE {col}=?", (msg_id,)).fetchone()
            if r:
                return _row(r), kind
    return None, None


def update(pid, **kw):
    sets, vals = [], []
    for k, v in kw.items():
        if k in ("script", "messages", "voices"):
            v = json.dumps(v, ensure_ascii=False)
        sets.append(f"{k}=?")
        vals.append(v)
    sets.append("updated=?")
    vals.append(time.time())
    vals.append(pid)
    with conn() as c:
        c.execute(f"UPDATE projects SET {', '.join(sets)} WHERE id=?", vals)


def list_stage(*stages):
    q = ",".join("?" * len(stages))
    with conn() as c:
        return [_row(r) for r in c.execute(f"SELECT * FROM projects WHERE stage IN ({q}) ORDER BY id", stages)]


def kv_get(k, default=None):
    with conn() as c:
        r = c.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return json.loads(r["v"]) if r else default


_kv_ts = None


def kv_set(k, v):
    global _kv_ts
    with conn() as c:
        if _kv_ts is None:
            _kv_ts = "ts" in {r["name"] for r in c.execute("PRAGMA table_info(kv)")}
        if _kv_ts:
            c.execute("INSERT INTO kv(k,v,ts) VALUES(?,?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v, ts=excluded.ts",
                      (k, json.dumps(v, ensure_ascii=False), time.time()))
        else:
            c.execute("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                      (k, json.dumps(v, ensure_ascii=False)))


# служебные ключи, которые нужны неделями, а не годами: ответы на сообщения, проверки, черновики правок
TRANSIENT = ("shot_ask_", "media_msg_", "lesson_ask_", "own_topic_", "review_", "auto_log_", "last_remark_", "shots_",
             "stock_seen_", "focus_", "remarks_", "tremarks_", "hold_", "research:", "research_of_", "lesson_q:", "mbatch_")


def kv_cleanup(days=90):
    """Удалить служебные ключи старше days дней (уроки, правила, расписание и настройки не трогаем)."""
    edge = time.time() - days * 86400
    with conn() as c:
        if "ts" not in {r["name"] for r in c.execute("PRAGMA table_info(kv)")}:
            return 0
        n = 0
        for p in TRANSIENT:
            n += c.execute("DELETE FROM kv WHERE substr(k, 1, ?) = ? AND ts < ?", (len(p), p, edge)).rowcount
        return n


def snapshot(dst):
    """Целая копия базы, даже если бот в неё пишет (sqlite backup, не копирование файла на ходу)."""
    src, out = sqlite3.connect(DB_PATH, timeout=30), sqlite3.connect(dst)
    try:
        src.backup(out)
    finally:
        out.close()
        src.close()
    return dst


# ---------------- учёт расходов на Claude (/расходы) ----------------
def usage_add(model, what, pid, inp, out, cache_read, cache_write, cost, stop="", secs=None):
    """Один вызов Claude (stop «сбой: …» — неудачная попытка, без токенов и без денег); secs — сколько он шёл."""
    row = (time.time(), model, what, pid, inp, out, cache_read, cache_write, cost, stop, secs)
    sql = ("INSERT INTO usage(ts,model,what,pid,input,output,cache_read,cache_write,cost,stop,secs) "
           "VALUES(?,?,?,?,?,?,?,?,?,?,?)")
    try:
        with conn() as c:
            c.execute(sql, row)
    except sqlite3.OperationalError as e:
        if "no such table" not in str(e) and "no column" not in str(e) and "has no column" not in str(e):
            raise
        init()                      # база без таблицы (вызов до db.init, проба, тест сборки) — создать и записать
        with conn() as c:
            c.execute(sql, row)


def usage_since(ts):
    with conn() as c:
        return [dict(r) for r in c.execute("SELECT * FROM usage WHERE ts>=? ORDER BY id", (ts,))]


# ---------------- входящие кадры (шаг 5): переживают перезапуск ----------------
# state: new — ещё не в медиатеке; done — в медиатеке (mid), ждёт сводки «📷 В медиатеке». После сводки — удаляется.
def inbox_add(kind, file_id, ext, caption, reply_to, msg_id):
    with conn() as c:
        return c.execute("INSERT INTO inbox(kind,file_id,ext,caption,reply_to,msg_id,created) VALUES(?,?,?,?,?,?,?)",
                         (kind, file_id, ext, caption, reply_to, msg_id, time.time())).lastrowid


def inbox_set(iid, **kw):
    if not iid:
        return
    sets = ", ".join(f"{k}=?" for k in kw)
    with conn() as c:
        c.execute(f"UPDATE inbox SET {sets} WHERE id=?", list(kw.values()) + [iid])


def inbox_tried(iid):
    if iid:
        with conn() as c:
            c.execute("UPDATE inbox SET tries=tries+1 WHERE id=?", (iid,))


def inbox_del(iid=None, mids=None):
    with conn() as c:
        if iid:
            c.execute("DELETE FROM inbox WHERE id=?", (iid,))
        for m in mids or []:
            c.execute("DELETE FROM inbox WHERE state='done' AND mid=?", (m,))


def inbox_list(state):
    with conn() as c:
        return [dict(r) for r in c.execute("SELECT * FROM inbox WHERE state=? ORDER BY id", (state,))]
