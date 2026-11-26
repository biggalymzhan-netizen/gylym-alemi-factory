"""Стиль канала «Ғылым әлемі»: палитра, фон, свечение, текст."""
from manim import *
import random
import os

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
    return g


def gradient_bg(top=BG_TOP, bot=BG_BOT, n=48):
    bands = VGroup()
    h = 16.4 / n
    for i in range(n):
        c = interpolate_color(ManimColor(top), ManimColor(bot), i / (n - 1))
        bands.add(Rectangle(width=9.4, height=h + 0.02, stroke_width=0, fill_color=c,
                            fill_opacity=1).move_to(UP * (8.2 - (i + 0.5) * h)))
    return bands


def starfield(n=90, seed=1):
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


def title_text(s, size=78, color=WHITE, max_w=8.0):
    t = Text(s, font=FONT, weight=BOLD, font_size=size, color=color)
    if t.width > max_w:
        t.scale_to_fit_width(max_w)
    return t


def label_text(s, size=46, color=WHITE, max_w=3.9):
    t = Text(s, font=FONT, weight=BOLD, font_size=size, color=color)
    if t.width > max_w:
        t.scale_to_fit_width(max_w)
    return t


def bob(mob, amp=0.08, speed=1.6, phase=0.0):
    """Мягкое «дыхание» объекта — кадр никогда не стоит на месте."""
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


def karaoke_subtitle(text, duration, y=-5.3, size=50):
    """Субтитр, где слова подсвечиваются по очереди в такт речи."""
    words = text.replace("\n", " ").split()
    lines = wrap_words(words)
    rows = VGroup()
    word_mobs = []
    for line in lines:
        row = Text(" ".join(line), font=FONT, weight=BOLD, font_size=size, color=WHITE)
        k = 0
        for w in line:
            n = len(w.replace(" ", ""))
            word_mobs.append(VGroup(*row.submobjects[k:k + n]))
            k += n
        rows.add(row)
    rows.arrange(DOWN, buff=0.22)
    if rows.width > 8.2:
        rows.scale_to_fit_width(8.2)
    box = RoundedRectangle(corner_radius=0.3, width=rows.width + 0.6, height=rows.height + 0.45,
                           stroke_width=0, fill_color=INK, fill_opacity=0.72)
    grp = VGroup(box, rows).move_to(UP * y)
    # тайминг пропорционально длине слов
    lens = np.array([len(w) + 2 for w in words], dtype=float)
    starts = np.concatenate([[0], np.cumsum(lens)[:-1]]) / lens.sum() * duration * 0.92
    grp.k_t = 0.0

    def hl(m, dt):
        m.k_t += dt
        for wm, st in zip(word_mobs, starts):
            wm.set_color(SUN if m.k_t >= st else WHITE)
    grp.add_updater(hl)
    return grp
