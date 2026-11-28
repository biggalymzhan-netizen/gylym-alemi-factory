"""Стиль канала «Ғылым әлемі»: палитра, фон, свечение, текст."""
from manim import *
import random
import os
from . import look as _look

LOOK = _look.load()          # общие настройки вида (/вид в боте)
MOTION = float(LOOK["motion"])
PHOTO = {"on": False}        # сцена поверх реального кадра: текстам — тёмная обводка, Зереку — белая

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASSETS = os.path.join(ROOT, "assets")

# ---- Палитра ----
BG_TOP = "#0A0F2C"
BG_BOT = "#1C2B6B"
SUN = "#FFC94A"
WARM = "#FF8A3D"
GLOW = "#6FD3FF"
BLUE = "#5AB8FF"
OCEAN = "#2E7DD7"
GREEN = "#4CC38A"
CORAL = "#FF7A59"
INK = "#14183A"
SNOW = "#F7F9FC"
MIST = "#DDE3EE"
PURPLE = "#A57BFF"
FONT = "Nunito"


def register_fonts():
    try:
        import manimpango
        manimpango.register_font(os.path.join(ASSETS, "fonts", "Nunito.ttf"))
    except Exception:
        pass


def glow(radius, color, layers=30, max_op=0.45, spread=1.6):
    """Мягкое свечение из концентрических кругов."""
    g = VGroup()
    for i in range(layers):
        r = radius * (1 + i * spread / layers)
        g.add(Circle(radius=r, stroke_width=0, fill_color=color,
                     fill_opacity=max_op / layers * 3 * (1 - i / layers) ** 1.5))
    g.is_glow = True       # свечение не учитывается при расчёте размера объекта
    return g


def gradient_bg(top=None, bot=None, n=48):
    top, bot = top or LOOK["bg_top"], bot or LOOK["bg_bottom"]
    bands = VGroup()
    h = 16.4 / n
    for i in range(n):
        c = interpolate_color(ManimColor(top), ManimColor(bot), i / (n - 1))
        bands.add(Rectangle(width=9.4, height=h + 0.02, stroke_width=0, fill_color=c,
                            fill_opacity=1).move_to(UP * (8.2 - (i + 0.5) * h)))
    return bands


def starfield(n=None, seed=1):
    n = LOOK["stars"] if n is None else n
    rnd = random.Random(seed)
    stars = VGroup()
    for _ in range(n):
        d = Dot([rnd.uniform(-4.5, 4.5), rnd.uniform(-8, 8), 0],
                radius=rnd.uniform(0.012, 0.045), color=WHITE)
        d.base_op = rnd.uniform(0.25, 0.9)
        d.phase = rnd.uniform(0, TAU)
        d.speed = rnd.uniform(1.5, 3.5)
        d.set_fill(opacity=d.base_op)
        stars.add(d)
    stars.t = 0.0

    def tw(m, dt):
        m.t += dt
        for s in m:
            s.set_fill(opacity=max(0.05, s.base_op * (0.6 + 0.4 * np.sin(s.speed * m.t + s.phase))))
    stars.add_updater(tw)
    return stars


def photo_safe(t):
    """На реальном кадре текст читается плохо — даём ему тёмную обводку под буквами."""
    if PHOTO["on"]:
        t.set_stroke(INK, width=max(6, t.height * 9), opacity=0.92, background=True)
    return t


def title_text(s, size=78, color=WHITE, max_w=8.0):
    t = Text(s, font=FONT, weight=BOLD, font_size=size, color=color)
    if t.width > max_w:
        t.scale_to_fit_width(max_w)
    return photo_safe(t)


def label_text(s, size=46, color=WHITE, max_w=3.9):
    t = Text(s, font=FONT, weight=BOLD, font_size=size, color=color)
    if t.width > max_w:
        t.scale_to_fit_width(max_w)
    return photo_safe(t)


def bob(mob, amp=0.08, speed=1.6, phase=0.0):
    """Мягкое «дыхание» объекта — кадр никогда не стоит на месте."""
    amp *= MOTION
    mob.bob_t = phase
    mob.bob_prev = 0.0

    def up(m, dt):
        m.bob_t += dt
        y = amp * np.sin(speed * m.bob_t)
        m.shift(UP * (y - m.bob_prev))
        m.bob_prev = y
    mob.add_updater(up)
    return mob


def wrap_words(words, max_chars=22):
    lines, cur = [], []
    for w in words:
        if cur and len(" ".join(cur + [w])) > max_chars:
            lines.append(cur)
            cur = [w]
        else:
            cur.append(w)
    if cur:
        lines.append(cur)
    return lines


def karaoke_subtitle(text, duration, y=None, size=None):
    """Субтитры как в Shorts: короткими кусками по 1–2 строки,
    текущее слово подсвечивается жёлтым. Кусок сменяется в такт речи."""
    y = LOOK["subtitle_y"] if y is None else y
    size = LOOK["subtitle_size"] if size is None else size
    hl = _look.COLORS.get(LOOK["subtitle_highlight"], SUN)
    per_line = max(14, int(20 * 52 / size))          # крупнее шрифт — короче строка
    words = text.replace("\n", " ").split()
    # куски не длиннее 2 строк по ~20 символов
    lines = wrap_words(words, per_line)
    chunks = [lines[i:i + 2] for i in range(0, len(lines), 2)]
    lens = np.array([len(w) + 2 for w in words], dtype=float)
    starts = np.concatenate([[0], np.cumsum(lens)[:-1]]) / lens.sum() * duration * 0.95

    grp = VGroup()
    meta = []          # (box, [слова], время_начала_куска)
    wi = 0
    for ch in chunks:
        rows = VGroup()
        wm = []
        for line in ch:
            row = Text(" ".join(line), font=FONT, weight=BOLD, font_size=size, color=WHITE)
            k = 0
            for w in line:
                n = len(w)
                wm.append(VGroup(*row.submobjects[k:k + n]))
                k += n
            rows.add(row)
        rows.arrange(DOWN, buff=0.18)
        if rows.width > 8.0:
            rows.scale_to_fit_width(8.0)
        box = RoundedRectangle(corner_radius=0.3, width=rows.width + 0.6, height=rows.height + 0.45,
                               stroke_width=0, fill_color=INK, fill_opacity=0.75)
        c = VGroup(box, rows).move_to(UP * y)
        grp.add(c)
        meta.append((box, wm, starts[wi], starts[wi:wi + len(wm)]))
        wi += len(wm)
    grp.k_t = 0.0

    def upd(m, dt):
        m.k_t += dt
        cur = 0
        for i, (_, _, st, _) in enumerate(meta):
            if m.k_t >= st:
                cur = i
        for i, (box, wm, _, wst) in enumerate(meta):
            on = i == cur
            box.set_fill(opacity=0.75 if on else 0)
            for w, t0 in zip(wm, wst):
                w.set_fill(hl if (on and m.k_t >= t0) else WHITE, opacity=1 if on else 0)
    upd(grp, 0)
    grp.add_updater(upd)
    return grp
