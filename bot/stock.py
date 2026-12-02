"""Автокадры (шаг 8б): реальные фото и видео из бесплатных фотобанков — бот находит их сам.

Сценарист заказывает кадр, когда честной картинки нет среди своих предметов, значков и кадров автора:
  script["stock"] = [{"ref": "s1", "scene": 2, "query": "dried burdock burr close up", "what": "репей крупно",
                      "kind": "photo"|"video", "fallback": "icon:hook"}]
и ставит "stock:s1" туда, где нужен кадр (media сцены или элемент media в конструкторе).
resolve() ищет кандидатов, Claude смотрит раскадровку и выбирает честный кадр (или никакой), кадр ложится в
медиатеку с источником и лицензией, "stock:s1" → номер кадра. Не нашлось — запасной значок (fallback).

Источники: Pixabay (бесплатный ключ: /ключ pixabay …; фото и видео, подпись автора не обязательна) и
Wikimedia Commons (без ключа; берём только CC0, общественное достояние и CC BY — подпись автора бот сам добавит
в описание ролика, см. publish.package). CC BY-SA, NC и ND не берём: с ними нельзя спокойно менять кадр в ролике.
"""
import html
import io
import json
import logging
import os
import re
import subprocess
import tempfile
import uuid

import requests

from . import config as C, db

log = logging.getLogger(__name__)
UA = "GylymAlemiBot/1.0 (kids science channel; https://github.com/biggalymzhan-netizen/gylym-alemi-factory)"
MAX_REQ = 3                     # заказов на ролик
PER_SOURCE = 6                  # кандидатов на заказ
MAX_BYTES = 60 * 1024 * 1024    # больше — не качаем
REF_RE = re.compile(r"stock:([a-z0-9_-]{1,12})", re.I)


def enabled():
    return db.kv_get("stock_auto", True) is not False


def pixabay_key():
    return os.environ.get("PIXABAY_API_KEY", "").strip()


def save_key(name, value):
    """/ключ pixabay … → data/keys.json (не в git, не в базе и не в /копия) и сразу в окружение (маскировка)."""
    try:
        keys = json.load(open(C.KEYS_FILE, encoding="utf-8")) or {}
    except (OSError, ValueError):
        keys = {}
    if value:
        keys[name] = value
        os.environ[name] = value
    else:
        keys.pop(name, None)
        os.environ.pop(name, None)
    tmp = C.KEYS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(keys, f)
    os.chmod(tmp, 0o600)
    os.replace(tmp, C.KEYS_FILE)


# ---------------- лицензии ----------------
def license_ok(short):
    """CC0, общественное достояние и CC BY (любая версия) — да; SA, NC, ND и непонятное — нет."""
    s = re.sub(r"[\s_-]+", " ", str(short or "").lower()).strip()
    if not s:
        return False
    if s in ("cc0", "cc0 1.0", "pd", "public domain", "pdm", "pdm owner") or s.startswith(("public domain", "pd ")):
        return True
    words = set(re.split(r"[^a-z0-9.]+", s))
    if words & {"sa", "nc", "nd"} or "share" in s or "noncommercial" in s or "noderiv" in s:
        return False
    return s.startswith("cc by") or s.startswith("cc-by")


def _strip(htm):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", str(htm or "")))).strip()


# ---------------- поиск ----------------
def _get(url, params=None, timeout=30):
    r = requests.get(url, params=params, headers={"User-Agent": UA}, timeout=timeout)
    r.raise_for_status()
    return r.json()


