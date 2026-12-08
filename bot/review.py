"""Контролёр видео: автоматическая проверка превью и готовых роликов.

1) Технические проверки (без ИИ, бесплатно): статичные куски, белые/пустые экраны, длина, громкость.
2) Взгляд «режиссёра»: раскадровка (кадр в секунду) + сценарий → Claude смотрит картинку и
   возвращает замечания со ссылкой на сцену и готовой формулировкой правки.
"""
import base64
import logging
import json
import re
import os
import subprocess
import tempfile

import numpy as np

from . import agent

W, H = 90, 160           # маленькие кадры для подсчётов


def _frames(video, fps=4):
    raw = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", video, "-vf", f"fps={fps},scale={W}:{H},format=gray",
                          "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(-1, H, W).astype(np.float32)


def duration(video):
    out = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                   "-of", "csv=p=0", video]).decode().strip()
    return float(out or 0)


def scene_starts(job):
    """Секунда начала каждой сцены: настоящая — из timing.json завода (job["_starts"]); если её нет —
    по длительностям из задания + ~0.35 с на переход (с дрейфом до 1–3 с к концу ролика)."""
    real = (job or {}).get("_starts")
    if isinstance(real, list) and len(real) == len(job.get("scenes", [])) and real:
        return [float(x) for x in real]
    t, out = 0.0, []
    for sc in job.get("scenes", []):
        out.append(t)
        t += float(sc.get("dur", 3)) + 0.35
    return out


def scene_at(starts, sec):
    n = 0
    for i, st in enumerate(starts):
        if sec >= st:
            n = i
    return n + 1


def footage_mask(job, n, fps):
    """Кадры, где на весь экран реальное фото/видео: там «светло» и «медленно» — это нормально."""
    m = np.zeros(n, dtype=bool)
    scenes = (job or {}).get("scenes", [])
    starts = scene_starts(job or {})
    for i, sc in enumerate(scenes):
        if sc.get("media"):
            a = int(starts[i] * fps)
            b = int((starts[i + 1] if i + 1 < len(starts) else starts[i] + float(sc.get("dur", 3)) + 0.5) * fps)
            m[max(0, a):max(0, min(n, b + fps))] = True
    return m


def tech_checks(video, job=None, fps=4):
    """Список замечаний [(сцена|None, текст)]."""
    issues = []
    f = _frames(video, fps)
    starts = scene_starts(job or {})
    real = footage_mask(job, len(f), fps)
    if len(f) < 2:
        return [(None, "Видео пустое или не читается.")]
    # верхние 2/3 кадра — зона картинки (без субтитров)
    pic = f[:, : int(H * 0.68), :]
    diff = np.abs(np.diff(pic, axis=0)).mean(axis=(1, 2))
    # покачивание и мерцание звёзд дают ~0.5–1.9; живые объекты/анимация — от ~2.5
    per_sec = np.array([diff[i:i + fps].mean() for i in range(0, len(diff), fps)])
    still = np.repeat(per_sec < 2.0, fps)[: len(diff)] & ~real[1:len(diff) + 1]
    run = 0
    for i, s in enumerate(list(still) + [False]):
        if s:
            run += 1
        else:
            if run / fps >= 4.0:
                a, b = (i - run) / fps, i / fps
                issues.append((scene_at(starts, a), f"картинка почти не двигается {a:.0f}–{b:.0f} с ({b - a:.0f} с)"))
            run = 0
    bright = f.mean(axis=(1, 2))
    hot = np.where((bright > 170) & ~real)[0]
    if len(hot) / fps >= 0.3:
        issues.append((scene_at(starts, hot[0] / fps),
                       f"почти белый экран ≈{len(hot) / fps:.1f} с (с {hot[0] / fps:.0f}-й секунды) — режет глаз"))
    dark_empty = np.where((pic.std(axis=(1, 2)) < 6) & ~real)[0]
    if len(dark_empty) / fps >= 2.0:          # короткие пустые моменты — это переходы
        issues.append((scene_at(starts, dark_empty[0] / fps),
                       f"пустой кадр ≈{len(dark_empty) / fps:.1f} с (с {dark_empty[0] / fps:.0f}-й секунды)"))
    d = duration(video)
    if d > 59:
        issues.append((None, f"длина {d:.0f} с — больше 59 с, YouTube не засчитает как Shorts"))
    elif d < 15:
        issues.append((None, f"длина всего {d:.0f} с — маловато для объяснения"))
    return issues


