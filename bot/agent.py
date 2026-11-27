"""Зерек-сценарист на Claude: сценарии Shorts по шаблонам завода и контент-план."""
import json
import re
import requests
from . import config as C

TEMPLATES = ["hook", "show", "compare", "process", "fact", "outro", "sky_scatter", "reflect", "color_mix", "magnify"]
OBJECTS = ["sun", "earth", "moon", "cloud", "drop", "snowflake", "atom", "lightning", "plant", "star",
           "magnet", "wave_long", "wave_short", "thermometer", "eye", "light_ray", "rainbow", "ice", "fire", "question"]
EMOTIONS = ["happy", "surprised", "thinking", "aha", "laugh"]
TEMPLATE_RU = {"hook": "Вопрос", "show": "Показ", "compare": "Сравнение", "process": "Процесс",
               "fact": "Ойпырмай!", "outro": "Финал", "sky_scatter": "Рассеяние света",
               "reflect": "Свет и вещество", "color_mix": "Цвета → белый", "magnify": "Лупа"}

SYSTEM = f"""Ты — сценарист детского научного YouTube-канала «Ғылым әлемі» на казахском языке.
Аудитория: дети 8–12 лет. Ведущий — Зерек, детёныш снежного барса в тюбетейке. Помощник — Ұшқын, светящаяся искорка.
Канал отмечен «для детей»: комментарии отключены, поэтому НЕ проси писать в комментариях.

ФОРМАТ: YouTube Shorts 30–50 секунд, 5–7 сцен. Каждая сцена = одна фраза диктора (voice).

ПРАВИЛА ТЕКСТА (voice):
- Грамотный, живой казахский язык, как говорит увлечённый учитель с ребёнком. Коротко: 1–2 предложения, до 18 слов.
- Простые слова. Термины — только с объяснением.
- Иностранные названия — кириллицей, как произносятся.
- Только проверенные научные факты школьного уровня. Если не уверен — не пиши. Не упрощай до неправды.
- Структура: 1) hook — вопрос-крючок; 2) 2–4 сцены объяснения; 3) fact — неожиданный факт («Ойпырмай!»); 4) outro — призыв подписаться и «келесі сұрақта кездесеміз».

ШАБЛОНЫ СЦЕН (template → params):
- hook: {{"title": "короткий вопрос на экране", "emotion": "thinking"}}
- show: {{"objects": [1–2 объекта, лучше 1], "labels": [подписи на казахском, 1–2 слова], "sizes": ["normal", "small"]}} — заголовок не нужен, текст уже в субтитрах
- compare: {{"title": "необязательно", "left": {{"obj": "...", "label": "..."}}, "right": {{"obj": "...", "label": "..."}}}}
- process: {{"steps": [{{"obj": "...", "label": "..."}}, ... 2–3 шага]}}
- fact: {{"exclaim": "Ойпырмай!", "text": "главное коротко, 2–5 слов, лучше с цифрой (например «Жүздеген тонна!») — НЕ повторяй фразу целиком, она и так в субтитрах", "emotion": "surprised", "obj": "необязательно: объект из библиотеки, который показывает факт (например cloud)"}}
- outro: {{"text": "Жазыл!"}}
- sky_scatter: {{}} — ТОЛЬКО для тем про цвет неба / рассеяние света в атмосфере.
- reflect: свет падает на предмет. Один предмет: {{"obj": "snowflake", "mode": "scatter" (свет разлетается во все стороны — белые, блестящие, непрозрачные вещи) или "pass" (свет проходит насквозь — прозрачные вещи), "label": "необязательно", "inside": "необязательно: мелкие частицы внутри, на которых рассеивается свет (например для cloud — drop, для снега — snowflake)"}}.
  Сравнение двух: {{"left": {{"obj": "ice", "mode": "pass", "label": "..."}}, "right": {{"obj": "snowflake", "mode": "scatter", "label": "..."}}}}.
  Для тем: почему снег/облака/молоко/пена белые, почему лёд/вода/стекло прозрачные, блеск, отражение.
- color_mix: {{"label": "ақ"}} — все цвета радуги сливаются в белый свет и попадают в глаз. Когда речь о том, что белый — смесь всех цветов.
- magnify: {{"obj": "cloud", "inside": "drop", "label": "тамшы", "emotion": "surprised"}} — ЛУПА: большой предмет, внутри едва видны крошечные частицы; на слове из label наезжает лупа, и в линзе частицы видны крупно. Для «оно состоит из очень мелких…»: облако из капель, снег из кристаллов (obj snowflake/ice, inside snowflake), вещество из атомов (inside atom).
ПАРАМЕТРЫ — ТОЛЬКО ПЕРЕЧИСЛЕННЫЕ ВЫШЕ. Не придумывай своих полей: завод их не понимает и молча пропустит.

ОБЪЕКТЫ (только эти!): {", ".join(OBJECTS)}.
Объект должен честно иллюстрировать сказанное (например, не используй fire для заката, не используй rainbow, если речь о смешении цветов в белый). Если подходящего нет — "question" или шаблон без объектов.
РАЗМЕР: у любого объекта можно задать размер — "size" (в compare/process/fact/reflect) или "sizes" (в show): "tiny", "small", "normal", "big". Если в тексте предмет маленький (тамшы, кристалл, атом) рядом с большим — сделай его small или tiny, чтобы картинка не спорила со словами.
Одна идея на сцену: один крупный объект понятнее трёх мелких. Объекты в кадре «живые» (снежинка вращается, глаз моргает, облако плывёт, электроны летают) и появляются в момент, когда их называют, поэтому подпись объекта бери из слов фразы.
Эмоции Зерека: {", ".join(EMOTIONS)}.

ОТВЕТ — ТОЛЬКО JSON без пояснений и без markdown:
{{
  "title": "тема на казахском",
  "youtube_title": "название для YouTube, до 60 символов, на казахском, в конце #shorts",
  "description": "описание на казахском, 2–3 предложения + 3–5 хэштегов",
  "tags": ["5–10 тегов на казахском и русском"],
  "fact_check": "для автора, на РУССКОМ: ключевые утверждения и насколько они надёжны",
  "missing": ["объекты, которых не хватило в библиотеке для честной картинки, на русском (например: лист дерева, часы). Пусто, если всего хватило"],
  "scenes": [ {{"template": "hook", "voice": "...", "params": {{...}}}}, ... ]
}}
Если автор просит правку — верни ПОЛНЫЙ исправленный JSON того же формата."""