def search_pixabay(query, kind="photo", n=PER_SOURCE * 2):
    key = pixabay_key()
    if not key:
        return []
    if kind == "video":
        data = _get("https://pixabay.com/api/videos/", {"key": key, "q": query[:100], "safesearch": "true",
                                                         "per_page": max(3, n)})
        out = []
        for h in data.get("hits") or []:
            v = h.get("videos") or {}
            best = next((v[k] for k in ("medium", "small", "large") if (v.get(k) or {}).get("url")
                         and 0 < (v[k].get("size") or 1) <= MAX_BYTES), None)
            if not best or float(h.get("duration") or 0) > 40:
                continue
            thumb = (v.get("tiny") or {}).get("thumbnail") or best.get("thumbnail") or ""
            out.append({"src": f"pixabay-v-{h.get('id')}", "site": "Pixabay", "kind": "video", "url": best["url"],
                        "thumb": thumb, "preview": (v.get("tiny") or {}).get("url") or best["url"],
                        "page": h.get("pageURL", ""), "author": h.get("user", ""), "license": "Pixabay License",
                        "title": h.get("tags", ""), "w": best.get("width"), "h": best.get("height")})
        return out[:n]
    data = _get("https://pixabay.com/api/", {"key": key, "q": query[:100], "image_type": "photo",
                                              "safesearch": "true", "per_page": max(3, n)})
    return [{"src": f"pixabay-{h.get('id')}", "site": "Pixabay", "kind": "photo",
             "url": h.get("largeImageURL") or h.get("webformatURL"), "thumb": h.get("webformatURL") or h.get("previewURL"),
             "page": h.get("pageURL", ""), "author": h.get("user", ""), "license": "Pixabay License",
             "title": h.get("tags", ""), "w": h.get("imageWidth"), "h": h.get("imageHeight")}
            for h in (data.get("hits") or []) if h.get("largeImageURL") or h.get("webformatURL")][:n]


def search_commons(query, n=PER_SOURCE * 2):
    """Wikimedia Commons: только фото и только разрешённые лицензии."""
    data = _get("https://commons.wikimedia.org/w/api.php", {
        "action": "query", "format": "json", "generator": "search", "gsrsearch": f"{query} filetype:bitmap",
        "gsrnamespace": 6, "gsrlimit": min(50, n * 3), "prop": "imageinfo", "iiprop": "url|size|mime|extmetadata",
        "iiurlwidth": 1600, "iiextmetadatafilter": "LicenseShortName|Artist|ObjectName|LicenseUrl"})
    pages = sorted(((data.get("query") or {}).get("pages") or {}).values(), key=lambda p: p.get("index", 0))
    out = []
    for p in pages:
        ii = (p.get("imageinfo") or [{}])[0]
        meta = ii.get("extmetadata") or {}
        lic = _strip((meta.get("LicenseShortName") or {}).get("value"))
        if ii.get("mime") not in ("image/jpeg", "image/png") or not license_ok(lic):
            continue
        full = ii.get("thumburl") or ii.get("url")
        if not full:
            continue
        thumb = re.sub(r"/\d+px-", "/400px-", full) if "/thumb/" in full else full
        out.append({"src": f"commons-{p.get('pageid')}", "site": "Wikimedia Commons", "kind": "photo", "url": full,
                    "thumb": thumb, "page": ii.get("descriptionurl", ""),
                    "author": _strip((meta.get("Artist") or {}).get("value"))[:80] or "автор не указан",
                    "license": lic, "title": _strip((meta.get("ObjectName") or {}).get("value")) or p.get("title", ""),
                    "w": ii.get("thumbwidth") or ii.get("width"), "h": ii.get("thumbheight") or ii.get("height")})
        if len(out) >= n:
            break
    return out


def candidates(req, avoid=()):
    """Кандидаты на заказ: Pixabay (если есть ключ), Wikimedia — если мало. Уже показанные (avoid) — мимо."""
    out, errors = [], []
    for name, fn in (("Pixabay", lambda: search_pixabay(req["query"], req.get("kind", "photo"))),
                     ("Wikimedia", lambda: search_commons(req["query"]))):
        if len(out) >= PER_SOURCE - 2:
            break
        try:
            out += [c for c in fn() if c["src"] not in avoid]
        except Exception as e:
            errors.append(f"{name}: {e}")
            log.warning("фотобанк %s («%s»): %s", name, req["query"], e)
        if req.get("kind") == "video" and out:
            break
    return out[:PER_SOURCE], errors