def loudness(path):
    """(средняя, пиковая) громкость в дБ или (None, None)."""
    r = subprocess.run(["ffmpeg", "-hide_banner", "-i", path, "-af", "volumedetect", "-f", "null", "-"],
                       capture_output=True, text=True)
    mean = peak = None
    for line in r.stderr.splitlines():
        if "mean_volume" in line:
            mean = float(line.split(":")[1].split()[0])
        if "max_volume" in line:
            peak = float(line.split(":")[1].split()[0])
    return mean, peak


def voice_take_check(path):
    """Короткая проверка дубля сразу после записи. Возвращает текст замечания или ''."""
    mean, peak = loudness(path)
    if mean is None:
        return ""
    if mean < -38:
        return "тихо — говори ближе к телефону"
    if peak is not None and peak > -0.3:
        return "перегруз (хрипит) — чуть дальше от телефона"
    return ""


def contact_sheet(video, out_png, fps=1, cols=8, width=270):
    n = max(1, int(duration(video) * fps))
    rows = (n + cols - 1) // cols
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", video, "-vf",
                    f"fps={fps},scale={width}:-1,drawtext=text='%{{eif\\:t\\:d}}':x=8:y=8:fontsize=22:"
                    f"fontcolor=white:box=1:boxcolor=black@0.6,tile={cols}x{rows}",
                    "-frames:v", "1", *(["-q:v", "4"] if out_png.endswith(".jpg") else []), out_png], check=True)
    return out_png


MAX_IMAGE = 4_500_000    # Claude принимает картинку до 10 МБ (после base64 — в 1,33 раза больше); берём с запасом


def sheet_for_ai(video, tmp):
    """Раскадровка для Claude в JPEG: с реальными фото PNG выходил больше 10 МБ, и контролёр не мог посмотреть ролик."""
    for width, q in ((270, "4"), (270, "8"), (200, "10")):
        path = os.path.join(tmp, f"sheet_{width}_{q}.jpg")
        n = max(1, int(duration(video)))
        rows = (n + 7) // 8
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", video, "-vf",
                        f"fps=1,scale={width}:-1,drawtext=text='%{{eif\\:t\\:d}}':x=8:y=8:fontsize=22:"
                        f"fontcolor=white:box=1:boxcolor=black@0.6,tile=8x{rows}",
                        "-frames:v", "1", "-q:v", q, path], check=True)
        if os.path.getsize(path) <= MAX_IMAGE:
            return path
    return path


def _review_system():
    """Правила для контролёра. Возможности завода берём прямо из инструкции сценариста —
    чтобы контролёр не придумывал несуществующие настройки."""
    caps = agent.CAPS
    return """Ты — опытный и доброжелательный режиссёр детского научного YouTube Shorts-канала «Ғылым әлемі»
(казахский язык, дети 8–12 лет). Тебе дают раскадровку (кадр в секунду, номер секунды в углу), сценарий и технические замеры.
Задача: найти то, что РЕАЛЬНО мешает ребёнку понять идею, — а не довести ролик до идеала. Хороший детский Shorts ≠ идеальный.

Уровни замечаний:
- "важно": картинка противоречит словам; ключевой предмет, о котором говорят, не показан; объект или подпись
  закрывает Зерека или субтитры; картинка стоит без движения дольше 5 секунд.
- "мелочь": всё остальное (размеры, оттенки, вкус). Мелочей — не больше 2, можно 0.
Не отмечай: кадр на стыке сцен (переход), первую секунду сцены, длину субтитров (их режет завод сам).
Реальные фото и видео автора (сцены с media) — это живые съёмки: не требуй их перерисовать, не ругай за их
яркость, обычный вид или медленное движение. Важно только, если кадр не про то, о чём фраза, или что-то закрывает главное.
Если важных замечаний нет — verdict "ok".

Предлагай правки ТОЛЬКО через то, что есть у завода (ниже). Почти всё можно сделать конструктором scene:
какие элементы, где (pos), какого размера, на каком слове появиться или что сделать (actions), значки icon:<слово>.
Пиши fix конкретно: «сцена 3: в scene сделать облако huge с contains drop и действие magnify на слове «тамшы»».
Если нужного нет даже в конструкторе — так и напиши в problem, а fix оставь пустым.
Если в технических замерах есть «завод не понял» — это важно: предложи, как сказать то же доступными средствами.

""" + caps + """
""" + agent.author_rules().replace("соблюдай всегда", "нарушение правила — замечание уровня «важно»") + """
Ответ — ТОЛЬКО валидный JSON без markdown. Внутри текста не используй двойные кавычки, для цитат — «ёлочки».
{"verdict": "ok" или "fix", "summary": "1 предложение по-русски",
 "issues": [{"scene": номер, "level": "важно" или "мелочь", "problem": "коротко по-русски", "fix": "правка сценария по-русски"}]}
Максимум 3 важных замечания."""


