"""Зерек-сценарист на Claude: сценарии Shorts по шаблонам завода и контент-план."""
import contextlib
import json
import logging
import re
import threading
import time
import requests
from . import config as C

TEMPLATES = ["hook", "show", "compare", "process", "fact", "outro", "sky_scatter", "reflect", "color_mix", "magnify",
             "scene"]
TRANSITIONS = ["slide", "zoom", "flash", "spark", "fade", "cut"]
OBJECTS = ["sun", "earth", "moon", "cloud", "drop", "snowflake", "atom", "lightning", "plant", "star",
           "magnet", "wave_long", "wave_short", "thermometer", "eye", "light_ray", "rainbow", "ice", "fire", "question"]
EMOTIONS = ["happy", "surprised", "thinking", "aha", "laugh"]
TEMPLATE_RU = {"hook": "Вопрос", "show": "Показ", "compare": "Сравнение", "process": "Процесс",
               "fact": "Ойпырмай!", "outro": "Финал", "sky_scatter": "Рассеяние света",
               "reflect": "Свет и вещество", "color_mix": "Цвета → белый", "magnify": "Лупа",
               "scene": "Конструктор"}

SCENE_DOC = """- scene — КОНСТРУКТОР. Собирает любую картинку из элементов и действий по ходу фразы. Используй его, когда
  готовый шаблон не показывает мысль честно, когда важен порядок (сначала одно, потом другое), движение, превращение,
  стрелки, лупа, несколько предметов в определённых местах — и для правок автора по анимации.
  params: {{"zerek": "happy" или {{"emotion": "aha", "pos": "corner|left|right|center|none", "size": "small|normal|big"}},
           "backdrop": "none|day|ground|sea|space|horizon",
           "items": [элементы], "actions": [действия]}}
  ЭЛЕМЕНТЫ (у каждого короткий "id"; одно из obj / text / arrow / ray / media / mark):
   {{"id": "c", "obj": "cloud" или "icon:leaf", "size": "tiny|small|normal|big|huge",
     "pos": "center|top|bottom|left|right|top-left|top-right|bottom-left|bottom-right" или [доля ширины, доля высоты] например [0.5, 0.8]
            или "inside:c" | "left-of:c" | "right-of:c" | "above:c" | "below:c" | "near:c",
     "count": 1–30, "spread": "cluster|row|column|ring|rain|fill|scatter",
     "label": "подпись (1–2 слова)", "label_pos": "below|above|left|right",
     "contains": "drop" — крошечные частицы внутри (облако из капель, вещество из атомов); их показывает лупа и луч,
     "appear": "слово из фразы" | "40%" | "2с" — когда появиться (по умолчанию сразу),
     "how": "pop|fade|grow|draw|fly-left|fly-right|fly-up|fly-down|fall",
     "motion": "auto|none|float|spin|pulse|wobble|drift|shake|fall|rise|blink|orbit:c",
     "tilt": 23}}            # наклон предмета в градусах, плюс — верх вправо
     (fall/rise с count — дождь, снег, пузырьки; orbit:c — кружит вокруг c)
   {{"id": "t", "text": "Жүздеген тонна!", "style": "title|big|label|card", "color": "sun|white|blue|green|coral|warm|glow", "pos": "top"}}
   {{"id": "a", "arrow": ["c", "d"] или [[0.44, 0.25], [0.56, 0.85]], "label": "...", "curved": true,
     "tip": false}} — стрелка от c к d; вместо id можно координаты (ось, граница, уровень),
     tip: false — линия без наконечника
   {{"id": "r", "ray": ["sun", "c"], "mode": "scatter|pass|plain"}} — луч света к c (если элемента sun нет — солнце появится само)
   {{"id": "f", "media": 12, "size": "normal|big|huge", "tilt": -3, "from": 0, "label": "..."}} — РЕАЛЬНОЕ фото/видео автора
     «открыткой» на ночном фоне (белые поля, лёгкий наклон; видео играет без звука, фото плавно наезжает)
   {{"id": "m", "mark": "f" (или "bg" — кадр на весь экран), "at": [x, y], "label": "кратер"}} — пульсирующее кольцо
     на предмете в кадре; x, y — из описания кадра (доли ширины и высоты)
  ДЕЙСТВИЯ (по ходу фразы): {{"at": "слово из фразы" | "60%" | "2с", "do": "...", "id": "c", ...}}
   show, hide, move ("to": позиция), grow / shrink ("k": 1.5 или "size": "big"), spin ("turns": 1), shake, pulse, flash,
   highlight (обвести), cross (зачеркнуть — «так НЕ бывает»), check (галочка — «правильно»),
   replace ("with": "ice" — вода превращается в лёд), split ("count": 6 — один распадается на много), gather (много → один),
   magnify (лупа над элементом с contains), zoom ("k": 1.6 — приблизить к элементу), zoom-out,
   emotion ("value": "aha" — эмоция Зерека), say ("text": "короткая реплика Зерека в облачке"),
   label ("text": новая подпись), color ("value": цвет).
  Раскладка безопасная: завод сам не даёт элементам налезать друг на друга, на Зерека и на субтитры.
  Пример (капли в облаке под лупой): {{"items": [{{"id": "c", "obj": "cloud", "size": "huge", "contains": "drop", "label": "бұлт"}}],
   "actions": [{{"at": "тамшы", "do": "magnify", "id": "c"}}, {{"at": "көзбен", "do": "emotion", "value": "aha"}}]}}"""

