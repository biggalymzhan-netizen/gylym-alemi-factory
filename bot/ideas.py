"""Идеи: проверка конкурентов на YouTube и мелкие задачи через Gemini (как в старом боте)."""
import datetime
import logging
import requests
from . import config as C

SEASONAL = {
    1: "зима, снег, лёд, каникулы", 2: "зима заканчивается, первые признаки весны",
    3: "весна, таяние снега, пробуждение природы", 4: "весна, растения, посадка, дождь",
    5: "весна-лето переход, насекомые, цветение", 6: "лето, начало каникул, солнце, жара",
    7: "лето, отдых, море/вода, звёзды летом", 8: "конец лета, подготовка к школе",
    9: "осень, начало учебного года, листопад", 10: "осень, миграция птиц, урожай",
    11: "поздняя осень, первые заморозки", 12: "зима начинается, снег, Новый год",
}


log = logging.getLogger(__name__)
HAIKU = "claude-haiku-5-5"


def gemini(prompt, fallback=""):
    """Ответ Gemini или fallback. Причина сбоя — в журнал (/лог): раньше она терялась, было только «оценка недоступна»."""
    if not C.GEMINI_API_KEY:
        return fallback
    url = ("https://generativelanguage.googleapis.com/v1beta/models/gemini-flash-latest:generateContent?key="
           + C.GEMINI_API_KEY)
    try:
        r = requests.post(url, json={"contents": [{"parts": [{"text": prompt}]}]}, timeout=60)
        data = r.json()
        if r.status_code != 200 or not data.get("candidates"):
            err = (data.get("error") or {}).get("message") or str(data)[:200]
            log.warning("Gemini %s: %s", r.status_code, err)
            return fallback
        return data["candidates"][0]["content"]["parts"][0]["text"].strip()
    except Exception as e:
        log.warning("Gemini: %s", e)
        return fallback


def _haiku(prompt, schema, what):
    """Запасной путь через Claude Haiku 5.5 (дёшево: ≈ $0.0005 за ответ), с повторами и учётом в /расходы."""
    from . import agent
    return agent.call_claude_json([{"role": "user", "content": prompt}], system="Ты помощник детского научного канала.",
                                  max_tokens=2000, model=HAIKU, schema=schema, what=what)