def ai_review(video, script, tech, focus=None, starts=None):
    with tempfile.TemporaryDirectory() as tmp:
        img = sheet_for_ai(video, tmp)
        b64 = base64.b64encode(open(img, "rb").read()).decode()
    n = len(script["scenes"])
    span = (lambda i: f" ({starts[i]:.0f}–{starts[i + 1] if i + 1 < n else duration(video):.0f} с)"
            if starts and len(starts) == n else "")
    scenes = "\n".join(f"{i + 1}.{span(i)} [{sc['template']}] {json.dumps(sc.get('params', {}), ensure_ascii=False)} "
                       f"— «{sc['voice']}»" for i, sc in enumerate(script["scenes"]))
    tech_txt = "\n".join(f"- сцена {s}: {t}" if s else f"- {t}" for s, t in tech) or "нет"
    content = [
        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": b64}},
        {"type": "text", "text": f"Сценарий «{script.get('title', '')}»:\n{scenes}\n\nТехнические замечания:\n{tech_txt}"
         + (f"\n\nАвтопилот только что исправил сцены {', '.join(map(str, focus))}: проверь их внимательно; "
            "остальные уже проверены — там отмечай только грубое (важно)." if focus else "")},
    ]
    msgs = [{"role": "user", "content": content}]
    # ответ — JSON строго по схеме (structured outputs); повторы при сбоях и обрыве — в agent
    raw = agent.call_claude_json(msgs, system=_review_system(), max_tokens=8000, schema=REVIEW_SCHEMA, what="контролёр",
                                 cache=True)
    return _normalize(raw)


REVIEW_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["ok", "fix"]},
        "summary": {"type": "string"},
        "issues": {"type": "array", "items": {"type": "object", "properties": {
            "scene": {"type": "integer", "description": "номер сцены; 0 — про весь ролик"}, "level": {"type": "string", "enum": ["важно", "мелочь"]},
            "problem": {"type": "string"}, "fix": {"type": "string"}},
            "required": ["scene", "level", "problem", "fix"]}},
    },
    "required": ["verdict", "summary", "issues"],
}


def _normalize(raw):
    """Приводим ответ ИИ к виду {verdict, summary, issues}. Терпим обёртки и мелкие отличия."""
    shape = type(raw).__name__
    for _ in range(3):                      # {"answer": {...}} / {"json": "{...}"} / строка с JSON
        if isinstance(raw, str):
            raw = agent.loose_json(raw)
        elif isinstance(raw, dict) and "verdict" not in raw and "issues" not in raw and len(raw) == 1:
            raw = next(iter(raw.values()))
        else:
            break
    if not isinstance(raw, dict):
        raise ValueError(f"ответ не по форме: {shape}")
    issues = raw.get("issues") or raw.get("замечания") or []
    if isinstance(issues, str):
        issues = agent.loose_json("{\"x\": " + issues + "}")["x"] if issues.strip().startswith("[") else []
    out = []
    for i in issues if isinstance(issues, list) else []:
        if not isinstance(i, dict):
            continue
        try:
            sc = int(str(i.get("scene", "")).strip() or 0) or None
        except ValueError:
            sc = None
        lvl = str(i.get("level", "важно")).lower()
        out.append({"scene": sc, "level": "мелочь" if "мел" in lvl or "minor" in lvl else "важно",
                    "problem": str(i.get("problem", "")), "fix": str(i.get("fix", "") or "")})
    v = str(raw.get("verdict", "")).lower()
    if v not in ("ok", "fix"):
        if not raw.get("issues") and "verdict" not in raw and "summary" not in raw:
            raise ValueError("ответ не по форме: ключи " + ", ".join(list(raw)[:5]))
        v = "fix" if any(i["level"] == "важно" for i in out) else "ok"
    return {"verdict": v, "summary": str(raw.get("summary", "")), "issues": out}


def _parse_json(text):
    a, b = text.find("{"), text.rfind("}")
    if a < 0 or b <= a:
        raise ValueError("нет JSON в ответе")
    raw = text[a:b + 1]
    try:
        return json.loads(raw)
    except json.JSONDecodeError as e:
        raise ValueError(f"{e.msg}, символ {e.pos}") from None


