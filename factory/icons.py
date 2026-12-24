"""Библиотека значков (Microsoft Fluent Emoji, MIT), перекрашенных в палитру канала.

Лёгкий модуль без manim: его использует и завод (рисует), и бот (проверяет названия в сценарии).
Название в сценарии: "icon:<английское слово>", например icon:leaf, icon:alarm clock, icon:volcano.
Подбор: точное имя → имя, начинающееся со слова → ключевые слова → имя, содержащее слово.
"""
import json
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ICONS_DIR = os.path.join(ROOT, "assets", "icons")
_INDEX = None

# самые полезные для научных роликов — показываем агенту списком (остальные находятся по слову)
FAVORITES = [
    "sun", "sun_behind_cloud", "cloud", "cloud_with_rain", "cloud_with_snow", "cloud_with_lightning", "droplet",
    "snowflake", "ice", "water_wave", "rainbow", "tornado", "fog", "thermometer", "fire", "high_voltage", "volcano",
    "full_moon", "crescent_moon", "new_moon", "star", "glowing_star", "comet", "ringed_planet", "globe_showing_europe_africa",
    "globe_showing_asia_australia", "rocket", "satellite", "telescope", "microscope", "magnifying_glass_tilted_left",
    "test_tube", "petri_dish", "dna", "microbe", "magnet", "light_bulb", "battery", "electric_plug", "gear",
    "alarm_clock", "hourglass_done", "stopwatch", "balance_scale", "straight_ruler", "abacus",
    "seedling", "herb", "four_leaf_clover", "leaf_fluttering_in_wind", "fallen_leaf", "maple_leaf", "deciduous_tree",
    "evergreen_tree", "cactus", "tulip", "sunflower", "mushroom", "rock", "wood", "mountain", "snow_capped_mountain",
    "desert", "beach_with_umbrella", "desert_island", "house", "factory",
    "red_apple", "green_apple", "banana", "carrot", "bread", "egg", "glass_of_milk", "teacup_without_handle",
    "honey_pot", "salt", "butter", "cheese_wedge", "candy", "lemon", "potato",
    "honeybee", "butterfly", "ant", "lady_beetle", "spider", "snail", "worm", "fish", "tropical_fish", "dolphin", "whale",
    "octopus", "frog", "turtle", "snake", "bird", "eagle", "owl", "penguin", "chicken", "hatching_chick", "cow",
    "horse", "camel", "dog_face", "cat_face", "mouse_face", "bat", "elephant", "lion", "bear", "polar_bear",
    "brain", "anatomical_heart", "lungs", "tooth", "bone", "eye", "ear", "nose", "hand_with_fingers_splayed",
    "footprints", "flexed_biceps", "child", "scientist", "pill", "drop_of_blood", "soap", "toothbrush", "sponge",
    "airplane", "bicycle", "automobile", "locomotive", "sailboat", "ship", "parachute", "kite", "balloon",
    "soccer_ball", "basketball", "magic_wand", "crystal_ball", "gem_stone", "coin", "money_bag",
    "books", "open_book", "pencil", "memo", "bell", "musical_note", "loudspeaker", "speaker_high_volume",
    "candle", "flashlight", "mirror", "window", "door", "bucket", "broom", "hammer", "wrench", "nut_and_bolt",
    "chains", "link", "scissors", "spiral_shell", "feather", "fog", "wind_face", "dashing_away", "collision",
    "sparkles", "dizzy", "zzz", "hundred_points", "red_question_mark", "red_exclamation_mark", "check_mark_button",
    "cross_mark", "warning", "recycling_symbol", "infinity", "atom_symbol",
]


def index():
    global _INDEX
    if _INDEX is None:
        path = os.path.join(ICONS_DIR, "index.json")
        try:
            _INDEX = json.load(open(path, encoding="utf-8"))
        except Exception:
            _INDEX = []
    return _INDEX