CAPABILITIES = f"""ШАБЛОНЫ СЦЕН (template → params):
- hook: {{"title": "короткий вопрос на экране", "emotion": "thinking"}}
- show: {{"objects": [1–2 объекта, лучше 1], "labels": [подписи на казахском, 1–2 слова], "sizes": ["normal", "small"]}} — заголовок не нужен, текст уже в субтитрах
- compare: {{"title": "необязательно", "left": {{"obj": "...", "label": "...", "size": "..."}}, "right": {{"obj": "...", "label": "..."}}}}
- process: {{"steps": [{{"obj": "...", "label": "..."}}, ... 2–3 шага]}}
- fact: {{"exclaim": "Ойпырмай!", "text": "главное коротко, 2–5 слов, лучше с цифрой (например «Жүздеген тонна!») — НЕ повторяй фразу целиком", "emotion": "surprised", "obj": "необязательно: предмет, который показывает факт", "size": "..."}}
- outro: {{"text": "Жазыл!"}}
- sky_scatter: {{}} — ТОЛЬКО для темы цвета неба / рассеяния света в атмосфере.
- reflect: свет падает на предмет. Один: {{"obj": "snowflake", "mode": "scatter" (разлетается — белые, непрозрачные) или "pass" (проходит — прозрачные), "label": "...", "inside": "частицы внутри, на которых рассеивается свет", "size": "..."}}. Два: {{"left": {{"obj": "ice", "mode": "pass", "label": "..."}}, "right": {{"obj": "snowflake", "mode": "scatter", "label": "..."}}}}.
- color_mix: {{"label": "ақ"}} — все цвета радуги сливаются в белый свет и попадают в глаз.
- magnify: {{"obj": "cloud", "inside": "drop", "label": "тамшы", "emotion": "surprised"}} — лупа над предметом с крошечными частицами.
{{SCENE_DOC}}
ПАРАМЕТРЫ — ТОЛЬКО ПЕРЕЧИСЛЕННЫЕ. Не придумывай своих полей: завод их не понимает.
У каждой сцены можно задать переход ПОСЛЕ неё: "transition": "slide|zoom|flash|spark|fade|cut".

РЕАЛЬНЫЕ КАДРЫ АВТОРА (фото и видео из медиатеки, номера #12 и описания даются в запросе):
- НА ВЕСЬ ЭКРАН — поле сцены (рядом с template): "media": {{"id": 12, "move": "auto|zoom-in|zoom-out|pan-left|pan-right|pan-up|pan-down|none",
  "focus": [x, y] — что держать в кадре, "from": секунда начала для видео}}. ПО УМОЛЧАНИЮ — ТАК, для любых кадров, и горизонтальных
  тоже: горизонтальный или квадратный кадр завод покажет ЦЕЛИКОМ по ширине экрана (чуть выше середины), а вокруг — он же,
  размытый; ничего не обрезается. Вертикальный — на весь экран, focus — на главном. "fit": "cover" — горизонтальный кадр
  всё-таки на весь экран с обрезкой по бокам (только если автор просит «крупнее, без размытого фона»).
  Поверх такого кадра — мало элементов: Зерек в углу, заголовок или метка "mark": "bg" (тогда focus — на тот же предмет,
  иначе он может уйти за край: горизонтальное фото на весь экран обрезается по бокам). Используй template scene
  (hook и fact тоже можно — завод сам уберёт большого Зерека в угол).
- «ОТКРЫТКОЙ» — элемент конструктора {{"media": 12}}: ТОЛЬКО когда рядом с кадром обязательно нужны стрелки, значки или сравнение
  двух кадров, или на кадре крупные лица. Не больше 1–2 сцен-открыток на ролик: открытка занимает половину экрана, ролик выглядит пустым.
  Открытка видна С НАЧАЛА сцены ("from": 0), не появляется посреди фразы; не ставь её на hook с заголовком (закроет вопрос).
- Чередуй: реальный кадр → анимация, которая объясняет → снова кадр. Финал (outro) — без кадра.
- Бери кадр только если он ЧЕСТНО показывает то, о чём фраза. Не подходит — не используй.
- Видео автора — без звука, голос и музыка свои. Кадры с крупными лицами посторонних — только открыткой или не брать.

КАДРЫ ИЗ ФОТОБАНКА (бот сам найдёт бесплатное фото или видео и проверит его глазами):
- если честной картинки нет среди своих предметов, значков и кадров автора, а нужен реальный предмет или явление
  (репей, липучка, вулкан, кит, северное сияние), — закажи кадр в поле stock:
  {{"ref": "s1", "scene": номер сцены, "query": "что в кадре, по-английски, 2–5 слов: dried burdock burr close up",
    "what": "что нужно, по-русски", "kind": "photo" или "video" (видео — когда важно движение: извержение, полёт),
    "fallback": "чем заменить, если честного кадра не найдётся: свой предмет или icon:…"}};
- в сцене поставь кадр, как кадр автора, только вместо номера — "stock:s1": на весь экран — "media": {{"id": "stock:s1",
  "move": "auto"}}; открыткой — элемент {{"id": "f", "media": "stock:s1", "label": "…"}};
- не больше 3 заказов на ролик; не заказывай то, что честно показывают свои предметы и значки, и не заказывай людей,
  лица, логотипы, надписи. Нечего заказывать — "stock": [].
- Автор просит другой кадр из фотобанка — закажи заново (можно точнее запрос); прежний кадр в этой сцене не ставь.
  «Без фото» — убери кадр и покажи значком.

ПРЕДМЕТЫ:
1) свои, нарисованные в стиле канала (лучше всего): {", ".join(OBJECTS)};
2) БИБЛИОТЕКА из 1280 значков в цветах канала: "icon:<английское слово>" — icon:leaf, icon:alarm clock, icon:volcano,
   icon:tree, icon:apple, icon:brain, icon:microbe… Подходит почти любой предмет, животное, еда, часть тела, прибор.
   Частые: {{ICONS}}.
Список выше — только частые; в библиотеке есть ещё около 1100 значков, которых ты не видишь. Не пиши «значка нет»
и не подставляй взамен другой предмет, пока не попробовал: просто назови нужное английское слово
(icon:oil_drum, icon:seal, icon:office_building). Завод найдёт его сам, а если не найдёт — сам предупредит автора.
В "missing" пиши только то, чего в библиотеке значков действительно быть не может (составная картинка, схема,
предмет в особом состоянии), а не «вдруг такого значка нет».
Если подходящего нет — "question" и запиши в "missing", чего не хватило.
РАЗМЕР: "size"/"sizes": tiny, small, normal, big (в конструкторе ещё huge). Маленький по смыслу предмет (тамшы, кристалл, атом)
рядом с большим — делай small или tiny, чтобы картинка не спорила со словами.
Одна идея на сцену. Предмет должен честно иллюстрировать сказанное (не fire для заката, не rainbow для смешения цветов в белый).
Не подменяй предмет похожим значком (каштан вместо репейника, цепь вместо крючков): поищи точнее в библиотеке значков
(icon:hook, icon:yarn…) или закажи кадр из фотобанка (ниже).
Предметы «живые» (снежинка вращается, глаз моргает, облако плывёт), появляются в момент, когда их называют.
"""