def review(video, script, job=None, use_ai=True, warnings=None, focus=None):
    """Полная проверка. Возвращает dict: verdict, summary, issues[{scene, problem, fix}].
    warnings — что завод не понял при сборке (из warnings.json)."""
    tech = tech_checks(video, job)
    for w in warnings or []:
        m = re.match(r"сцена (\d+)", w)
        tech.append((int(m.group(1)) if m else None, "завод не понял: " + w))
    res = {"verdict": "ok", "summary": "", "issues": []}
    if use_ai:
        try:
            real = (job or {}).get("_starts")
            res = ai_review(video, script, tech, focus, starts=real if isinstance(real, list) else None)
        except Exception as e:
            logging.getLogger("review").warning("ai_review: %s", e)
            res = {"verdict": "fix" if tech else "ok", "summary": "", "issues": [], "ai_failed": str(e)[:150]}
    # технические замечания всегда показываем, даже если ИИ их не упомянул.
    # Длина ролика зависит от текста, а не от анимации, — это «мелочь» (автопилот её не исправит).
    have = {(i.get("scene"), i.get("problem")) for i in res.get("issues", [])}
    for s, t in tech:
        if (s, t) not in have:
            lvl = "мелочь" if t.startswith("длина") or short_still(t) else "важно"
            res.setdefault("issues", []).append({"scene": s, "problem": t, "fix": "", "level": lvl})
    for i in res.get("issues", []):           # ИИ тоже мог отметить длину важной
        if str(i.get("problem", "")).startswith("длина"):
            i["level"] = "мелочь"
    if any(i.get("level", "важно") == "важно" for i in res.get("issues", [])):
        res["verdict"] = "fix"
    return res


def important(res):
    return [i for i in res.get("issues", []) if i.get("level", "важно") == "важно"]


TECH = ("картинка почти не двигается", "почти белый экран", "пустой кадр", "завод не понял")


def is_tech(issue):
    """Техническое замечание (замер без ИИ) — у него нет готовой правки, но агент может его исправить."""
    return str(issue.get("problem", "")).startswith(TECH)


def short_still(text):
    """«Почти не двигается» короче 6 с — мелочь (аудит 08, шаг 5: 4–5 с статики гоняли автопилот впустую)."""
    m = re.search(r"почти не двигается .*\((\d+) с\)", str(text))
    return bool(m) and int(m.group(1)) < 6


def fixable(res):
    """Есть ли что исправлять автопилоту: важное с готовой правкой или технический замер.
    Важное без правки («нельзя сделать даже конструктором») — решает автор, автопилот не гоняем."""
    return any(i.get("fix") or is_tech(i) for i in important(res or {}))


def format_review(pid, res, kind, round_no=1):
    head = "👀 превью" if kind == "preview" else "🎬 видео"
    imp = important(res)
    minor = [i for i in res.get("issues", []) if i not in imp]
    if not imp and res.get("ai_failed"):
        # без взгляда ИИ галочку не ставим: проверены только техника (движение, белый экран, длина)
        t = (f"🔍 Контролёр: {head} #{pid} — ⚠️ ИИ не смог посмотреть ролик ({res['ai_failed']}).\n"
             "Технически всё в порядке (картинка движется, нет белых и пустых экранов). "
             "Совпадает ли картинка со словами — посмотри сама.")
    elif not imp:
        t = f"🔍 Контролёр: {head} #{pid} — ✅ можно одобрять. {res.get('summary', '')}".strip()
    if not imp:
        if minor:
            t += "\nМелочи (по желанию):\n" + "\n".join(
                f"• {('сцена ' + str(i['scene']) + ': ') if i.get('scene') else ''}{i.get('problem')}" for i in minor)
        return t
    lines = [f"🔍 Контролёр: {head} #{pid}, проверка №{round_no}. {res.get('summary', '')}".strip()]
    for it in imp[:4]:
        sc = f"сцена {it['scene']}: " if it.get("scene") else ""
        lines.append(f"• {sc}{it.get('problem', '')}" + (f"\n   → {it['fix']}" if it.get("fix") else ""))
    if minor:
        lines.append(f"(+ мелочей: {len(minor)} — не обязательно)")
    if res.get("ai_failed"):
        lines.append(f"⚠️ ИИ не смог посмотреть ролик ({res['ai_failed']}) — выше только технические замечания.")
    return "\n".join(lines)


def short_list(res):
    """Важные замечания без дублей: «завод не понял» по сцене убираем, если по ней уже есть замечание ИИ."""
    imp = important(res)
    ai_scenes = {i.get("scene") for i in imp if not str(i.get("problem", "")).startswith("завод не понял")}
    out, seen = [], set()
    for i in imp:
        pr = str(i.get("problem", "")).strip()
        if pr.startswith("завод не понял") and i.get("scene") in ai_scenes:
            continue
        key = (i.get("scene"), pr)
        if pr and key not in seen:
            seen.add(key)
            out.append(i)
    return out


def fix_request(res):
    """Текст правки для агента из замечаний контролёра."""
    parts = []
    for it in important(res):
        sc = f"Сцена {it['scene']}: " if it.get("scene") else ""
        parts.append(sc + (it.get("fix") or it.get("problem", "")))
    return "Исправь по замечаниям контролёра: " + " ".join(parts)