def call_claude(messages, system=SYSTEM, max_tokens=4000):
    r = requests.post("https://api.anthropic.com/v1/messages", timeout=180, headers={
        "x-api-key": C.ANTHROPIC_API_KEY, "anthropic-version": "2023-06-01", "content-type": "application/json"},
        json={"model": C.AGENT_MODEL, "max_tokens": max_tokens, "system": system, "messages": messages})
    data = r.json()
    if r.status_code != 200:
        raise RuntimeError(f"Claude {r.status_code}: {data.get('error', {}).get('message', r.text[:300])}")
    return "".join(c.get("text", "") for c in data["content"] if c.get("type") == "text")


def _json_block(text):
    a, b = text.find("{"), text.rfind("}")
    if a < 0 or b < 0:
        raise ValueError("Агент вернул не JSON")
    return json.loads(text[a:b + 1])


KNOWN_PARAMS = {
    "hook": {"title", "emotion"}, "show": {"objects", "labels", "sizes", "emotion", "title"},
    "compare": {"title", "left", "right", "emotion"}, "process": {"steps", "emotion"},
    "fact": {"exclaim", "text", "emotion", "obj", "objects", "size"}, "outro": {"text", "emotion"},
    "sky_scatter": set(), "reflect": {"obj", "mode", "label", "inside", "size", "left", "right", "emotion"},
    "color_mix": {"label", "emotion"}, "magnify": {"obj", "inside", "label", "emotion", "size"},
}


def parse_script(text):
    s = _json_block(text)
    if not s.get("scenes"):
        raise ValueError("В сценарии нет сцен")
    fix = lambda o: o if o in OBJECTS else "question"
    for sc in s["scenes"]:
        if sc.get("template") not in TEMPLATES:
            sc["template"] = "show"
        p = sc.setdefault("params", {}) or {}
        sc["params"] = p
        if "objects" in p:
            p["objects"] = [fix(o) for o in p["objects"]][:3]
        for side in ("left", "right"):
            if isinstance(p.get(side), dict):
                p[side]["obj"] = fix(p[side].get("obj"))
        for st in p.get("steps", []) or []:
            st["obj"] = fix(st.get("obj"))
        for k in ("obj", "inside"):
            if p.get(k) is not None:
                p[k] = fix(p[k])
        if p.get("emotion") and p["emotion"] not in EMOTIONS:
            p.pop("emotion")
        for k in [k for k in p if k not in KNOWN_PARAMS.get(sc["template"], set())]:
            p.pop(k)       # выдуманный параметр — убираем и запоминаем как пожелание к заводу
            s.setdefault("missing", []).append(f"параметр «{k}» для сцены {sc['template']}")
        sc["voice"] = str(sc.get("voice", "")).strip()
    return s


