"""Сборка библиотеки значков из Microsoft Fluent Emoji (MIT) с перекраской в палитру канала.

Запуск (нужен клон https://github.com/microsoft/fluentui-emoji):
    python tools/build_icons.py /путь/к/fluentui-emoji assets/icons
Результат: assets/icons/<slug>.svg + assets/icons/index.json (имя, ключевые слова, группа).

Перекраска сохраняет светлоту (детали и тени не пропадают), а оттенок притягивает к ближайшему
цвету палитры канала — значки выглядят «своими» рядом с Зереком.
"""
import glob
import json
import math
import os
import re
import sys

GROUPS = {"Objects", "Symbols", "Travel & Places", "Animals & Nature", "Food & Drink", "Activities",
          "Smileys & Emotion"}
# из «Люди и тело» берём только части тела и несколько людей (без вариантов цвета кожи)
BODY = {"anatomical_heart", "brain", "lungs", "tooth", "bone", "eye", "eyes", "ear", "nose", "mouth", "tongue",
        "foot", "leg", "footprints", "flexed_biceps", "mechanical_arm", "mechanical_leg", "hand_with_fingers_splayed",
        "raised_hand", "waving_hand", "thumbs_up", "baby", "child", "boy", "girl", "person", "older_person",
        "scientist", "teacher", "astronaut", "farmer", "cook", "health_worker", "person_running", "person_swimming",
        "person_walking", "person_lifting_weights", "person_in_bed", "person_taking_bath"}

# семейства оттенков палитры канала: (hex, насколько насыщенным оставлять)
FAMILIES = {
    "sun": "#FFC94A", "warm": "#FF8A3D", "coral": "#FF7A59", "red": "#F0566A", "pink": "#FF7AA8",
    "purple": "#9A7BE6", "ocean": "#2E7DD7", "blue": "#5AB8FF", "glow": "#6FD3FF", "green": "#4CC38A",
    "leaf": "#8BD450", "brown": "#B07A45",
}
INK_HUE = 270.0          # холодно-синие серые, в тон фона


def _lin(c):
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _gam(c):
    c = max(0.0, min(1.0, c))
    return 12.92 * c if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055


def hex2oklch(h):
    r, g, b = (_lin(int(h[i:i + 2], 16) / 255) for i in (1, 3, 5))
    l = 0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b
    m = 0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b
    s = 0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b
    l, m, s = (math.copysign(abs(v) ** (1 / 3), v) for v in (l, m, s))
    L = 0.2104542553 * l + 0.7936177850 * m - 0.0040720468 * s
    a = 1.9779984951 * l - 2.4285922050 * m + 0.4505937099 * s
    bb = 0.0259040371 * l + 0.7827717662 * m - 0.8086757660 * s
    return L, math.hypot(a, bb), math.degrees(math.atan2(bb, a)) % 360


def oklch2hex(L, C, H):
    a, b = C * math.cos(math.radians(H)), C * math.sin(math.radians(H))
    l = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3
    m = (L - 0.1055613458 * a - 0.0638541728 * b) ** 3
    s = (L - 0.0894841775 * a - 1.2914855480 * b) ** 3
    r = 4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s
    g = -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s
    bl = -0.0041960863 * l - 0.7034186147 * m + 1.7076147010 * s
    return "#" + "".join(f"{round(_gam(v) * 255):02X}" for v in (r, g, bl))


FAM = {k: hex2oklch(v) for k, v in FAMILIES.items()}


def hue_dist(a, b):
    d = abs(a - b) % 360
    return min(d, 360 - d)


def recolor(h):
    L, C, H = hex2oklch(h)
    if C < 0.035 or (L < 0.42 and C < 0.07):         # серые/чёрные/белые и тёмные контуры → холодные, в тон фона
        L2 = 0.24 + L * 0.74 if L < 0.35 else L     # совсем чёрное → тёмно-синее (как INK), не дыра
        return oklch2hex(L2, 0.025 if L2 < 0.9 else 0.012, INK_HUE)
    brownish = C < 0.11 and 35 < H < 85 and L < 0.72
    cand = {k: v for k, v in FAM.items() if (k == "brown") == brownish} or FAM
    fam = min(cand, key=lambda k: hue_dist(H, cand[k][2]))
    Lf, Cf, Hf = cand[fam]
    C2 = 0.55 * C + 0.45 * Cf                        # насыщенность — ближе к палитре
    H2 = Hf + max(-8, min(8, (H - Hf + 540) % 360 - 180)) * 0.3   # оттенок к палитре, лёгкий разброс
    return oklch2hex(L, C2, H2)


def slugify(name):
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


def main(src, dst):
    os.makedirs(dst, exist_ok=True)
    index, cache = [], {}
    for meta in sorted(glob.glob(os.path.join(src, "assets", "*", "metadata.json"))):
        d = json.load(open(meta, encoding="utf-8"))
        cand = slugify(d.get("cldr") or os.path.basename(os.path.dirname(meta)))
        if d.get("group") not in GROUPS and cand not in BODY:
            continue
        folder = os.path.dirname(meta)
        svgs = glob.glob(os.path.join(folder, "Flat", "*.svg")) or glob.glob(os.path.join(folder, "Default", "Flat", "*.svg"))
        if not svgs:
            continue
        name = d.get("cldr") or os.path.basename(folder)
        slug = slugify(name)
        text = open(svgs[0], encoding="utf-8").read()

        def sub(m):
            h = "#" + m.group(2).upper()
            if h not in cache:
                cache[h] = recolor(h)
            return m.group(1) + cache[h]
        text = re.sub(r'((?:fill|stroke|stop-color)=")#([0-9A-Fa-f]{6})', sub, text)
        open(os.path.join(dst, slug + ".svg"), "w", encoding="utf-8").write(text)
        index.append({"slug": slug, "name": name, "keywords": d.get("keywords", []), "group": d.get("group")})
    json.dump(index, open(os.path.join(dst, "index.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=0)
    open(os.path.join(dst, "LICENSE-fluentui-emoji.txt"), "w").write(open(os.path.join(src, "LICENSE")).read())
    print(f"значков: {len(index)}, цветов перекрашено: {len(cache)}")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
