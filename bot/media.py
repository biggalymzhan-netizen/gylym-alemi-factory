"""Медиатека: фото и видео Галы для роликов.

Гала шлёт боту фото/видео (можно файлом — так лучше качество). Бот сохраняет в data/media,
Claude смотрит кадр и описывает (что там, где главные предметы, какие детские вопросы можно объяснить),
агент-сценарист потом сам подбирает кадры к сценам: на весь экран или «открыткой».
Лёгкий модуль (без manim).
"""
import base64
import io
import json
import logging
import os
import shutil
import subprocess
import time
import uuid

import requests

from . import config as C, db

log = logging.getLogger(__name__)

MEDIA_DIR = os.path.join(C.DATA, "media")
THUMBS = os.path.join(MEDIA_DIR, "thumbs")
MUSIC_DIR = os.path.join(C.DATA, "music")
for _d in (MEDIA_DIR, THUMBS, MUSIC_DIR):
    os.makedirs(_d, exist_ok=True)

PHOTO_EXT = (".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".bmp", ".tif", ".tiff")
VIDEO_EXT = (".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi", ".3gp")
AUDIO_EXT = (".mp3", ".m4a", ".ogg", ".oga", ".wav", ".aac", ".flac", ".opus")
MAX_TG = 20 * 1024 * 1024          # бот может скачать из Telegram не больше 20 МБ

SCHEMA = """
CREATE TABLE IF NOT EXISTS media (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT, path TEXT, thumb TEXT, w INTEGER, h INTEGER, dur REAL,
  caption TEXT, info TEXT, created REAL, used TEXT, deleted INTEGER DEFAULT 0, source TEXT
);
"""


def init():
    with db.conn() as c:
        c.executescript(SCHEMA)
        cols = {r["name"] for r in c.execute("PRAGMA table_info(media)")}
        if "source" not in cols:                 # фотобанк: откуда кадр, автор, лицензия (шаг 8б)
            c.execute("ALTER TABLE media ADD COLUMN source TEXT")


def _row(r):
    if r is None:
        return None
    d = dict(r)
    d["info"] = json.loads(d["info"]) if d.get("info") else {}
    d["used"] = json.loads(d["used"]) if d.get("used") else []
    d["source"] = json.loads(d["source"]) if d.get("source") else None
    return d


def get(mid):
    with db.conn() as c:
        return _row(c.execute("SELECT * FROM media WHERE id=? AND deleted=0", (int(mid),)).fetchone())


def recent(n=20, days=None):
    q, args = "SELECT * FROM media WHERE deleted=0", []
    if days:
        q += " AND created>?"
        args.append(time.time() - days * 86400)
    q += " ORDER BY id DESC LIMIT ?"
    args.append(int(n))
    with db.conn() as c:
        return [_row(r) for r in c.execute(q, args)]


def update(mid, **kw):
    sets, vals = [], []
    for k, v in kw.items():
        if k in ("info", "used", "source"):
            v = json.dumps(v, ensure_ascii=False) if v is not None else None
        sets.append(f"{k}=?")
        vals.append(v)
    vals.append(int(mid))
    with db.conn() as c:
        c.execute(f"UPDATE media SET {', '.join(sets)} WHERE id=?", vals)


def delete(mid):
    m = get(mid)
    if not m:
        return False
    for p in (m.get("path"), m.get("thumb")):
        try:
            if p:
                os.remove(p)
        except OSError:
            pass
    update(mid, deleted=1)
    return True


def mark_used(ids, pid):
    for i in ids:
        m = get(i)
        if m and pid not in m["used"]:
            update(i, used=m["used"] + [pid])


# ---------------- файлы ----------------
def probe(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                        "stream=width,height:stream_side_data=rotation:stream_tags=rotate:format=duration",
                        "-of", "json", path], capture_output=True, text=True, timeout=60)
    d = json.loads(r.stdout or "{}")
    st = (d.get("streams") or [{}])[0]
    w, h = int(st.get("width") or 0), int(st.get("height") or 0)
    rot = 0
    for sd in st.get("side_data_list") or []:
        if "rotation" in sd:
            rot = int(float(sd["rotation"]))
    if (st.get("tags") or {}).get("rotate"):
        rot = int(float(st["tags"]["rotate"]))
    if abs(rot) % 180 == 90:
        w, h = h, w
    try:
        dur = float((d.get("format") or {}).get("duration") or 0)
    except ValueError:
        dur = 0.0
    return w, h, dur


TONEMAP = ("zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=tonemap=hable:desat=0,"
           "zscale=t=bt709:m=bt709:r=tv,format=yuv420p,")