SYSTEM_TPL = """Ты — сценарист детского научного YouTube-канала «Ғылым әлемі» на казахском языке.
Аудитория: дети 8–12 лет. Ведущий — Зерек, детёныш снежного барса в тюбетейке. Помощник — Ұшқын, светящаяся искорка.
Канал отмечен «для детей»: комментарии отключены, поэтому НЕ проси писать в комментариях.

ФОРМАТ: YouTube Shorts 30–50 секунд, 5–7 сцен. Каждая сцена = одна фраза диктора (voice).

ПРАВИЛА ТЕКСТА (voice):
- Грамотный, живой казахский язык, как говорит увлечённый учитель с ребёнком. Коротко: 1–2 предложения, до 18 слов.
- Простые слова. Термины — только с объяснением.
- Иностранные названия — кириллицей, как произносятся.
- Только проверенные научные факты школьного уровня. Если не уверен — не пиши. Не упрощай до неправды.
- Структура: 1) hook — вопрос-крючок; 2) 2–4 сцены объяснения; 3) fact — неожиданный факт («Ойпырмай!»); 4) outro — призыв подписаться и «келесі сұрақта кездесеміз».
- К зрителю — на «сен» (жазылып қой, байқап көр, ойлан), не на «сіз».

ВОПРОС И ОТВЕТ — ИЗ ЖИЗНИ РЕБЁНКА (особенно когда тема — урок школьной программы):
- Учебник — только компас. Не пересказывай его и не диктуй определения («… деген — …»); тексты и картинки из учебника не бери.
- Один вопрос, который ребёнок задал бы сам; ответ — через его жизнь: Астана, зима и мороз, степь, киіз үй, дача, кухня, спорт (дзюдо).
- Если тема позволяет — простой опыт дома на минуту («байқап көр: …») и частое детское заблуждение («көбі … деп ойлайды, ал шын мәнінде …»).
- Опыты с током, огнём, горячим, острым — обязательно короткая фраза Ұшқына о безопасности: «Ұшқын ескертеді: тек үлкендермен!».
  Приёмы дзюдо и другого спорта — «тек жаттықтырушымен!».

%CAPS%
Эмоции Зерека: %EMOTIONS%.

ОТВЕТ — ТОЛЬКО JSON без пояснений и без markdown:
{
  "title": "тема на казахском",
  "youtube_title": "название для YouTube, до 60 символов, на казахском, в конце #shorts",
  "description": "описание на казахском, 2–3 предложения + 3–5 хэштегов",
  "tags": ["5–10 тегов на казахском и русском"],
  "fact_check": "для автора, на РУССКОМ: ключевые утверждения и насколько они надёжны",
  "missing": ["чего не хватило заводу для честной картинки, на русском. Пусто, если всего хватило"],
  "look_request": "только если автор просит изменить общий вид ВСЕХ роликов (размер субтитров, Зерека, фон, скорость) — его просьба своими словами; иначе пустая строка",
  "music": "настроение музыки: wonder (тайна, космос, ночь), playful (весёлые опыты), japan (Япония), think («почему?», размышление) — или название музыки автора",
  "stock": [заказы кадров из фотобанка, см. выше; пусто, если не нужно],
  "scenes": [ {"template": "hook", "voice": "...", "params": "{\\"title\\": \\"...\\", \\"emotion\\": \\"thinking\\"}"}, ... ]
}
params каждой сцены — СТРОКА с JSON-объектом параметров шаблона (так устроен формат ответа). В прошлых сценариях
переписки params может быть объектом — это то же самое.
Если автор просит правку — верни ПОЛНЫЙ исправленный JSON того же формата."""


def _caps():
    from factory import icons
    return (CAPABILITIES.replace("{SCENE_DOC}", SCENE_DOC.replace("{{", "{").replace("}}", "}"))
            .replace("{ICONS}", icons.favorites_text()))


CAPS = _caps()
SYSTEM = SYSTEM_TPL.replace("%CAPS%", CAPS).replace("%EMOTIONS%", ", ".join(EMOTIONS))


MODELS = {"sonnet": "claude-sonnet-5-5", "opus": "claude-opus-5-5", "fable": "claude-fable-5-2"}
HAIKU = "claude-haiku-5-5"            # мелкие задачи: /вид, идеи кадров, вопросы по уроку, отсев референсов (шаг 6)
ANIM_MODEL = __import__("os").environ.get("ANIM_MODEL", MODELS["sonnet"])   # правки анимации и автопилот


def script_model():
    """Модель сценариста: /модель в боте (по умолчанию — из .env)."""
    try:
        from . import db
        return db.kv_get("agent_model") or C.AGENT_MODEL
    except Exception:
        return C.AGENT_MODEL


# ================= ОДИН ВЫЗОВ CLAUDE ДЛЯ ВСЕХ (шаг 4) =================
# Повторы при перегрузке и сбоях сети, обрыв по max_tokens → повтор с бо́льшим запасом, ответы JSON — через
# structured outputs (output_config.format: Claude физически не может вернуть не-JSON), учёт расходов → /расходы.
API_URL = "https://api.anthropic.com/v1/messages"
RETRY_STATUS = {408, 409, 429, 500, 502, 503, 504, 529}   # перегрузка, лимит, сбой у Anthropic — пройдёт само
WAITS = (5, 15, 40)          # паузы между попытками, с: всего 4 попытки ≈ 1 минута ожидания
MAX_TOKENS_CAP = 32000       # потолок для повтора после обрыва (платится расход, а не лимит)
_sleep = time.sleep          # автотесты подменяют, чтобы не ждать
_format_ok = True            # API отклонил output_config → дальше без него (вторая линия — разбор текста)
_ctx = threading.local()
log = logging.getLogger("agent")


class ClaudeError(RuntimeError):
    def __init__(self, text, status=None):
        super().__init__(text)
        self.status = status


@contextlib.contextmanager
def purpose(what=None, pid=None):
    """Пометка для учёта расходов: для какого ролика и (если задано) под каким видом идут вызовы внутри.
    Пример: with agent.purpose("автопилот", pid): agent.revise(...)"""
    old = (getattr(_ctx, "what", None), getattr(_ctx, "pid", None))
    if what:
        _ctx.what = what
    if pid is not None:
        _ctx.pid = pid
    try:
        yield
    finally:
        _ctx.what, _ctx.pid = old


# цены за 1 млн токенов: вход, выход (с размышлениями), чтение кэша, запись кэша 5 мин, запись кэша 1 ч
# — platform.claude.com/docs/en/about-claude/pricing
PRICES = {"fable": (8, 40, 0.20, 10, 16), "opus": (4, 20, 0.20, 5, 8), "sonnet": (2, 10, 0.10, 2.5, 4),
          "haiku": (0.10, 0.50, 0.01, 0.125, 0.20)}


def cost(model, u):
    fam = next((f for f in PRICES if f in str(model)), "sonnet")
    p = PRICES[fam]
    if fam == "haiku" and (u.get("input_tokens", 0) + u.get("cache_read_input_tokens", 0)
                           + u.get("cache_creation_input_tokens", 0)) > 100000:
        p = (0.50, 2.50, 0.05, 0.625, 1.0)      # у Haiku длинные запросы дороже
    cw = u.get("cache_creation_input_tokens", 0) or 0
    w1h = int(((u.get("cache_creation") or {}).get("ephemeral_1h_input_tokens")) or 0)
    return (u.get("input_tokens", 0) * p[0] + u.get("output_tokens", 0) * p[1]
            + u.get("cache_read_input_tokens", 0) * p[2] + (cw - w1h) * p[3] + w1h * p[4]) / 1e6


def _record(model, what, usage=None, stop="", secs=None):
    """Строка в таблицу usage. Ошибки учёта не мешают работе."""
    try:
        from . import db
        u = usage or {}
        db.usage_add(model=model, what=getattr(_ctx, "what", None) or what, pid=getattr(_ctx, "pid", None),
                     inp=int(u.get("input_tokens") or 0), out=int(u.get("output_tokens") or 0),
                     cache_read=int(u.get("cache_read_input_tokens") or 0),
                     cache_write=int(u.get("cache_creation_input_tokens") or 0),
                     cost=cost(model, u) if u else 0.0, stop=str(stop or ""),
                     secs=round(secs, 1) if secs else None)
    except Exception as e:
        log.warning("учёт расходов: %s", e)