def translate(topic, lang):
    prompt = f'Переведи эту тему видео на {lang} язык, только перевод, без пояснений: "{topic}"'
    out = gemini(prompt, "")
    if out:
        return out
    try:
        ans = _haiku(prompt, {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
                     "поиск роликов")
        return str(ans.get("text") or topic).strip() or topic
    except Exception as e:
        log.warning("перевод темы: %s", e)
        return topic


EVAL_PROMPT = '''Оцени тему для научно-популярного YouTube-видео для детей 8-12 лет на казахском языке: "{topic}"
Критерии (1-5): программа РК (ГОСО), реальный вопрос ребёнка, потенциал анимации, сезонность сейчас.'''


def evaluate(topic):
    out = gemini(EVAL_PROMPT.format(topic=topic) + "\nОтветь СТРОГО:\nОценка: [1-5]\nПричина: [одно короткое предложение]", "")
    if out:
        return out
    try:
        ans = _haiku(EVAL_PROMPT.format(topic=topic) + "\nПричина — одно короткое предложение по-русски.",
                     {"type": "object", "properties": {"score": {"type": "integer"}, "reason": {"type": "string"}},
                      "required": ["score", "reason"]}, "оценка темы")
        return f"Оценка: {max(1, min(5, int(ans.get('score') or 0)))}\nПричина: {ans.get('reason', '')}"
    except Exception as e:
        log.warning("оценка темы: %s", e)
        return "оценка недоступна (причина — /лог)"


def youtube_search(query, lang, label):
    if not C.YOUTUBE_API_KEY:
        return f"{label}: нет ключа YouTube"
    try:
        s = requests.get("https://www.googleapis.com/youtube/v3/search", timeout=30, params={
            "part": "snippet", "q": query, "relevanceLanguage": lang, "type": "video",
            "order": "relevance", "maxResults": 10, "key": C.YOUTUBE_API_KEY}).json()
        items = s.get("items", [])
        if not items:
            return f"{label}: 0 видео"
        ids = ",".join(i["id"]["videoId"] for i in items)
        st = requests.get("https://www.googleapis.com/youtube/v3/videos", timeout=30, params={
            "part": "statistics,snippet", "id": ids, "key": C.YOUTUBE_API_KEY}).json()
        vids = sorted(({"ch": v["snippet"]["channelTitle"], "views": int(v["statistics"].get("viewCount", 0)),
                        "id": v["id"]} for v in st.get("items", [])), key=lambda x: -x["views"])
        out = f"{label}: {len(items)} видео. Топ:\n"
        for n, v in enumerate(vids[:3], 1):
            out += f"{n}. {v['ch']} — {v['views']:,} просм.\nhttps://www.youtube.com/watch?v={v['id']}\n".replace(",", " ")
        return out.strip()
    except Exception as e:
        return f"{label}: ошибка ({e})"


# ---------------- референсы на YouTube: отсев, спрос, идея визуала (шаг 10) ----------------
def yt_videos(query, lang, n=12):
    """Ролики YouTube по запросу: [{id, title, channel, views, desc, kids}] (safeSearch strict)."""
    s = requests.get("https://www.googleapis.com/youtube/v3/search", timeout=30, params={
        "part": "snippet", "q": query, "relevanceLanguage": lang, "type": "video", "safeSearch": "strict",
        "order": "relevance", "maxResults": n, "key": C.YOUTUBE_API_KEY}).json()
    if s.get("error"):
        raise RuntimeError((s["error"].get("message") or "ошибка YouTube API")[:200])
    ids = ",".join(i["id"]["videoId"] for i in s.get("items", []) if (i.get("id") or {}).get("videoId"))
    if not ids:
        return []
    st = requests.get("https://www.googleapis.com/youtube/v3/videos", timeout=30, params={
        "part": "statistics,snippet,status", "id": ids, "key": C.YOUTUBE_API_KEY}).json()
    out = []
    for v in st.get("items", []):
        sn = v.get("snippet") or {}
        out.append({"id": v["id"], "title": sn.get("title", "")[:120], "channel": sn.get("channelTitle", "")[:60],
                    "views": int((v.get("statistics") or {}).get("viewCount", 0) or 0),
                    "desc": (sn.get("description") or "").replace("\n", " ")[:200],
                    "kids": bool((v.get("status") or {}).get("madeForKids"))})
    return out


FILTER_SYSTEM = """Ты отбираешь референсы на YouTube для детского научного Shorts-канала (дети 8–12 лет).
Дана тема ролика и найденные видео (номер, название, канал, описание). Оставь только те, что ИМЕННО про эту тему:
- тема только в названии канала, а ролик о другом — не брать;
- соседние, но другие темы не брать (каратэ вместо дзюдо, луна вместо солнца, вулкан вместо гейзера);
- не для детей (страшное, розыгрыши, взрослое, реклама, стримы) — не брать.
visual — 1–2 строки по-русски: как эту тему наглядно показывают в отобранных роликах (опыт, сравнение, съёмка) —
идея для нашей анимации, не копия. Нечего отобрать — keep пустой, visual пустой."""

FILTER_SCHEMA = {"type": "object", "properties": {
    "keep": {"type": "array", "items": {"type": "integer"}},
    "visual": {"type": "array", "items": {"type": "string"}}}, "required": ["keep", "visual"]}


def demand(views):
    """Спрос по медиане просмотров отобранных похожих роликов."""
    if not views:
        return "низкий — похожих роликов почти нет (тема свободна)"
    m = sorted(views)[len(views) // 2]
    level = "высокий" if m >= 200_000 else "средний" if m >= 20_000 else "низкий"
    return f"{level} (похожие ролики — около {m:,} просмотров)".replace(",", " ")


def research(topic, lesson_title=""):
    """Тема → {demand, visual[], kept, total, query, refs[]} или None (нет ключа YouTube). Кэш 7 дней.
    Запрос — по-английски + for kids science (там основная масса роликов), плюс казахский сегмент."""
    import hashlib
    import time
    from . import agent, db
    if not C.YOUTUBE_API_KEY:
        return None
    key = "research:" + hashlib.sha1(f"{topic}|{lesson_title}".encode()).hexdigest()[:16]
    cached = db.kv_get(key)
    if cached and time.time() - cached.get("ts", 0) < 7 * 86400:
        return cached
    en = translate(topic, "английский").strip(' "«»') or topic
    query = f"{en} for kids science experiment"
    vids, seen = [], set()
    for q, lang in ((query, "en"), (topic + " ғылым", "kk")):
        try:
            for v in yt_videos(q, lang):
                if v["id"] not in seen:
                    seen.add(v["id"])
                    vids.append(v)
        except Exception as e:
            log.warning("YouTube («%s»): %s", q, e)
    res = {"ts": time.time(), "query": query, "total": len(vids), "kept": 0, "visual": [], "refs": [],
           "demand": "неизвестен (YouTube не ответил)" if not vids else demand([])}
    if vids:
        lst = "\n".join(f"{i}. «{v['title']}» — канал {v['channel']}; {v['desc'][:140]}" for i, v in enumerate(vids, 1))
        try:
            ans = agent.call_claude_json(
                [{"role": "user", "content": f"Тема: «{topic}»" + (f" (урок: {lesson_title})" if lesson_title else "")
                  + f"\nНайдено:\n{lst}"}], system=FILTER_SYSTEM, max_tokens=3000, model=HAIKU,
                schema=FILTER_SCHEMA, what="поиск роликов")
            keep = [i for i in (ans.get("keep") or []) if isinstance(i, int) and 1 <= i <= len(vids)]
            kept = [vids[i - 1] for i in dict.fromkeys(keep)]
            res.update(kept=len(kept), visual=[str(x).strip() for x in (ans.get("visual") or []) if str(x).strip()][:2],
                       demand=demand([v["views"] for v in kept]),
                       refs=[{"title": v["title"], "views": v["views"], "url": f"https://youtu.be/{v['id']}"}
                             for v in sorted(kept, key=lambda v: -v["views"])[:3]])
        except Exception as e:
            log.warning("отсев роликов: %s", e)
            res["demand"] = "неизвестен (отсев не сработал — /лог)"
    db.kv_set(key, res)
    return res


def research_text(r):
    """Две строки для автора: спрос и идея визуала."""
    if not r:
        return ""
    t = f"📈 Спрос: {r['demand']}" + (f"; подошло {r['kept']} из {r['total']}" if r.get("total") else "")
    if r.get("visual"):
        t += "\n💡 Идея визуала: " + " ".join(r["visual"])
    return t


def competition(topic):
    kk = youtube_search(translate(topic, "казахский") + " ғылым", "kk", "Казахский сегмент")
    en = youtube_search(translate(topic, "английский") + " science kids", "en", "Английский сегмент")
    return kk + "\n\n" + en


def season_hint():
    return SEASONAL[datetime.date.today().month]
