"""Общие настройки внешнего вида — меняются из бота командой /вид, без программирования.

Файл настроек: переменная окружения LOOK_FILE или data/look.json. Чего нет в файле — берётся по умолчанию.
Лёгкий модуль без manim: его читают и завод, и бот.
"""
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# ключ: (по умолчанию, минимум, максимум, описание для человека и для Claude)
SPEC = {
    "subtitle_size": (52, 40, 72, "размер субтитров"),
    "subtitle_y": (-4.4, -6.0, -3.6, "высота субтитров (меньше = ниже)"),
    "subtitle_highlight": ("sun", None, None, "цвет подсветки текущего слова: sun, warm, coral, glow, green, white"),
    "buddy_size": (1.8, 1.2, 3.2, "размер маленького Зерека в углу"),
    "buddy_side": ("right", None, None, "в каком углу Зерек: right или left"),
    "object_scale": (1.0, 0.6, 1.5, "размер всех предметов (1 = обычно)"),
    "label_size": (56, 40, 80, "размер подписей у предметов"),
    "motion": (1.0, 0.0, 2.0, "насколько сильно всё покачивается (0 = неподвижно, 1 = обычно)"),
    "transition_speed": (1.0, 0.5, 2.0, "скорость переходов между сценами (больше = быстрее)"),
    "stars": (90, 0, 200, "количество звёзд на фоне"),
    "hook_title_size": (84, 60, 110, "размер вопроса в первой сцене"),
    "bg_top": ("#0A0F2C", None, None, "цвет фона сверху (#RRGGBB)"),
    "bg_bottom": ("#1C2B6B", None, None, "цвет фона снизу (#RRGGBB)"),
    "voice_tempo": (1.06, 0.9, 1.2, "ускорение голоса (1 = как записано)"),
    "music_volume": (0.22, 0.0, 0.5, "громкость фоновой музыки (0 = без музыки)"),
    "talk": (1.0, 0.0, 1.5, "как широко Зерек открывает рот, когда говорит (0 = молчит)"),
    "photo_zerek": ("outline", None, None, "Зерек поверх реальных фото/видео: outline (белая обводка), shadow (мягкая тень) или none"),
    "photo_move": (1.0, 0.0, 2.0, "плавный наезд/панорама по фото (0 = фото неподвижно)"),
    "photo_dim": (0.35, 0.0, 0.7, "затемнение верха и низа реального кадра, чтобы читались субтитры"),
    "photo_fit_y": (0.40, 0.25, 0.6, "где по высоте экрана стоит горизонтальный кадр (0.4 — чуть выше середины, над субтитрами)"),
}
COLORS = {"sun": "#FFC94A", "warm": "#FF8A3D", "coral": "#FF7A59", "glow": "#6FD3FF", "green": "#4CC38A",
          "white": "#FFFFFF", "blue": "#5AB8FF", "pink": "#FF7AA8", "purple": "#A57BFF"}


def file_path():
    return os.environ.get("LOOK_FILE") or os.path.join(ROOT, "data", "look.json")


def load():
    out = {k: v[0] for k, v in SPEC.items()}
    try:
        saved = json.load(open(file_path(), encoding="utf-8"))
        out.update(clean(saved))
    except Exception:
        pass
    return out


def clean(d):
    """Оставить только известные ключи и вернуть значения в допустимые рамки."""
    res = {}
    for k, v in (d or {}).items():
        if k not in SPEC:
            continue
        default, lo, hi, _ = SPEC[k]
        if isinstance(default, (int, float)):
            try:
                v = float(v)
            except (TypeError, ValueError):
                continue
            v = max(lo, min(hi, v))
            res[k] = int(round(v)) if isinstance(default, int) else round(v, 3)
        elif k.startswith("bg_"):
            v = str(v).strip()
            if len(v) == 7 and v.startswith("#"):
                res[k] = v.upper()
        elif k == "subtitle_highlight":
            if str(v) in COLORS:
                res[k] = str(v)
        elif k == "buddy_side":
            if str(v) in ("right", "left"):
                res[k] = str(v)
        elif k == "photo_zerek":
            if str(v) in ("outline", "shadow", "none"):
                res[k] = str(v)
    return res


def save(d):
    os.makedirs(os.path.dirname(file_path()), exist_ok=True)
    json.dump(clean(d), open(file_path(), "w", encoding="utf-8"), ensure_ascii=False, indent=1)


def get(key):
    return load()[key]


def describe(values=None):
    v = values or load()
    lines = []
    for k, (default, lo, hi, desc) in SPEC.items():
        mark = "" if v[k] == default else "  ✏️"
        lines.append(f"• {desc}: {v[k]}{mark}")
    return "\n".join(lines)