def _post(payload, what="другое"):
    """Один запрос к API с повторами: перегрузка (529), лимит (429), сбои 5xx, сеть. Остальные ошибки — сразу."""
    model = payload.get("model")
    last, status = "", None
    for attempt in range(len(WAITS) + 1):
        wait = WAITS[min(attempt, len(WAITS) - 1)]
        t0 = time.time()
        try:
            r = requests.post(API_URL, timeout=(20, 600), json=payload, headers={
                "x-api-key": C.ANTHROPIC_API_KEY, "anthropic-version": "2023-06-01", "content-type": "application/json"})
        except (requests.ConnectionError, requests.Timeout) as e:
            last, status = f"сеть: {str(e)[:200]}", None
        else:
            try:
                data = r.json()
            except ValueError:
                data = {}
            if r.status_code == 200 and isinstance(data, dict) and isinstance(data.get("content"), list):
                _record(model, what, data.get("usage"), data.get("stop_reason"), time.time() - t0)
                return data
            err = (data.get("error") or {}) if isinstance(data, dict) else {}
            msg = err.get("message") or r.text[:300]
            status = r.status_code
            if status not in RETRY_STATUS and status != 200:
                raise ClaudeError(f"Claude {status}: {msg}", status)
            last = f"Claude {status}: {msg}"
            try:
                wait = max(wait, min(60.0, float(r.headers.get("retry-after") or 0)))
            except ValueError:
                pass
        _record(model, what, None, "сбой: " + last[:60])
        if attempt < len(WAITS):
            log.warning("Claude (%s): %s — попытка %d из %d через %.0f с", what, last, attempt + 1, len(WAITS) + 1, wait)
            _sleep(wait)
    raise ClaudeError(f"{last} (Claude недоступен: {len(WAITS) + 1} попытки за ~{sum(WAITS)} с; попробуй позже)", status)


def _ask(payload, what):
    """Запрос + обрыв по max_tokens → один повтор с вдвое бо́льшим запасом. Отказ — понятная ошибка."""
    data = _post(payload, what)
    if data.get("stop_reason") == "max_tokens" and payload["max_tokens"] < MAX_TOKENS_CAP:
        n = min(MAX_TOKENS_CAP, payload["max_tokens"] * 2)
        log.warning("Claude (%s): ответ оборвался на max_tokens=%d — повтор с %d", what, payload["max_tokens"], n)
        data = _post(dict(payload, max_tokens=n), what)
    if data.get("stop_reason") == "refusal":
        raise ClaudeError("Claude отказался отвечать на этот запрос (refusal)")
    return data


def _text(data):
    return "".join(c.get("text", "") for c in data.get("content", []) if c.get("type") == "text")


def call_claude(messages, system=SYSTEM, max_tokens=8000, model=None, what="другое"):
    data = _ask({"model": model or C.AGENT_MODEL, "max_tokens": max_tokens, "system": system, "messages": messages}, what)
    return _text(data)


def strict(schema):
    """Схема для structured outputs: у каждого объекта additionalProperties: false (так требует API)."""
    if isinstance(schema, dict):
        out = {k: strict(v) for k, v in schema.items()}
        if out.get("type") == "object":
            out.setdefault("properties", {})
            out["additionalProperties"] = False
        return out
    if isinstance(schema, list):
        return [strict(x) for x in schema]
    return schema


def _system(text, cache):
    """Инструкция для API. cache=True — кэш на 1 час (шаг 6): повторное чтение длинной инструкции сценариста и
    контролёра стоит 5% цены входа, запись — 2× (окупается со второго вызова в течение часа)."""
    if not cache:
        return text
    return [{"type": "text", "text": text, "cache_control": {"type": "ephemeral", "ttl": "1h"}}]


def call_claude_json(messages, system=SYSTEM, max_tokens=8000, model=None, schema=None, what="другое", cache=False):
    """Ответ — JSON строго по схеме (structured outputs: Claude не может вернуть сломанный JSON).
    Вторая линия — если API не принял схему или ответ всё-таки не разобрать: разбор текста и одна повторная просьба."""
    global _format_ok
    payload = {"model": model or C.AGENT_MODEL, "max_tokens": max_tokens, "system": _system(system, cache),
               "messages": messages}
    if schema and _format_ok:
        payload["output_config"] = {"format": {"type": "json_schema", "schema": strict(schema)}}
    else:
        payload["system"] = _system(system + ("\n\nОТВЕТ — ТОЛЬКО валидный JSON без текста вокруг и без markdown"
                                              + (": " + json.dumps(strict(schema), ensure_ascii=False) if schema
                                                 else ".")), cache)
    try:
        data = _ask(payload, what)
    except ClaudeError as e:
        low = str(e).lower()
        if "output_config" not in payload or e.status != 400 or not any(
                w in low for w in ("output_config", "schema")):
            raise
        _format_ok = False           # API не принял схему: дальше по-старому, причина — в /лог
        log.warning("structured outputs не приняты (%s) — дальше JSON разбираю из текста", str(e)[:200])
        return call_claude_json(messages, system, max_tokens, model, schema, what, cache)
    text = _text(data)
    try:
        return json.loads(text)
    except ValueError:
        pass
    try:
        return loose_json(text)
    except ValueError as e:
        log.warning("Claude (%s): ответ не JSON (%s) — прошу ещё раз", what, e)
        retry = dict(payload, max_tokens=min(MAX_TOKENS_CAP, max_tokens * 2), messages=list(messages) + [
            {"role": "assistant", "content": text.strip() or "…"},
            {"role": "user", "content": f"Ответ не разобрать ({e}). Дай тот же ответ: только JSON по формату, без текста."}])
        return loose_json(_text(_ask(retry, what)))

def loose_json(text):
    """JSON из ответа модели: без обёрток ```json, лишних запятых и «умных» кавычек."""
    a, b = text.find("{"), text.rfind("}")
    if a < 0 or b <= a:
        raise ValueError("в ответе нет JSON. Начало ответа: " + text.strip()[:160])
    raw = text[a:b + 1]
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        fixed = re.sub(r",\s*([}\]])", r"\1", raw).replace("\u201c", "«").replace("\u201d", "»")
        try:
            return json.loads(fixed)
        except json.JSONDecodeError as e:
            raise ValueError(f"невалидный JSON ({e.msg}, символ {e.pos})") from None


def _json_block(text):
    return loose_json(text)


RETRY_JSON = ("Ответ должен быть ТОЛЬКО валидным JSON сценария в нужном формате — без пояснений и вопросов. "
              "Внутри текстов не используй двойные кавычки, только «ёлочки». Если чего-то не хватает или кадр "
              "непонятен — всё равно напиши лучший сценарий и отметь это в missing.")


def model_for(what):
    """Шаг 6: Fable/Opus (/модель) — только первый сценарий и правки текста; анимация и автопилот — Sonnet."""
    return ANIM_MODEL if what in ("правка анимации", "автопилот") else script_model()


def ask_script(messages, what="сценарий"):
    """Сценарий от агента: JSON по схеме SCRIPT_SCHEMA; если в нём нет сцен или params не разобрать —
    одна повторная попытка."""
    obj = call_claude_json(messages, system=system(), model=model_for(what), schema=SCRIPT_SCHEMA,
                           max_tokens=16000, what=what, cache=True)
    try:
        return parse_script(decode_script(obj))
    except (ValueError, json.JSONDecodeError) as e:
        log.warning("сценарий не разобран (%s) — прошу ещё раз", e)
        retry = list(messages) + [{"role": "assistant", "content": json.dumps(obj, ensure_ascii=False)[:6000] or "…"},
                                  {"role": "user", "content": f"{RETRY_JSON} (Ошибка: {e})"}]
        return parse_script(decode_script(call_claude_json(retry, system=system(), model=model_for(what),
                                                           schema=SCRIPT_SCHEMA, max_tokens=16000, what=what,
                                                           cache=True)))