def _hdr(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=color_transfer",
                        "-of", "csv=p=0", path], capture_output=True, text=True, timeout=60)
    return TONEMAP if (r.stdout or "").strip() in ("arib-std-b67", "smpte2084") else ""


def _open_image(path):
    from PIL import Image, ImageOps
    try:
        import pillow_heif
        pillow_heif.register_heif_opener()
    except Exception:
        pass
    im = Image.open(path)
    im = ImageOps.exif_transpose(im)
    return im.convert("RGB")


def tg_download(file_id, dst):
    api = f"https://api.telegram.org/bot{C.TELEGRAM_BOT_TOKEN}"
    info = requests.get(f"{api}/getFile", params={"file_id": file_id}, timeout=30).json()
    if not info.get("ok"):
        raise RuntimeError(info.get("description", "Telegram не отдал файл"))
    path = info["result"]["file_path"]
    with requests.get(f"https://api.telegram.org/file/bot{C.TELEGRAM_BOT_TOKEN}/{path}", stream=True,
                      timeout=120) as r:
        r.raise_for_status()
        with open(dst, "wb") as f:
            for chunk in r.iter_content(1 << 16):
                f.write(chunk)
    return dst


def ingest(file_id, kind, ext, caption=""):
    """Скачать из Telegram и положить в медиатеку. Возвращает запись (без описания)."""
    tmp = os.path.join(MEDIA_DIR, f"tmp_{uuid.uuid4().hex}{ext}")
    tg_download(file_id, tmp)
    return store(tmp, kind, ext, caption)


def store(tmp, kind, ext, caption="", source=None):
    """Файл tmp (будет перенесён или удалён) → запись медиатеки. source — откуда кадр (фотобанк, автор, лицензия)."""
    mid = None
    try:
        with db.conn() as c:
            mid = c.execute("INSERT INTO media(kind,caption,created,used,source) VALUES(?,?,?,?,?)",
                            (kind, caption or "", time.time(), "[]",
                             json.dumps(source, ensure_ascii=False) if source else None)).lastrowid
        thumb = os.path.join(THUMBS, f"{mid}.jpg")
        if kind == "photo":
            im = _open_image(tmp)
            im.thumbnail((3200, 3200))
            path = os.path.join(MEDIA_DIR, f"{mid}.jpg")
            im.save(path, "JPEG", quality=92)
            w, h = im.size
            dur = 0.0
            t = im.copy()
            t.thumbnail((360, 360))
            t.save(thumb, "JPEG", quality=85)
            os.remove(tmp)
        else:
            path = os.path.join(MEDIA_DIR, f"{mid}{ext}")
            shutil.move(tmp, path)
            w, h, dur = probe(path)
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{max(0.0, dur * 0.4):.2f}", "-i", path,
                            "-frames:v", "1", "-vf", _hdr(path) + "scale=360:360:force_original_aspect_ratio=decrease",
                            thumb], timeout=60)
        if not w or not h:
            raise RuntimeError("файл не читается как фото/видео")
        update(mid, path=path, thumb=thumb, w=w, h=h, dur=round(dur, 2))
        return get(mid)
    except Exception:
        if mid is not None:
            update(mid, deleted=1)
        raise
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


# ---------------- описание глазами Claude ----------------
VISION_PROMPT = """Это кадр для детского научного YouTube-канала «Ғылым әлемі» (казахский, дети 8–12 лет).
Автор снимает сама (например, Зерек путешествует по Японии). Опиши кадр, чтобы сценарист мог использовать его в Shorts.
{extra}Ответь ТОЛЬКО JSON:
{{"title": "короткое название по-русски, 2–5 слов",
 "what": "что в кадре — конкретно, 1–2 предложения по-русски (предметы, место, погода, время суток)",
 "objects": [{{"name": "главный предмет по-русски", "kk": "по-казахски", "x": 0.5, "y": 0.4}}],
 "ideas": ["2–3 детских научных вопроса, которые можно объяснить этим кадром (по-русски)"],
 "place": "где снято, если понятно, иначе пусто",
 "quality": "ок | темно | смазано | наклонено | мелко — коротко",
 "faces": false,
 "text": "надписи в кадре, если есть"}}
objects — до 5 главных предметов; x, y — центр предмета в долях ширины и высоты кадра (0..1, от левого верхнего угла).
faces — true, если крупно видны узнаваемые лица посторонних людей (для детского канала лучше без них).
Строго валидный JSON: внутри текстов НЕ используй двойные кавычки (цитаты и надписи — «ёлочками»)."""


