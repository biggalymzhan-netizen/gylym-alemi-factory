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


def competition(topic):
    kk = youtube_search(translate(topic, "казахский") + " ғылым", "kk", "Казахский сегмент")
    en = youtube_search(translate(topic, "английский") + " science kids", "en", "Английский сегмент")
    return kk + "\n\n" + en


def season_hint():
    return SEASONAL[datetime.date.today().month]