def _unwrap(obj, key):
    """{"answer": {…}} / {"json": "{…}"} → сам ответ (модель иногда заворачивает его в лишний ключ)."""
    for _ in range(3):
        if isinstance(obj, str):
            obj = loose_json(obj)
        elif isinstance(obj, dict) and key not in obj and len(obj) == 1:
            obj = next(iter(obj.values()))
        else:
            break
    return obj


def decode_script(obj):
    """Ответ по SCRIPT_SCHEMA → обычный сценарий: params каждой сцены приходит строкой с JSON — разбираем."""
    s = _unwrap(obj, "scenes")
    if not isinstance(s, dict):
        raise ValueError(f"ответ не по форме: {type(s).__name__}")
    for i, sc in enumerate(s.get("scenes") or [], 1):
        if not isinstance(sc, dict):
            continue
        p = sc.get("params")
        if isinstance(p, str):
            try:
                sc["params"] = loose_json(p) if p.strip() else {}
            except ValueError as e:
                raise ValueError(f"сцена {i}: params не разобрать ({e})") from None
        elif p is not None and not isinstance(p, dict):
            sc["params"] = {}
    if not s.get("look_request"):
        s.pop("look_request", None)
    return s


KNOWN_PARAMS = {
    "hook": {"title", "emotion"}, "show": {"objects", "labels", "sizes", "emotion", "title"},
    "compare": {"title", "left", "right", "emotion"}, "process": {"steps", "emotion"},
    "fact": {"exclaim", "text", "emotion", "obj", "objects", "size"}, "outro": {"text", "emotion"},
    "sky_scatter": set(), "reflect": {"obj", "mode", "label", "inside", "size", "left", "right", "emotion"},
    "color_mix": {"label", "emotion"}, "magnify": {"obj", "inside", "label", "emotion", "size"},
    "scene": {"items", "actions", "zerek", "emotion", "backdrop"},
}
ITEM_KEYS = {"id", "obj", "text", "arrow", "ray", "size", "pos", "count", "spread", "label", "label_pos", "contains",
             "appear", "how", "motion", "style", "color", "curved", "mode", "media", "tilt", "from", "move", "focus",
             "mark", "at", "tip"}
MEDIA_KEYS = {"id", "move", "focus", "from", "fit"}
ACTION_KEYS = {"at", "do", "id", "to", "k", "size", "with", "count", "value", "text", "dur", "turns", "inside", "spread"}
VERBS = {"show", "hide", "move", "grow", "shrink", "scale", "spin", "shake", "pulse", "flash", "highlight", "cross",
         "check", "replace", "split", "gather", "magnify", "zoom", "zoom-out", "emotion", "say", "label", "color"}
MEDIA_MOVES = ["auto", "zoom-in", "zoom-out", "pan-left", "pan-right", "pan-up", "pan-down", "none"]


def _params_doc():
    tpl = "; ".join(f"{k} — {', '.join(sorted(v)) or 'пусто'}" for k, v in KNOWN_PARAMS.items())
    return ("params шаблона: JSON-объект, ЗАПИСАННЫЙ СТРОКОЙ. Допустимые ключи по шаблонам: " + tpl
            + ". Элемент конструктора (items): " + ", ".join(sorted(ITEM_KEYS))
            + ". Действие (actions): " + ", ".join(sorted(ACTION_KEYS)) + "; do — " + ", ".join(sorted(VERBS))
            + ". Внутри текстов — «ёлочки», не двойные кавычки.")


# Схема ответа сценариста (structured outputs). Конструктор целиком в схему не влезает (у API лимит 24 необязательных
# поля на запрос), поэтому params — строкой с JSON; её проверяют decode_script и parse_script.
SCRIPT_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "youtube_title": {"type": "string"},
        "description": {"type": "string"},
        "tags": {"type": "array", "items": {"type": "string"}},
        "fact_check": {"type": "string"},
        "missing": {"type": "array", "items": {"type": "string"}},
        "look_request": {"type": "string", "description": "пусто, если автор не просит изменить вид всех роликов"},
        "music": {"type": "string"},
        "stock": {"type": "array", "items": {"type": "object", "properties": {
            "ref": {"type": "string"}, "scene": {"type": "integer"}, "query": {"type": "string"},
            "what": {"type": "string"}, "kind": {"type": "string", "enum": ["photo", "video"]},
            "fallback": {"type": "string"}},
            "required": ["ref", "scene", "query", "what", "kind", "fallback"]}},
        "scenes": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "template": {"type": "string", "enum": TEMPLATES},
                "voice": {"type": "string"},
                "params": {"type": "string", "description": _params_doc()},
                "transition": {"type": "string", "enum": TRANSITIONS},
                "media": {"type": "object", "properties": {
                    "id": {"type": "string", "description": "номер кадра медиатеки (например 12) или stock:<ref>"},
                    "move": {"type": "string", "enum": MEDIA_MOVES},
                    "focus": {"type": "array", "items": {"type": "number"}}, "from": {"type": "number"},
                    "fit": {"type": "string", "enum": ["auto", "cover"]}},
                    "required": ["id"]},
            },
            "required": ["template", "voice", "params"]}},
    },
    "required": ["title", "youtube_title", "description", "tags", "fact_check", "missing", "look_request", "music",
                 "stock", "scenes"],
}


def obj_ok(name):
    from factory import icons
    return name in OBJECTS or bool(icons.resolve(name))


_STOCK_REFS = threading.local()        # заказы фотобанка текущего сценария (parse_script) — для media_ok


def media_ok(ref):
    m = re.fullmatch(r"stock:([a-z0-9_-]{1,12})", str(ref).strip().lower())
    if m:
        return m.group(1) in (getattr(_STOCK_REFS, "refs", None) or set())
    try:
        from . import media
        return media.get(int(str(ref).lstrip("#"))) is not None
    except Exception:
        return False


def _check_scene(p, s, n):
    """Проверка конструктора: неизвестное убираем и записываем в missing (автор и Claude в чате это увидят)."""
    miss = s.setdefault("missing", [])
    items = [it for it in (p.get("items") or []) if isinstance(it, dict)]
    for it in items:
        for k in [k for k in it if k not in ITEM_KEYS]:
            it.pop(k)
            miss.append(f"сцена {n}: свойство элемента «{k}»")
        for k in ("obj", "contains"):
            if it.get(k) is not None and not obj_ok(str(it[k])):
                miss.append(f"предмет «{it[k]}»")
        if it.get("media") is not None and not media_ok(it["media"]):
            miss.append(f"сцена {n}: кадра #{it['media']} нет в медиатеке")
            it.pop("media")
            it["obj"] = "question"
    acts = []
    for a in p.get("actions") or []:
        if not isinstance(a, dict):
            continue
        if str(a.get("do", "")).lower() not in VERBS:
            miss.append(f"сцена {n}: действие «{a.get('do')}»")
            continue
        for k in [k for k in a if k not in ACTION_KEYS]:
            a.pop(k)
            miss.append(f"сцена {n}: свойство действия «{k}»")
        if a.get("with") is not None and not obj_ok(str(a["with"])):
            miss.append(f"предмет «{a['with']}»")
        acts.append(a)
    p["items"], p["actions"] = items, acts