VISION_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"}, "what": {"type": "string"},
        "objects": {"type": "array", "items": {"type": "object", "properties": {
            "name": {"type": "string"}, "kk": {"type": "string"}, "x": {"type": "number"}, "y": {"type": "number"}},
            "required": ["name", "kk", "x", "y"]}},
        "ideas": {"type": "array", "items": {"type": "string"}},
        "place": {"type": "string"}, "quality": {"type": "string"}, "faces": {"type": "boolean"}, "text": {"type": "string"},
    },
    "required": ["title", "what", "objects", "ideas", "place", "quality", "faces", "text"],
}


def _image_b64(m):
    """Фото → JPEG до 1024 px; видео → три кадра в ряд (начало, середина, конец)."""
    from PIL import Image
    if m["kind"] == "photo":
        im = _open_image(m["path"])
        im.thumbnail((1024, 1024))
        frames = [im]
    else:
        frames = []
        tm = _hdr(m["path"])
        for f in (0.15, 0.5, 0.85):
            r = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{max(0.0, (m['dur'] or 1) * f):.2f}", "-i", m["path"],
                                "-frames:v", "1", "-vf", tm + "scale=512:512:force_original_aspect_ratio=decrease",
                                "-f", "image2pipe", "-vcodec", "mjpeg", "-"], capture_output=True, timeout=60)
            if r.stdout:
                frames.append(Image.open(io.BytesIO(r.stdout)).convert("RGB"))
        if not frames:
            raise RuntimeError("не удалось взять кадры из видео")
    W = sum(f.width for f in frames) + 8 * (len(frames) - 1)
    H = max(f.height for f in frames)
    sheet = Image.new("RGB", (W, H), (0, 0, 0))
    x = 0
    for f in frames:
        sheet.paste(f, (x, 0))
        x += f.width + 8
    buf = io.BytesIO()
    sheet.save(buf, "JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode()


def describe(m, author=False):
    """author=True — автор только что поправила описание: её слова — правда о кадре."""
    from . import agent
    extra = ""
    if m["kind"] == "video":
        extra += f"Это ВИДЕО {m['dur']:.0f} с: три кадра в ряд — начало, середина, конец. Координаты объектов — по среднему кадру.\n"
    if m.get("caption"):
        extra += (f"Автор точно знает, что на кадре: «{m['caption']}». Это правда, она важнее твоего впечатления: "
                  "title и what должны говорить то же самое; не добавляй места, погоду и подробности, которых нет "
                  "в подписи и которые не видно явно.\n")
    content = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": _image_b64(m)}},
               {"type": "text", "text": VISION_PROMPT.format(extra=extra)}]
    msgs = [{"role": "user", "content": content}]
    # повторы при перегрузке и сбоях сети — внутри agent (раньше здесь была одна своя повторная попытка)
    info = agent.call_claude_json(msgs, system="Ты внимательный фоторедактор.", max_tokens=6000, schema=VISION_SCHEMA,
                                  what="описание кадра")
    if not isinstance(info, dict) or not (info.get("what") or info.get("title")):
        raise ValueError("пустое описание")
    cap = (m.get("caption") or "").strip()
    if author and cap and len(cap.split()) <= 8:        # короткая подпись автора и есть название кадра
        info["title"] = cap[0].upper() + cap[1:]
    update(m["id"], info=info)
    return info


# ---------------- для людей и для агента ----------------
def orient(m):
    if not m.get("w") or not m.get("h"):
        return ""
    r = m["w"] / m["h"]
    return "вертикальное" if r < 0.8 else "горизонтальное" if r > 1.25 else "квадратное"


def credit(m):
    """Подпись для описания ролика: кадр из фотобанка — откуда и чей (своё фото — пусто)."""
    src = (m or {}).get("source") or {}
    if not src:
        return ""
    if src.get("site") == "Pixabay":
        return f"{src.get('author') or 'автор'} / Pixabay"
    return ", ".join(x for x in (src.get("author"), src.get("license"), src.get("site")) if x)


def short(m):
    kind = f"видео {m['dur']:.0f}с" if m["kind"] == "video" else "фото"
    title = m["info"].get("title") or m.get("caption") or "без описания"
    return f"#{m['id']} {kind}, {orient(m)} — {title}" + (f" (фотобанк: {m['source'].get('site')})" if m.get("source") else "")