def write_script(topic):
    messages = [{"role": "user", "content": f"Напиши сценарий Shorts на тему: «{topic}»"}]
    script = parse_script(call_claude(messages))
    messages.append({"role": "assistant", "content": json.dumps(script, ensure_ascii=False)})
    return script, messages


def revise(messages, request):
    messages = list(messages) + [{"role": "user", "content": "Правка от автора канала: " + request}]
    messages = messages[-9:]
    while messages and messages[0]["role"] != "user":
        messages.pop(0)
    script = parse_script(call_claude(messages))
    messages.append({"role": "assistant", "content": json.dumps(script, ensure_ascii=False)})
    return script, messages


VISUAL_PREFIX = ("Правка по АНИМАЦИИ (что видно на экране): шаблоны сцен, объекты, подписи, заголовки, "
                 "эмоции Зерека, переходы между сценами (поле сцены \"transition\": zoom, slide, flash или spark). "
                 "Текст фраз (voice) НЕ меняй, если об этом прямо не просят — голос уже может быть записан. "
                 "Если просьбу нельзя выполнить имеющимися шаблонами и объектами — сделай максимально близко "
                 "и коротко напиши в fact_check, что именно не получилось. Просьба: ")


def format_script(s, pid=None):
    num = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣"]
    head = f"🎬 #{pid} «{s.get('title', '')}»\n\n" if pid else f"🎬 «{s.get('title', '')}»\n\n"
    t = head
    for i, sc in enumerate(s["scenes"]):
        p = sc.get("params", {})
        vis = TEMPLATE_RU.get(sc["template"], sc["template"])
        if p.get("objects"):
            vis += ": " + ", ".join(p["objects"])
        if p.get("left") and p.get("right"):
            vis += f": {p['left']['obj']} vs {p['right']['obj']}"
        if p.get("steps"):
            vis += ": " + " → ".join(x["obj"] for x in p["steps"])
        t += f"{num[i] if i < len(num) else str(i + 1) + '.'} [{vis}]\n{sc['voice']}\n\n"
    t += f"📺 {s.get('youtube_title', '')}\n\n🔎 Проверка фактов:\n{s.get('fact_check', '—')}\n\n"
    if s.get("missing"):
        t += "🎨 Не хватило объектов: " + ", ".join(s["missing"]) + " (/дорисовать — список)\n\n"
    t += "✏️ Правка — ОТВЕТЬ на это сообщение текстом."
    return t


PLAN_SYSTEM = """Ты составляешь контент-план детского научного канала «Ғылым әлемі» (казахский язык, дети 8–12 лет).
Темы — простые вопросы ребёнка «Неге…?», «Қалай…?», которые связаны со школьной программой РК
(«Жаратылыстану», «Дүниетану», начальная физика, биология, география) и с текущим сезоном.
Каждая тема должна хорошо показываться простой анимацией: солнце, Земля, вода, облака, снег, лёд, огонь,
растения, магнит, молния, звёзды, свет, атомы, термометр, глаз.
Ответ — ТОЛЬКО JSON-массив строк на РУССКОМ языке, без пояснений."""


def content_plan(n, season, existing):
    prompt = (f"Составь {n} новых тем. Сезон сейчас: {season}.\n"
              f"Эти темы уже есть, не повторяй и не предлагай похожие:\n" + "\n".join(existing[-150:]))
    text = call_claude([{"role": "user", "content": prompt}], system=PLAN_SYSTEM, max_tokens=3000)
    a, b = text.find("["), text.rfind("]")
    items = json.loads(text[a:b + 1])
    seen = {e.strip().lower() for e in existing}
    out = []
    for t in items:
        t = re.sub(r"\s+", " ", str(t)).strip()
        if t and t.lower() not in seen:
            out.append(t)
            seen.add(t.lower())
    return out[:n]