def parse_script(text):
    s = text if isinstance(text, dict) else _json_block(text)
    if not s.get("scenes"):
        raise ValueError("В сценарии нет сцен")
    st = [r for r in (s.get("stock") or []) if isinstance(r, dict) and str(r.get("ref", "")).strip()]
    for r in st:
        r["ref"] = re.sub(r"[^a-z0-9_-]", "", str(r["ref"]).lower())[:12]
    s["stock"] = [r for r in st if r["ref"]][:3]
    _STOCK_REFS.refs = {r["ref"] for r in s["stock"]}
    try:
        return _parse_script(s)
    finally:
        _STOCK_REFS.refs = set()


def _parse_script(s):
    fix = lambda o: o if o is not None and obj_ok(str(o)) else "question"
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
        if sc["template"] != "scene":
            for k in ("obj", "inside"):
                if p.get(k) is not None:
                    p[k] = fix(p[k])
        if p.get("emotion") and p["emotion"] not in EMOTIONS:
            p.pop("emotion")
        for k in [k for k in p if k not in KNOWN_PARAMS.get(sc["template"], set())]:
            p.pop(k)       # выдуманный параметр — убираем и запоминаем как пожелание к заводу
            s.setdefault("missing", []).append(f"параметр «{k}» для сцены {sc['template']}")
        if sc["template"] == "scene":
            _check_scene(p, s, s["scenes"].index(sc) + 1)
        if sc.get("transition") and sc["transition"] not in TRANSITIONS:
            sc.pop("transition")
        md = sc.get("media")
        if md is not None:
            md = md if isinstance(md, dict) else {"id": md}
            md = {k: v for k, v in md.items() if k in MEDIA_KEYS}
            if md.get("id") is not None and media_ok(md["id"]):
                ref = str(md["id"]).strip().lower()
                md["id"] = ref if ref.startswith("stock:") else int(str(md["id"]).lstrip("#"))
                sc["media"] = md
            else:
                sc.pop("media", None)
                s.setdefault("missing", []).append(f"кадр #{md.get('id')} для сцены {s['scenes'].index(sc) + 1} не найден")
        for k in [k for k in sc if k not in ("template", "voice", "params", "transition", "media")]:
            sc.pop(k)
        sc["voice"] = str(sc.get("voice", "")).strip()
    if s.get("missing"):
        s["missing"] = list(dict.fromkeys(s["missing"]))[:15]
    return s


def author_rules():
    """Правила автора канала (/правило) — постоянные требования ко всем роликам."""
    try:
        from . import db
        rules = db.kv_get("rules", []) or []
    except Exception:
        rules = []
    if not rules:
        return ""
    return ("\n\nПРАВИЛА АВТОРА КАНАЛА (соблюдай всегда, они важнее общих советов):\n"
            + "\n".join(f"- {r}" for r in rules))


def fixed_outro():
    """Постоянная концовка (/концовка): последняя фраза всех роликов, голос уже записан."""
    try:
        from . import db
        o = db.kv_get("outro") or {}
    except Exception:
        o = {}
    if not o.get("text"):
        return ""
    return ("\n\nПОСТОЯННАЯ КОНЦОВКА: последняя сцена — шаблон outro, voice ровно «" + o["text"] + "» (голос автора "
            "уже записан — не меняй ни слова). Предпоследняя фраза должна подводить к ней.")


def system():
    return SYSTEM + author_rules() + fixed_outro()


def good_examples(n=4):
    """Удачные сцены-конструкторы из одобренных роликов — агент учится на том, что понравилось автору."""
    try:
        from . import db
        ex = db.kv_get("good_scenes", []) or []
    except Exception:
        ex = []
    if not ex:
        return ""
    return ("\n\nПримеры удачных сцен-конструкторов из уже одобренных роликов (ориентир по стилю, не копируй):\n"
            + "\n".join(json.dumps(e, ensure_ascii=False) for e in ex[-n:]))


def media_block(ids=None):
    """Описания кадров автора для сценариста."""
    try:
        from . import media
        cat = media.catalog(ids)
    except Exception:
        cat = ""
    if not cat:
        return ""
    head = ("\n\nКАДРЫ АВТОРА, которые нужно использовать в этом ролике:\n" if ids else
            "\n\nКАДРЫ АВТОРА в медиатеке (используй, ТОЛЬКО если кадр честно подходит к теме; не подходит — не бери):\n")
    return head + cat


def write_script(topic, media_ids=None, lesson=None, hint=""):
    """lesson — {"label": "4-сынып · Жаратылыстану · 19-сабақ", "title": "Көлеңкені өзгертуге бола ма?"} (📚 Бағдарлама)."""
    note = ""
    if lesson:
        note = (f"\nТема из школьной программы: {lesson.get('label', '')} «{lesson.get('title', '')}». "
                "Учебник — только компас: отвечай на вопрос через жизнь ребёнка, не пересказывай учебник.")
    if hint:
        note += "\nКак эту тему наглядно показывают в похожих роликах (для вдохновения, не копируй): " + hint
    messages = [{"role": "user", "content": f"Напиши сценарий Shorts на тему: «{topic}»" + note + media_block(media_ids)
                 + good_examples()}]
    script = ask_script(messages, "сценарий")
    messages.append({"role": "assistant", "content": json.dumps(script, ensure_ascii=False)})
    return script, messages


def write_compilation(label, lesson_title, shorts_text, n):
    """Сценарий СБОРНИКА урока (шаг 11): только связующие фразы, ровно compilation.expected(n) сцен по порядку."""
    from . import compilation as CP
    k = CP.expected(n)
    s0 = 2 + n
    req = (f"Это НЕ Shorts, а СБОРНИК урока «{lesson_title}» ({label}) — длинное видео 16:9 из {n} готовых Shorts этого "
           "урока. Напиши ТОЛЬКО новые связующие фразы, которые автор запишет голосом (ролики уже есть, их текст ниже). "
           f"В scenes — строго по порядку и РОВНО {k} сцен:\n"
           "1) вступление Зерека: о чём урок и какие вопросы разберём (template hook);\n"
           f"2–{1 + n}) связка перед каждым Shorts, по порядку: «Келесі сұрақ!» и сам вопрос по-новому, 1 фраза;\n"
           f"{s0}–{s0 + 1}) итог: 3–4 главные мысли урока простыми словами (для домашки), 2 сцены;\n"
           f"{s0 + 2}–{s0 + 5}) викторина по материалу роликов: вопрос 1, ответ 1, вопрос 2, ответ 2; после каждого "
           "вопроса будет пауза «Ойлан!», ответ — коротко и с похвалой;\n"
           f"{k}) финал: подписаться и «келесі сабақта кездесеміз» (template outro).\n"
           "youtube_title — название выпуска на казахском, до 70 символов, БЕЗ #shorts; description — 2–3 предложения "
           "(таймкоды бот добавит сам). Картинка связок — как обычно (шаблоны и конструктор), stock — пусто.\n\n"
           f"Shorts урока:\n{shorts_text}")
    messages = [{"role": "user", "content": req}]
    script = ask_script(messages, "сборник")
    if len(script["scenes"]) != k:
        log.warning("сборник: сцен %d вместо %d — прошу ещё раз", len(script["scenes"]), k)
        retry = messages + [{"role": "assistant", "content": json.dumps(script, ensure_ascii=False)},
                            {"role": "user", "content": f"Сцен {len(script['scenes'])}, а нужно РОВНО {k} в том порядке. "
                                                        "Исправь и пришли полностью."}]
        script = ask_script(retry, "сборник")
        if len(script["scenes"]) != k:
            raise ValueError(f"сценарист дал {len(script['scenes'])} фраз вместо {k}")
    messages.append({"role": "assistant", "content": json.dumps(script, ensure_ascii=False)})
    return script, messages


