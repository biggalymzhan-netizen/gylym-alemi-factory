"""Сборник по уроку (шаг 11): длинное видео 16:9 из готовых Shorts урока + новые фразы голосом.

Порядок выпуска (scenes сценария сборника — только связки, их Гала записывает голосом, как обычный ролик):
  вступление → [связка «Келесі сұрақ!» → Shorts] × N → итог (2 сцены) → викторина (вопрос → «Ойлан!» → ответ) × 2 → финал
Связки собирает завод (как превью, 540×960), Shorts — уже готовые файлы. Каждый кусок ставится в центр кадра 16:9
(608×1080) с оформлением по бокам (цвета канала, урок, номер вопроса), всё склеивается, таймкоды — в описание.
"""
import json
import os
import random
import subprocess

from . import config as C

W, H, CW = 1920, 1080, 608          # кадр 16:9 и ширина вертикального видео в центре
X0 = (W - CW) // 2
BG_TOP, BG_BOTTOM = (10, 15, 44), (28, 43, 107)
SUN, WHITE, GLOW = (255, 201, 74), (255, 255, 255), (111, 211, 255)
QUIZ = 2                            # вопросов викторины
SUMMARY = 2                         # сцен итога


def expected(n_shorts):
    """Сколько фраз (сцен) в сценарии сборника из n Shorts."""
    return 1 + n_shorts + SUMMARY + 2 * QUIZ + 1


def plan(n_shorts):
    """Куски выпуска: [("glue", [индексы сцен], подпись) | ("short", i, подпись) | ("pause", None, подпись)].
    Подписи — для боковой панели и таймкодов."""
    out = [("glue", [0], "Кіріспе")]
    for i in range(n_shorts):
        out.append(("glue", [1 + i], f"{i + 1}-сұрақ"))
        out.append(("short", i, f"{i + 1}-сұрақ"))
    s0 = 1 + n_shorts
    out.append(("glue", list(range(s0, s0 + SUMMARY)), "Қорытынды"))
    q0 = s0 + SUMMARY
    for k in range(QUIZ):
        out.append(("glue", [q0 + 2 * k], "Викторина"))
        out.append(("pause", None, "Викторина"))
        out.append(("glue", [q0 + 2 * k + 1], "Викторина"))
    out.append(("glue", [q0 + 2 * QUIZ], "Келесі сабақ"))
    return out


PAUSE_SCENE = {"template": "fact", "sub": "Ойлан!", "dur": 4,
               "params": {"exclaim": "Ойлан!", "text": "3… 2… 1…", "emotion": "thinking"}}


# ---------------- боковые панели ----------------
def _font(size):
    from PIL import ImageFont
    try:
        return ImageFont.truetype(os.path.join(C.ROOT, "assets", "fonts", "Nunito.ttf"), size)
    except Exception:
        return ImageFont.load_default()


def _wrap(d, text, font, width):
    words, lines, cur = str(text).split(), [], ""
    for w in words:
        t = (cur + " " + w).strip()
        if d.textlength(t, font=font) <= width or not cur:
            cur = t
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def panel(path, label, lesson_title, part, question="", seed=1):
    """Фон 1920×1080: градиент канала, звёзды; слева — канал и урок, справа — что сейчас (вопрос, итог, викторина)."""
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (W, H))
    d = ImageDraw.Draw(im)
    for y in range(H):
        k = y / (H - 1)
        d.line([(0, y), (W, y)], fill=tuple(int(a + (b - a) * k) for a, b in zip(BG_TOP, BG_BOTTOM)))
    rnd = random.Random(seed)
    for _ in range(140):
        x, y = rnd.randrange(W), rnd.randrange(H)
        if X0 - 10 < x < X0 + CW + 10 or (y < 520 and x > 50):     # не под видео и не под надписями
            continue
        r = rnd.choice((1, 1, 2, 2, 3))
        c = rnd.randrange(150, 255)
        d.ellipse([x - r, y - r, x + r, y + r], fill=(c, c, min(255, c + 30)))
    d.rectangle([X0 - 6, 0, X0 + CW + 5, H], fill=(6, 9, 28))
    side = X0 - 120
    f_big, f_mid, f_small = _font(64), _font(46), _font(38)
    d.text((70, 90), "Ғылым әлемі", font=f_big, fill=SUN)
    y = 200
    for line in _wrap(d, label, f_small, side):
        d.text((70, y), line, font=f_small, fill=GLOW)
        y += 50
    y += 20
    for line in _wrap(d, f"«{lesson_title}»", f_mid, side)[:5]:
        d.text((70, y), line, font=f_mid, fill=WHITE)
        y += 60
    rx = X0 + CW + 70
    d.text((rx, 90), part, font=f_big, fill=SUN)
    y = 200
    for line in _wrap(d, question, f_mid, W - rx - 60)[:8]:
        d.text((rx, y), line, font=f_mid, fill=WHITE)
        y += 62
    im.save(path, "PNG")
    return path