# ---------------- раскадровка для выбора ----------------
def _download(url, dst, limit=MAX_BYTES, timeout=120):
    with requests.get(url, stream=True, timeout=timeout, headers={"User-Agent": UA}) as r:
        r.raise_for_status()
        n = 0
        with open(dst, "wb") as f:
            for chunk in r.iter_content(1 << 16):
                n += len(chunk)
                if n > limit:
                    raise ValueError(f"файл больше {limit // 2**20} МБ")
                f.write(chunk)
    return dst


def _thumb(c, tmp):
    """Миниатюра кандидата (PIL Image) или None."""
    from PIL import Image
    try:
        if c.get("thumb"):
            p = _download(c["thumb"], os.path.join(tmp, uuid.uuid4().hex + ".jpg"), 8 * 2**20, 60)
            return Image.open(p).convert("RGB")
        if c["kind"] == "video":
            p = _download(c["preview"], os.path.join(tmp, uuid.uuid4().hex + ".mp4"), 25 * 2**20, 90)
            r = subprocess.run(["ffmpeg", "-v", "error", "-ss", "1", "-i", p, "-frames:v", "1", "-f", "image2pipe",
                                "-vcodec", "mjpeg", "-"], capture_output=True, timeout=60)
            if r.stdout:
                return Image.open(io.BytesIO(r.stdout)).convert("RGB")
    except Exception as e:
        log.warning("миниатюра %s: %s", c.get("src"), e)
    return None