# что агент обычно имеет в виду под общим словом (иначе «wind» нашло бы window, «car» — carrot)
ALIASES = {
    "leaf": "leaf_fluttering_in_wind", "leaves": "leaf_fluttering_in_wind", "tree": "deciduous_tree",
    "clock": "alarm_clock", "time": "hourglass_done", "water": "droplet", "earth": "globe_showing_europe_africa",
    "planet": "ringed_planet", "globe": "globe_showing_europe_africa", "world": "globe_showing_europe_africa",
    "moon": "full_moon", "snow": "snowflake", "rain": "cloud_with_rain", "storm": "cloud_with_lightning",
    "thunder": "cloud_with_lightning", "wind": "wind_face", "sand": "desert", "milk": "glass_of_milk",
    "glass": "glass_of_milk", "heart": "anatomical_heart", "plant": "seedling", "flower": "tulip",
    "ball": "soccer_ball", "car": "automobile", "germ": "microbe", "bacteria": "microbe", "virus": "microbe",
    "eye": "eye", "light": "light_bulb", "lamp": "light_bulb", "electricity": "high_voltage",
    "lightning": "high_voltage", "sea": "water_wave", "ocean": "water_wave", "wave": "water_wave",
    "mountain": "mountain", "stone": "rock", "salt": "salt", "sugar": "candy", "kettle": "teapot",
    "pot": "cooking", "computer": "laptop", "boat": "sailboat", "bird": "bird", "fish": "fish",
    "dinosaur": "sauropod", "bee": "honeybee", "ladybug": "lady_beetle", "shell": "spiral_shell",
    "smoke": "fog", "ice_cube": "ice", "cold": "snowflake", "hot": "fire", "heat": "fire",
    "temperature": "thermometer", "air": "dashing_away", "sound": "speaker_high_volume", "music": "musical_note",
    "food": "red_apple", "apple": "red_apple", "egg": "egg", "body": "person", "human": "person",
    "kid": "child", "scientist": "scientist", "bone": "bone", "muscle": "flexed_biceps", "blood": "drop_of_blood",
}


def _norm(s):
    return re.sub(r"[^a-z0-9]+", "_", str(s).lower()).strip("_")


# подбор «по догадке»: имя не совпало, значок нашёлся по ключевым словам или по куску слова.
# Так труба (pipe) превращалась во флейту, а бона (boom) — в столкновение, и никто об этом не узнавал.
GUESS_KINDS = ("keyword", "prefix", "substring", "plural")
GUESSES = []           # [(что просили, что подобрали, как)] — завод кладёт их в warnings.json


def resolve_info(word):
    """Слово → (имя файла значка или None, как подобрали)."""
    w = str(word or "")
    if w.lower().startswith("icon:"):
        w = w[5:]
    q = _norm(w)
    if not q:
        return None, None
    idx = index()
    slugs = [e["slug"] for e in idx]
    if q in slugs:
        return q, "exact"
    if q in ALIASES and ALIASES[q] in slugs:
        return ALIASES[q], "alias"
    words = q.split("_")
    # 1) все слова запроса — целые слова в имени (maple_leaf для «maple leaf»)
    full = [s for s in slugs if all(x in s.split("_") for x in words)]
    if full:
        return min(full, key=len), "words"
    # 2) по ключевым словам значка
    kw = [e["slug"] for e in idx if all(any(x == k.lower() or x in re.split(r"[\s-]+", k.lower())
                                             for k in e.get("keywords", [])) for x in words)]
    if kw:
        return min(kw, key=len), "keyword"
    # 3) имя начинается с запроса, 4) содержит запрос
    starts = [s for s in slugs if s.startswith(q)]
    if starts:
        return min(starts, key=len), "prefix"
    part = [s for s in slugs if q in s]
    if part:
        return min(part, key=len), "substring"
    # множественное число → единственное (leaves → leaf, berries → berry)
    for a, b in (("ies", "y"), ("ves", "f"), ("es", ""), ("s", "")):
        if q.endswith(a) and len(q) > len(a) + 2:
            r, _how = resolve_info(q[: -len(a)] + b)
            if r:
                return r, "plural"
    return None, None


def resolve(word):
    """Слово → имя файла значка (slug) или None. Неточный подбор записывается в GUESSES."""
    slug, how = resolve_info(word)
    if slug and how in GUESS_KINDS:
        item = (str(word), slug, how)
        if item not in GUESSES:
            GUESSES.append(item)
    return slug


def guess_warnings():
    """Человеческие предупреждения о неточно подобранных значках."""
    return [f"значок «{w}» в библиотеке не нашёлся — показан «{s}»; если это не тот предмет, "
            f"поищи другое слово или закажи кадр" for w, s, _ in GUESSES]


def path(slug):
    return os.path.join(ICONS_DIR, slug + ".svg")


def favorites_text():
    have = {e["slug"] for e in index()}
    return ", ".join(s for s in FAVORITES if s in have)