def for_agent(m):
    i = m["info"] or {}
    objs = ", ".join(f"{o.get('name')}/{o.get('kk', '')} ({o.get('x')}, {o.get('y')})" for o in i.get("objects", [])[:5])
    kind = f"видео {m['dur']:.0f} с" if m["kind"] == "video" else "фото"
    line = f"#{m['id']} — {kind}, {orient(m)}: {i.get('what') or m.get('caption') or i.get('title', '')}"
    if not i:
        line += " (описания нет: Claude не смотрел кадр — опирайся на подпись автора, бери осторожно)"
    if objs:
        line += f" Предметы (x, y): {objs}."
    if i.get("place"):
        line += f" Место: {i['place']}."
    if i.get("quality") and i["quality"] != "ок":
        line += f" Качество: {i['quality']}."
    if i.get("faces"):
        line += " Есть крупные лица людей — лучше не на весь экран."
    if m.get("used"):
        line += f" Уже было в роликах: {', '.join('#' + str(p) for p in m['used'][:3])}."
    if m.get("source"):
        line += f" Кадр из фотобанка ({m['source'].get('site')}), не съёмка автора."
    return line


def catalog(ids=None, n=25, days=60):
    items = [get(i) for i in ids] if ids else recent(n, days)
    items = [m for m in items if m]
    return "\n".join(for_agent(m) for m in items)


def contact_sheet(items, path):
    """Миниатюры с номерами — чтобы выбрать кадр с телефона."""
    from PIL import Image, ImageDraw, ImageFont
    cols = 4
    cell = 260
    rows = (len(items) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * cell, rows * (cell + 10)), (16, 22, 58))
    try:
        font = ImageFont.truetype(os.path.join(C.ROOT, "assets", "fonts", "Nunito.ttf"), 34)
    except Exception:
        font = ImageFont.load_default()
    d = ImageDraw.Draw(sheet)
    for k, m in enumerate(items):
        x, y = (k % cols) * cell, (k // cols) * (cell + 10)
        try:
            t = Image.open(m["thumb"]).convert("RGB")
            t.thumbnail((cell - 12, cell - 12))
            sheet.paste(t, (x + (cell - t.width) // 2, y + (cell - t.height) // 2))
        except Exception:
            pass
        label = f"#{m['id']}" + (" ▶" if m["kind"] == "video" else "")
        d.rounded_rectangle([x + 8, y + 8, x + 24 + 22 * len(label), y + 54], radius=10, fill=(20, 24, 58))
        d.text((x + 16, y + 10), label, font=font, fill=(255, 201, 74))
    sheet.save(path, "JPEG", quality=88)
    return path


def media_files(ids):
    """id → путь и вид — для задания на сборку."""
    out = {}
    for i in ids:
        m = get(i)
        if m and m.get("path") and os.path.exists(m["path"]):
            out[str(m["id"])] = {"path": m["path"], "kind": m["kind"]}
    return out


def ids_in_script(script):
    """Все номера кадров, которые сценарий использует (фон сцены и открытки в конструкторе)."""
    ids = []
    for sc in (script or {}).get("scenes", []):
        md = sc.get("media")
        if isinstance(md, dict) and md.get("id") is not None:
            ids.append(md["id"])
        elif isinstance(md, (int, str)) and str(md).lstrip("#").isdigit():
            ids.append(md)
        for it in (sc.get("params") or {}).get("items", []) or []:
            if isinstance(it, dict) and it.get("media") is not None:
                ids.append(it["media"])
    out = []
    for i in ids:
        try:
            v = int(str(i).lstrip("#"))
        except ValueError:
            continue
        if v not in out:
            out.append(v)
    return out


# ---------------- музыка ----------------
def save_music(file_id, name, ext):
    safe = "".join(ch for ch in (name or "").lower() if ch.isalnum() or ch in "-_ ").strip().replace(" ", "_")[:40]
    safe = safe or f"music_{int(time.time())}"
    dst = os.path.join(MUSIC_DIR, safe + ext)
    tg_download(file_id, dst)
    return safe, dst


def music_list():
    import glob
    own = sorted(os.path.splitext(os.path.basename(f))[0]
                 for f in glob.glob(os.path.join(C.ROOT, "assets", "music", "*")) if f.lower().endswith(AUDIO_EXT))
    hers = sorted(os.path.splitext(os.path.basename(f))[0]
                  for f in glob.glob(os.path.join(MUSIC_DIR, "*")) if f.lower().endswith(AUDIO_EXT))
    return own, hers


def music_path(name):
    import glob
    for d in (os.path.join(C.ROOT, "assets", "music"), MUSIC_DIR):
        for f in glob.glob(os.path.join(d, "*")):
            if os.path.splitext(os.path.basename(f))[0].lower() == str(name).lower():
                return f
    return None