def sheet(cands, tmp):
    """Раскадровка: кандидаты с номерами 1…N. → (jpeg base64, номера, которые удалось показать)."""
    import base64
    from PIL import Image, ImageDraw, ImageFont
    cell, cols = 300, 3
    shown = [(i, im) for i, im in ((i, _thumb(c, tmp)) for i, c in enumerate(cands, 1)) if im is not None]
    if not shown:
        return None, []
    rows = (len(shown) + cols - 1) // cols
    sh = Image.new("RGB", (cols * cell, rows * cell), (16, 22, 58))
    try:
        font = ImageFont.truetype(os.path.join(C.ROOT, "assets", "fonts", "Nunito.ttf"), 40)
    except Exception:
        font = ImageFont.load_default()
    d = ImageDraw.Draw(sh)
    for k, (i, im) in enumerate(shown):
        im.thumbnail((cell - 10, cell - 10))
        x, y = (k % cols) * cell, (k // cols) * cell
        sh.paste(im, (x + (cell - im.width) // 2, y + (cell - im.height) // 2))
        label = str(i) + (" ▶" if cands[i - 1]["kind"] == "video" else "")
        d.rounded_rectangle([x + 6, y + 6, x + 30 + 26 * len(label), y + 58], radius=10, fill=(20, 24, 58))
        d.text((x + 16, y + 8), label, font=font, fill=(255, 201, 74))
    buf = io.BytesIO()
    sh.save(buf, "JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode(), [i for i, _ in shown]


PICK_SYSTEM = """Ты подбираешь реальные кадры из бесплатных фотобанков для детского научного YouTube Shorts-канала
«Ғылым әлемі» (дети 8–12 лет). Для каждого заказа дана раскадровка кандидатов с номерами.
Выбери номер кадра, который ЧЕСТНО и ясно показывает именно то, что нужно (не похожий предмет, не рисунок вместо
фото, если нужно фото). 0 — если честного кадра нет: лучше значок, чем неправда.
Нельзя: крупные лица людей, логотипы и бренды, надписи крупно, водяные знаки, страшное, кровь, неприличное.
Лучше: предмет крупно и резко, понятно ребёнку с первой секунды, вертикальный или квадратный кадр."""

PICK_SCHEMA = {"type": "object", "properties": {"picks": {"type": "array", "items": {
    "type": "object", "properties": {"ref": {"type": "string"}, "pick": {"type": "integer"},
                                     "why": {"type": "string"}},
    "required": ["ref", "pick", "why"]}}}, "required": ["picks"]}


def choose(jobs):
    """jobs: [(req, cands, sheet_b64, shown)] → {ref: (номер кандидата 1…N или 0, почему)}. Один запрос к Claude."""
    from . import agent
    content = []
    for req, cands, b64, shown in jobs:
        content.append({"type": "text", "text": f"Заказ {req['ref']} (сцена {req['scene']}): нужно — {req['what']} "
                                                f"(поиск: {req['query']}). Кандидаты: {', '.join(map(str, shown))}."})
        content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": b64}})
    content.append({"type": "text", "text": "Для каждого заказа — номер кадра или 0 и коротко почему (по-русски)."})
    ans = agent.call_claude_json([{"role": "user", "content": content}], system=PICK_SYSTEM, max_tokens=4000,
                                 schema=PICK_SCHEMA, what="подбор кадров")
    out = {}
    for p in (ans.get("picks") if isinstance(ans, dict) else None) or []:
        try:
            out[str(p.get("ref"))] = (int(p.get("pick") or 0), str(p.get("why") or ""))
        except (TypeError, ValueError):
            continue
    return out


# ---------------- главное: заказы сценария → кадры медиатеки ----------------
def requests_of(script):
    """Заказы сценария (не больше MAX_REQ, с понятным ref)."""
    out, seen = [], set()
    for r in (script or {}).get("stock") or []:
        if not isinstance(r, dict):
            continue
        ref = re.sub(r"[^a-z0-9_-]", "", str(r.get("ref", "")).lower())[:12]
        q = str(r.get("query") or "").strip()
        if not ref or ref in seen or not q:
            continue
        seen.add(ref)
        try:
            scene = int(r.get("scene") or 0)
        except (TypeError, ValueError):
            scene = 0
        out.append({"ref": ref, "scene": scene, "query": q[:100], "what": str(r.get("what") or q)[:120],
                    "kind": "video" if str(r.get("kind")) == "video" else "photo",
                    "fallback": str(r.get("fallback") or "question")})
        if len(out) >= MAX_REQ:
            break
    return out


def refs_in(script):
    return {m.group(1).lower() for m in REF_RE.finditer(json.dumps((script or {}).get("scenes") or [],
                                                                   ensure_ascii=False))}


def _fetch_to_media(c, req, pid):
    from . import media
    ext = ".mp4" if c["kind"] == "video" else (".png" if c["url"].lower().split("?")[0].endswith(".png") else ".jpg")
    tmp = os.path.join(media.MEDIA_DIR, f"tmp_{uuid.uuid4().hex}{ext}")
    _download(c["url"], tmp)
    src = {k: c.get(k) for k in ("site", "author", "license", "page", "src", "title")}
    src.update(query=req["query"], pid=pid)
    m = media.store(tmp, c["kind"], ext, caption=req["what"], source=src)
    try:
        media.describe(m)                      # что и где в кадре — сценаристу для меток и фокуса
    except Exception as e:
        log.warning("описание кадра #%s из фотобанка: %s", m["id"], e)
    return m


def _replace(script, ref, mid, fallback):
    """stock:<ref> → номер кадра; кадра нет — элемент становится значком fallback, фон сцены убираем."""
    from . import agent
    tag = f"stock:{ref}"
    fb = fallback if agent.obj_ok(fallback) else "question"
    for sc in script.get("scenes") or []:
        md = sc.get("media")
        if isinstance(md, dict) and str(md.get("id", "")).lower() == tag:
            if mid:
                md["id"] = mid
            else:
                sc.pop("media", None)
        for it in (sc.get("params") or {}).get("items") or []:
            if isinstance(it, dict) and str(it.get("media", "")).lower() == tag:
                if mid:
                    it["media"] = mid
                else:
                    it.pop("media", None)
                    it["obj"] = fb
                    it.setdefault("size", "big")


def resolve(script, pid=None, search=True):
    """Заказы сценария → кадры медиатеки. Меняет script на месте. Возвращает отчёт:
    [{"ref", "scene", "what", "mid"|None, "site", "why"}]. Никогда не оставляет stock:<ref> в сценарии."""
    reqs = requests_of(script)
    used = refs_in(script)
    reqs = [r for r in reqs if r["ref"] in used]
    report = []
    if reqs and search and enabled():
        prev = set(db.kv_get(f"stock_seen_{pid}", []) or []) if pid else set()   # показанные на прошлых правках
        seen = set(prev)
        jobs, errs = [], {}
        with tempfile.TemporaryDirectory() as tmp:
            for r in reqs:
                cands, e = candidates(r, prev)
                errs[r["ref"]] = e
                seen.update(c["src"] for c in cands)
                b64, shown = sheet(cands, tmp) if cands else (None, [])
                if b64:
                    jobs.append((r, cands, b64, shown))
            picks = {}
            if jobs:
                try:
                    picks = choose(jobs)
                except Exception as e:
                    log.warning("подбор кадров: %s", e)
                    errs.update({r["ref"]: [f"Claude не выбрал: {e}"] for r, *_ in jobs})
            by_ref = {r["ref"]: (cands, shown) for r, cands, _, shown in jobs}
            for r in reqs:
                n, why = picks.get(r["ref"], (0, ""))
                cands, shown = by_ref.get(r["ref"], ([], []))
                mid, site = None, ""
                if n in shown:
                    c = cands[n - 1]
                    try:
                        m = _fetch_to_media(c, r, pid)
                        mid, site = m["id"], c["site"]
                    except Exception as e:
                        log.warning("кадр %s из %s: %s", c["src"], c["site"], e)
                        why = f"не скачался: {e}"
                elif not cands:
                    why = "; ".join(errs.get(r["ref"]) or []) or "в фотобанках ничего не нашлось"
                elif not why:
                    why = "честного кадра среди найденных нет"
                report.append({"ref": r["ref"], "scene": r["scene"], "what": r["what"], "mid": mid, "site": site,
                               "why": why, "fallback": r["fallback"]})
        if pid:
            db.kv_set(f"stock_seen_{pid}", sorted(seen)[-200:])
    elif reqs:
        why = "автокадры выключены (/автокадры)" if search and not enabled() else "без поиска"
        report = [{"ref": r["ref"], "scene": r["scene"], "what": r["what"], "mid": None, "site": "", "why": why,
                   "fallback": r["fallback"]} for r in reqs]
    fb = {r["ref"]: r["fallback"] for r in requests_of(script)}
    done = {x["ref"]: x["mid"] for x in report}
    for ref in used:                           # и заказы без описания в stock — тоже не оставляем
        _replace(script, ref, done.get(ref), fb.get(ref, "question"))
    script.pop("stock", None)
    return report


def report_text(pid, report):
    if not report:
        return ""
    lines = [f"🖼 #{pid}: кадры из фотобанков"]
    for x in report:
        sc = f"сцена {x['scene']}" if x["scene"] else x["ref"]
        if x["mid"]:
            lines.append(f"• {sc} — #{x['mid']} {x['what']} ({x['site']})")
        else:
            fb = str(x.get("fallback") or "значок").replace("icon:", "")
            lines.append(f"• {sc} — {x['what']}: не взяла ({x['why'][:120]}), вместо кадра — {fb}")
    lines.append("Не тот кадр — ответь на превью: «сцена 2 — другой кадр» или «сцена 2 — без фото».")
    return "\n".join(lines)