def write_from_media(ids, hint=""):
    """«Ролик из этих кадров»: агент сам находит детский научный вопрос, на который отвечают кадры."""
    req = ("Автор прислала свои кадры (Зерек путешествует и всё замечает). Придумай один понятный ребёнку научный "
           "вопрос «Неге…?» / «Қалай…?», который хорошо объясняется ИМЕННО этими кадрами, и напиши сценарий Shorts. "
           "Минимум в половине сцен — кадры автора (на весь экран или открыткой), между ними — анимация, которая объясняет. "
           "title — сам вопрос на казахском." + (f" Подсказка автора: «{hint}»." if hint else ""))
    messages = [{"role": "user", "content": req + media_block(ids) + good_examples()}]
    script = ask_script(messages, "сценарий из кадров")
    messages.append({"role": "assistant", "content": json.dumps(script, ensure_ascii=False)})
    return script, messages


SHOTS_SYSTEM = """Ты помогаешь автору детского научного канала снять реальные кадры к сценарию Shorts.
Для каждой сцены по порядку предложи, что снять (коротко, по-русски, до 12 слов, конкретно: что, крупно/общий план,
фото или видео 5–10 с). Если для сцены реальный кадр не нужен (анимация лучше объясняет, финал) — пустая строка.
Ответ — JSON {"shots": [строки, по одной на сцену]}."""
SHOTS_SCHEMA = {"type": "object", "properties": {"shots": {"type": "array", "items": {"type": "string"}}},
                "required": ["shots"]}


def shot_ideas(script):
    lines = "\n".join(f"{i + 1}. {sc['voice']}" for i, sc in enumerate(script["scenes"]))
    ans = call_claude_json([{"role": "user", "content": f"Тема: {script.get('title', '')}\nСцены:\n{lines}"}],
                           system=SHOTS_SYSTEM, max_tokens=4000, schema=SHOTS_SCHEMA, what="идеи кадров", model=HAIKU)
    out = ans.get("shots") if isinstance(ans, dict) else ans
    return [str(x or "") for x in (out if isinstance(out, list) else [])][:len(script["scenes"])]


LAST_CHANGED = threading.local()       # номера сцен, изменённых последней правкой анимации (для автопилота)


def _trim(messages):
    messages = messages[-9:]
    while messages and messages[0]["role"] != "user":
        messages.pop(0)
    return messages


class NeedFull(Exception):
    """Правку сценами не сделать (нужно добавить, убрать или переставить сцены) — нужен полный сценарий."""


def wants_full(request):
    """«🔄 Другой вариант» и явные просьбы переделать целиком — только полным сценарием."""
    r = str(request or "").lower()
    return any(x in r for x in ("совсем другой вариант", "перепиши весь", "перепиши полностью", "напиши заново"))


def revise(messages, request, script=None, remarks=()):
    """Правка сценами (шаг 6 + аудит 08, шаг 3): Claude получает текущий сценарий и прежние замечания и возвращает
    только изменённые сцены — нетронутые фразы не меняются (голос сохраняется). Анимация — Sonnet; текст — модель
    /модель. Полный сценарий с историей — для «Другого варианта», для добавления/удаления сцен и если патч не вышел."""
    LAST_CHANGED.n = None
    visual = request.startswith(VISUAL_PREFIX[:20])
    if script and script.get("scenes") and not (not visual and wants_full(request)):
        try:
            new = _patch(script, request, remarks, visual=visual)
            hist = _trim(list(messages) + [{"role": "user", "content": "Правка от автора канала: " + request},
                                           {"role": "assistant", "content": json.dumps(new, ensure_ascii=False)}])
            return new, hist
        except NeedFull:
            log.info("правка меняет состав сцен — прошу полный сценарий")
        except (ValueError, json.JSONDecodeError) as e:
            log.warning("правка сценами не вышла (%s) — прошу полный сценарий", e)
    messages = _trim(list(messages) + [{"role": "user", "content": "Правка от автора канала: " + request}])
    script = ask_script(messages, "правка анимации" if visual else "правка")
    messages.append({"role": "assistant", "content": json.dumps(script, ensure_ascii=False)})
    return script, messages


def _patch_schema():
    sc = json.loads(json.dumps(SCRIPT_SCHEMA["properties"]["scenes"]["items"]))
    sc["properties"]["n"] = {"type": "integer", "description": "номер сцены, с 1"}
    sc["required"] = ["n"] + sc["required"]
    p = SCRIPT_SCHEMA["properties"]
    return {"type": "object", "properties": {
        "changed": {"type": "array", "items": sc}, "missing": p["missing"], "look_request": p["look_request"],
        "stock": p["stock"], "note": {"type": "string"}, "fact_check": p["fact_check"],
        "restructure": {"type": "boolean", "description": "true — для правки нужно добавить, убрать или переставить "
                                                          "сцены (тогда changed пустой)"}},
        "required": ["changed", "missing", "look_request", "stock", "note", "restructure"]}


PATCH_TAIL = ("\n\nВерни ТОЛЬКО изменённые сцены в changed: n — номер сцены (с 1), сцена целиком в том же формате "
              "(params — строкой с JSON). Остальные сцены не присылай — они останутся как есть. Если у сцены был "
              "реальный кадр (media) или переход (transition) и ты их не меняешь — можно не присылать, они сохранятся; "
              "убрать кадр со сцены — media.id = \"none\". Добавлять, убирать и переставлять сцены нельзя: если без "
              "этого правку не сделать — restructure: true и пустой changed. note — что сделал, коротко по-русски.")
PATCH_TEXT = ("\n\nЭто правка ТЕКСТА сценария. Меняй voice (и картинку, если нужно) только в тех сценах, которых "
              "касается просьба; остальные фразы не трогай ни на слово — к ним уже может быть записан голос."
              "\n\nЕсли правка меняет факты, числа или формулировки — верни fact_check заново и целиком, "
              "по всему ролику, на русском. Если факты не изменились — fact_check не присылай.")