# ---------------- склейка ----------------
def has_audio(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index",
                        "-of", "csv=p=0", path], capture_output=True, text=True, timeout=60)
    return bool((r.stdout or "").strip())


def duration(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                       capture_output=True, text=True, timeout=60)
    try:
        return float((r.stdout or "0").strip() or 0)
    except ValueError:
        return 0.0


def to_16x9(src, bg_png, dst, timeout=1800):
    """Вертикальный кусок → 1920×1080, 30 кадров/с, звук AAC 48 кГц стерео (тишина, если звука нет)."""
    audio = has_audio(src)
    cmd = ["ffmpeg", "-v", "error", "-y", "-loop", "1", "-framerate", "30", "-i", bg_png, "-i", src]
    if not audio:
        cmd += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
    vf = (f"[1:v]scale={CW}:{H}:force_original_aspect_ratio=decrease,pad={CW}:{H}:(ow-iw)/2:(oh-ih)/2:color=0x06091C,"
          f"setsar=1,fps=30[v];[0:v][v]overlay={X0}:0:shortest=1,format=yuv420p[out]")
    cmd += ["-filter_complex", vf, "-map", "[out]", "-map", "1:a" if audio else "2:a",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-r", "30",
            "-c:a", "aac", "-ar", "48000", "-ac", "2", "-b:a", "160k", "-shortest", "-movflags", "+faststart", dst]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0 or not os.path.exists(dst):
        raise RuntimeError("ffmpeg (16:9): " + (r.stderr or "")[-300:])
    return dst


def concat(parts, dst, work):
    lst = os.path.join(work, "parts.txt")
    with open(lst, "w", encoding="utf-8") as f:
        for p in parts:
            f.write("file '" + p.replace("'", "'\\''") + "'\n")
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy",
                        "-movflags", "+faststart", dst], capture_output=True, text=True, timeout=1800)
    if r.returncode != 0 or not os.path.exists(dst):
        raise RuntimeError("ffmpeg (склейка): " + (r.stderr or "")[-300:])
    return dst


def ts(sec):
    sec = int(sec)
    return f"{sec // 60}:{sec % 60:02d}"


def timecodes(marks):
    """[(секунда, подпись)] → строки таймкодов YouTube (первый — 0:00, без повторов подписи подряд)."""
    out, last = [], None
    for t, name in marks:
        if name != last:
            out.append(f"{ts(t)} {name}")
            last = name
    return "\n".join(out)


def save_meta(pid, meta):
    from . import db
    db.kv_set(f"comp_{pid}", meta)


def meta(pid):
    from . import db
    return db.kv_get(f"comp_{pid}") if pid else None


def describe_shorts(shorts):
    """Текст про Shorts урока для сценариста сборника."""
    lines = []
    for i, p in enumerate(shorts, 1):
        s = p["script"] or {}
        lines.append(f"{i}. «{s.get('title') or p['topic']}»: " + " ".join(sc.get("voice", "") for sc in s.get("scenes", [])))
    return "\n".join(lines)


def job_scenes(script, voices, idx):
    out = []
    for i in idx:
        sc = script["scenes"][i]
        v = voices[i] if i < len(voices) else None
        d = {"template": sc["template"], "sub": sc["voice"], "params": sc.get("params", {}),
             "audio_file_id": (v or {}).get("file_id", "")}
        for k in ("transition", "media"):
            if sc.get(k):
                d[k] = sc[k]
        out.append(d)
    return out


def dump(obj, path):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    return path