def _patch(script, request, remarks=(), visual=True):
    cur = json.dumps({k: v for k, v in script.items() if k in ("title", "scenes", "music")}, ensure_ascii=False)
    prev = (("\n\nПрежние замечания по анимации этого ролика (уже учтены, не ломай):\n" if visual else
             "\n\nПрежние правки автора по этому сценарию (уже учтены):\n")
            + "\n".join(f"- {r[:300]}" for r in list(remarks)[-6:])) if remarks else ""
    what = "правка анимации" if visual else "правка"
    user = (f"Текущий сценарий (JSON):\n{cur}{prev}\n\nПравка от автора канала: {request}"
            + ("" if visual else PATCH_TEXT) + PATCH_TAIL)
    obj = call_claude_json([{"role": "user", "content": user}], system=system(), model=model_for(what),
                           schema=_patch_schema(), max_tokens=12000, what=what, cache=True)
    obj = _unwrap(obj, "changed") if isinstance(obj, dict) and "scenes" not in obj else obj
    if isinstance(obj, dict) and obj.get("scenes") and "changed" not in obj:      # прислал весь сценарий — тоже годится
        new = parse_script(decode_script(obj))
        LAST_CHANGED.n = [i + 1 for i, (a, b) in enumerate(zip(new["scenes"], script["scenes"])) if a != b]
        return new
    if not isinstance(obj, dict) or not isinstance(obj.get("changed"), list):
        raise ValueError("в ответе нет changed")
    if obj.get("restructure") and not obj["changed"]:
        raise NeedFull()
    new = json.loads(json.dumps(script, ensure_ascii=False))
    nums = []
    for ch in obj["changed"]:
        try:
            n = int(ch.get("n"))
        except (TypeError, ValueError, AttributeError):
            continue
        if not 1 <= n <= len(new["scenes"]):
            raise ValueError(f"сцены {n} нет")
        old = new["scenes"][n - 1]
        sc = {k: ch[k] for k in ("template", "voice", "params", "transition", "media") if ch.get(k) not in (None, "")}
        # не присланное — из прежней сцены (раньше терялись кадр и переход: аудит 08, п. 3.3)
        for k in ("voice", "template", "params", "transition", "media"):
            if k not in sc and old.get(k) not in (None, ""):
                sc[k] = old[k]
        sc.setdefault("voice", "")
        sc.setdefault("params", "{}")
        m = sc.get("media")
        if isinstance(m, dict) and str(m.get("id", "")).strip().lower() in ("none", "нет", "-", "0", ""):
            sc.pop("media")                    # агент убрал кадр со сцены
        new["scenes"][n - 1] = sc
        nums.append(n)
    if not nums and obj["changed"]:
        raise ValueError("changed без номеров сцен")
    for k in ("missing", "look_request", "stock"):
        new[k] = obj.get(k) or ([] if k != "look_request" else "")
    if isinstance(obj.get("fact_check"), str) and obj["fact_check"].strip():
        new["fact_check"] = obj["fact_check"]      # иначе в пакет публикации уходит проверка старой версии
    res = parse_script(decode_script(new))
    LAST_CHANGED.n = sorted(set(nums))
    return res


VISUAL_PREFIX = ("Правка по АНИМАЦИИ (что видно на экране). Текст фраз (voice) НЕ меняй, если об этом прямо не просят — "
                 "голос уже может быть записан. Почти любую правку можно сделать конструктором scene: переписать нужную "
                 "сцену в scene с элементами и действиями (размеры, места, порядок появления по словам, движение, "
                 "превращения, лупа, стрелки, лучи, значки icon:...). Остальные сцены оставь как есть. "
                 "Если правка про общий вид ВСЕХ роликов (субтитры, размер Зерека, фон, скорость) — заполни look_request. "
                 "Если чего-то нельзя сделать даже конструктором — сделай максимально близко и запиши в missing, чего не "
                 "хватило. Просьба: ")


def format_script(s, pid=None, note=""):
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
        if sc["template"] == "scene":
            things = [str(x.get("obj") or (("«" + str(x["text"])[:14] + "»") if x.get("text") else "")
                          or ("стрелка" if x.get("arrow") else "луч" if x.get("ray") else ""))
                      for x in p.get("items", [])]
            things = [t.replace("icon:", "") for t in things if t]
            acts = [str(x.get("do")) for x in p.get("actions", [])]
            vis += (": " + ", ".join(things[:5]) if things else "") + (f" ({', '.join(acts[:4])})" if acts else "")
        md = sc.get("media")
        if md:
            vis = f"📷#{md.get('id')} " + vis
        cards = [x.get("media") for x in p.get("items", []) or [] if isinstance(x, dict) and x.get("media") is not None]
        if cards:
            vis += " " + " ".join(f"🖼#{c}" for c in cards)
        t += f"{num[i] if i < len(num) else str(i + 1) + '.'} [{vis}]\n{sc['voice']}\n\n"
    t += f"📺 {s.get('youtube_title', '')}" + (f"   🎵 {s['music']}" if s.get("music") else "") + \
        f"\n\n🔎 Проверка фактов:\n{s.get('fact_check', '—')}\n\n"
    if s.get("missing"):
        t += "🎨 Заводу не хватило: " + ", ".join(s["missing"][:6]) + " (/дорисовать — список)\n\n"
    if note:
        t += note + "\n\n"
    t += "✏️ Правка — ОТВЕТЬ на это сообщение текстом."
    return t


PLAN_SYSTEM = """Ты составляешь контент-план детского научного канала «Ғылым әлемі» (казахский язык, дети 8–12 лет).
Темы — простые вопросы ребёнка «Неге…?», «Қалай…?», которые связаны со школьной программой РК
(«Жаратылыстану», «Дүниетану», начальная физика, биология, география) и с текущим сезоном.
Каждая тема должна хорошо показываться анимацией: у завода свои рисунки (солнце, Земля, вода, облака, снег, лёд,
огонь, растения, магнит, молния, звёзды, свет, атомы, термометр, глаз) и 1280 значков — животные, еда, части тела,
приборы, транспорт, погода, природа. Избегай тем, где главное нельзя показать предметами (абстрактная математика).
Ответ — JSON {"topics": [темы строками на РУССКОМ языке]}."""
PLAN_SCHEMA = {"type": "object", "properties": {"topics": {"type": "array", "items": {"type": "string"}}},
               "required": ["topics"]}


def content_plan(n, season, existing):
    prompt = (f"Составь {n} новых тем. Сезон сейчас: {season}.\n"
              f"Эти темы уже есть, не повторяй и не предлагай похожие:\n" + "\n".join(existing[-150:]))
    ans = call_claude_json([{"role": "user", "content": prompt}], system=PLAN_SYSTEM, max_tokens=8000,
                           schema=PLAN_SCHEMA, what="контент-план")
    items = ans.get("topics") if isinstance(ans, dict) else ans
    items = items if isinstance(items, list) else []
    seen = {e.strip().lower() for e in existing}
    out = []
    for t in items:
        t = re.sub(r"\s+", " ", str(t)).strip()
        if t and t.lower() not in seen:
            out.append(t)
            seen.add(t.lower())
    return out[:n]
