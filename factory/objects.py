"""Библиотека объектов в стиле канала. Каждый объект ~2.4 ед. в высоту, центр в (0,0).

Чтобы добавить объект: напиши функцию и добавь её в LIBRARY.
"""
from .style import *
from . import icons as ICONS


def sun():
    return VGroup(glow(0.9, WARM, max_op=0.6), Circle(radius=0.9, stroke_width=0, fill_color=SUN, fill_opacity=1))


def earth():
    e = Circle(radius=1.1, stroke_width=0, fill_color=OCEAN, fill_opacity=1)
    land = VGroup(
        Ellipse(width=0.9, height=0.5, stroke_width=0, fill_color=GREEN, fill_opacity=1).move_to([-0.35, 0.4, 0]).rotate(0.4),
        Ellipse(width=0.7, height=0.9, stroke_width=0, fill_color=GREEN, fill_opacity=1).move_to([0.45, -0.2, 0]).rotate(-0.3),
        Ellipse(width=0.4, height=0.25, stroke_width=0, fill_color=GREEN, fill_opacity=1).move_to([-0.5, -0.55, 0]),
    )
    return VGroup(glow(1.1, GLOW, max_op=0.35, spread=0.5), e, land)


def moon():
    m = Circle(radius=0.9, stroke_width=0, fill_color=MIST, fill_opacity=1)
    craters = VGroup(*[Circle(radius=r, stroke_width=0, fill_color="#B9C2D6", fill_opacity=1).move_to(p)
                       for r, p in [(0.18, [-0.3, 0.3, 0]), (0.12, [0.35, 0.1, 0]), (0.22, [0.05, -0.4, 0])]])
    return VGroup(glow(0.9, MIST, max_op=0.3), m, craters)


def cloud():
    parts = [(0.55, [-0.6, -0.1]), (0.75, [0, 0.2]), (0.5, [0.65, -0.1]), (0.45, [0.3, -0.3]), (0.45, [-0.3, -0.3])]
    return VGroup(*[Circle(radius=r, stroke_width=0, fill_color=SNOW, fill_opacity=1).move_to([x, y, 0]) for r, (x, y) in parts])


def drop():
    d = VMobject(stroke_width=0, fill_color=BLUE, fill_opacity=1)
    d.set_points_smoothly([[0, 1.1, 0], [0.55, 0.05, 0], [0.5, -0.6, 0], [0, -0.9, 0], [-0.5, -0.6, 0], [-0.55, 0.05, 0], [0, 1.1, 0]])
    shine = Ellipse(width=0.18, height=0.4, stroke_width=0, fill_color=WHITE, fill_opacity=0.7).move_to([-0.22, -0.25, 0]).rotate(0.3)
    return VGroup(d, shine)


def snowflake():
    arms = VGroup()
    for a in range(6):
        arm = VGroup(Line(ORIGIN, UP * 1.1), Line(UP * 0.6, UP * 0.85 + RIGHT * 0.22), Line(UP * 0.6, UP * 0.85 + LEFT * 0.22))
        arm.set_stroke(SNOW, 9).rotate(a * PI / 3, about_point=ORIGIN)
        arms.add(arm)
    return VGroup(glow(0.6, GLOW, max_op=0.4), arms)


def atom():
    nucleus = VGroup(glow(0.28, CORAL, max_op=0.6), Circle(radius=0.28, stroke_width=0, fill_color=CORAL, fill_opacity=1))
    orbits = VGroup()
    electrons = VGroup()
    for a in (0, PI / 3, -PI / 3):
        o = Ellipse(width=2.4, height=0.8, stroke_color=GLOW, stroke_width=4).rotate(a)
        orbits.add(o)
        electrons.add(Dot(o.point_from_proportion(0.25), radius=0.09, color=SUN))
    return VGroup(orbits, nucleus, electrons)


def lightning():
    b = Polygon([0.2, 1.2, 0], [-0.55, 0, 0], [-0.05, 0, 0], [-0.3, -1.2, 0], [0.55, 0.2, 0], [0.05, 0.2, 0],
                stroke_width=0, fill_color=SUN, fill_opacity=1)
    return VGroup(glow(0.7, SUN, max_op=0.5), b)


def plant():
    stem = Line(DOWN * 1.0, UP * 0.5, stroke_color=GREEN, stroke_width=12)
    l1 = Ellipse(width=0.9, height=0.4, stroke_width=0, fill_color=GREEN, fill_opacity=1).move_to([-0.4, 0.2, 0]).rotate(0.5)
    l2 = Ellipse(width=0.9, height=0.4, stroke_width=0, fill_color="#3AA876", fill_opacity=1).move_to([0.4, 0.5, 0]).rotate(-0.5)
    pot = Polygon([-0.55, -0.8, 0], [0.55, -0.8, 0], [0.4, -1.3, 0], [-0.4, -1.3, 0], stroke_width=0, fill_color=CORAL, fill_opacity=1)
    return VGroup(stem, l1, l2, pot)


def star():
    s = Star(n=5, outer_radius=1.0, inner_radius=0.45, stroke_width=0, fill_color=SUN, fill_opacity=1)
    return VGroup(glow(0.7, SUN, max_op=0.5), s)


def magnet():
    arc = Arc(radius=0.75, start_angle=PI, angle=PI, stroke_width=46, stroke_color=CORAL)
    l = Line([-0.75, 0, 0], [-0.75, 0.8, 0], stroke_width=46, stroke_color=CORAL)
    r = Line([0.75, 0, 0], [0.75, 0.8, 0], stroke_width=46, stroke_color=CORAL)
    tl = Line([-0.75, 0.6, 0], [-0.75, 0.95, 0], stroke_width=46, stroke_color=SNOW)
    tr = Line([0.75, 0.6, 0], [0.75, 0.95, 0], stroke_width=46, stroke_color=SNOW)
    return VGroup(arc, l, r, tl, tr).move_to(ORIGIN)


def wave(freq=1.2, color=CORAL):
    w = FunctionGraph(lambda x: 0.55 * np.sin(freq * x * 2), x_range=[-1.8, 1.8], stroke_color=color, stroke_width=10)
    return VGroup(w.copy().set_stroke(width=30, opacity=0.15), w)


def wave_long():
    return wave(1.2, CORAL)


def wave_short():
    return wave(4.0, BLUE)


def thermometer():
    tube = RoundedRectangle(corner_radius=0.2, width=0.4, height=2.0, stroke_width=0, fill_color=SNOW, fill_opacity=1).shift(UP * 0.3)
    bulb = Circle(radius=0.38, stroke_width=0, fill_color=CORAL, fill_opacity=1).shift(DOWN * 0.8)
    mercury = Rectangle(width=0.16, height=1.2, stroke_width=0, fill_color=CORAL, fill_opacity=1).shift(DOWN * 0.1)
    return VGroup(tube, bulb, mercury)


def eye():
    white = Ellipse(width=2.2, height=1.2, stroke_width=0, fill_color=SNOW, fill_opacity=1)
    iris = Circle(radius=0.45, stroke_width=0, fill_color=OCEAN, fill_opacity=1)
    pupil = Circle(radius=0.2, stroke_width=0, fill_color=INK, fill_opacity=1)
    shine = Circle(radius=0.08, stroke_width=0, fill_color=WHITE, fill_opacity=1).move_to([0.12, 0.14, 0])
    return VGroup(white, iris, pupil, shine)


def light_ray():
    r = Line(LEFT * 1.6 + UP * 0.6, RIGHT * 1.6 + DOWN * 0.6, stroke_width=12, color=WHITE)
    return VGroup(r.copy().set_stroke(width=40, opacity=0.15), r)


def rainbow():
    cols = [CORAL, WARM, SUN, GREEN, BLUE, "#3B5BDB", PURPLE]
    return VGroup(*[Arc(radius=1.3 - i * 0.12, start_angle=0, angle=PI, stroke_width=9, stroke_color=c)
                    for i, c in enumerate(cols)]).move_to(ORIGIN)


def ice():
    c = RoundedRectangle(corner_radius=0.2, width=1.6, height=1.6, stroke_width=0, fill_color="#BEEBFF", fill_opacity=0.9)
    shine = Line([-0.5, 0.5, 0], [-0.1, 0.5, 0], stroke_width=8, color=WHITE)
    return VGroup(glow(0.8, GLOW, max_op=0.3), c, shine).rotate(0.15)


def fire():
    f = VMobject(stroke_width=0, fill_color=WARM, fill_opacity=1)
    f.set_points_smoothly([[0, 1.1, 0], [0.6, 0, 0], [0.45, -0.8, 0], [0, -1.0, 0], [-0.45, -0.8, 0], [-0.6, 0, 0], [0, 1.1, 0]])
    inner = f.copy().scale(0.55).set_fill(SUN).shift(DOWN * 0.3)
    return VGroup(glow(0.8, WARM, max_op=0.5), f, inner)


def question():
    return VGroup(glow(0.7, GLOW, max_op=0.4), Text("?", font=FONT, weight=BOLD, font_size=200, color=GLOW))


LIBRARY = {
    "sun": sun, "earth": earth, "moon": moon, "cloud": cloud, "drop": drop, "snowflake": snowflake,
    "atom": atom, "lightning": lightning, "plant": plant, "star": star, "magnet": magnet,
    "wave_long": wave_long, "wave_short": wave_short, "thermometer": thermometer, "eye": eye,
    "light_ray": light_ray, "rainbow": rainbow, "ice": ice, "fire": fire, "question": question,
}


_ICON_CACHE = {}


def icon(slug):
    """Значок из библиотеки (Fluent, перекрашен в цвета канала) + лёгкое свечение, чтобы читался на тёмном фоне."""
    if slug not in _ICON_CACHE:                     # SVG читаем один раз, дальше — копии (быстро при count: 30)
        _ICON_CACHE[slug] = SVGMobject(ICONS.path(slug)).scale_to_fit_height(2.0)
    svg = _ICON_CACHE[slug].copy()
    g = VGroup(glow(max(svg.width, svg.height) * 0.42, WHITE, layers=16, max_op=0.10).move_to(svg), svg)
    g.icon_slug = slug
    return g


def exists(name):
    return name in LIBRARY or bool(ICONS.resolve(name))


def make(name):
    """Свой объект по имени или значок из библиотеки ("icon:leaf" или просто английское слово)."""
    name = str(name or "")
    if name in LIBRARY:
        return LIBRARY[name]()
    slug = ICONS.resolve(name)
    if slug and os.path.exists(ICONS.path(slug)):
        try:
            return icon(slug)
        except Exception:
            pass
    return question()


# ---------------- «ЖИВЫЕ» ОБЪЕКТЫ ----------------
# Каждый объект после появления делает своё характерное действие, чтобы кадр не стоял:
# снежинка вращается, глаз моргает, облако плывёт, электроны летают по орбитам и т.д.

def _tick(m, dt):
    m.t_ = getattr(m, "t_", 0.0) + dt
    return m.t_


def pulse(mob, amp=0.05, speed=2.0, phase=0.0):
    amp *= MOTION

    def up(m, dt):
        k = 1 + amp * np.sin(speed * _tick(m, dt) + phase)
        m.scale(k / getattr(m, "pk_", 1.0))
        m.pk_ = k
    mob.add_updater(up)
    return mob


def spin(mob, speed=0.4):
    speed *= MOTION
    mob.add_updater(lambda m, dt: m.rotate(speed * dt))
    return mob


def wobble(mob, amp=0.08, speed=2.0, pivot=None):
    """Покачивание; pivot(m) -> точка опоры (по умолчанию центр)."""
    amp *= MOTION

    def up(m, dt):
        a = amp * np.sin(speed * _tick(m, dt))
        m.rotate(a - getattr(m, "pa_", 0.0), about_point=pivot(m) if pivot else m.get_center())
        m.pa_ = a
    mob.add_updater(up)
    return mob


def drift(mob, amp=0.25, speed=0.8):
    amp *= MOTION

    def up(m, dt):
        x = amp * np.sin(speed * _tick(m, dt))
        m.shift(RIGHT * (x - getattr(m, "px_", 0.0)))
        m.px_ = x
    mob.add_updater(up)
    return mob


def _blink(g):
    """Глаз моргает раз в ~2.6 с."""
    def up(m, dt):
        t = _tick(m, dt) % 2.6
        f = 1.0 if t > 0.16 else max(0.08, abs(t - 0.08) / 0.08)
        prev = getattr(m, "pf_", 1.0)
        m.stretch(f / prev, 1)
        m.pf_ = f
    g.add_updater(up)


def _atom(g):
    orbits, electrons = g[0], g[2]

    def up(m, dt):
        t = _tick(m, dt)
        for i, (o, e) in enumerate(zip(orbits, electrons)):
            e.move_to(o.point_from_proportion((0.25 + 0.35 * t + i / 3) % 1))
    electrons.add_updater(up)


def _wave(g, freq, color):
    def up(m, dt):
        t = _tick(m, dt)
        c, w = m.get_center(), m.width
        f = FunctionGraph(lambda x: 0.55 * np.sin(freq * x * 2 - 4 * t), x_range=[-1.8, 1.8],
                          stroke_color=color, stroke_width=10)
        new = VGroup(f.copy().set_stroke(width=30, opacity=0.15), f)
        new.scale_to_fit_width(w).move_to(c)
        m.become(new)
    g.add_updater(up)


def _ray(g):
    """По лучу бежит светящаяся искра."""
    line = g[1]
    spark = VGroup(glow(0.18, WHITE, layers=12, max_op=0.9), Dot(radius=0.07, color=WHITE))
    spark.move_to(line.get_start())
    g.add(spark)

    def up(m, dt):
        m.move_to(line.point_from_proportion((_tick(m, dt) * 0.7) % 1))
    spark.add_updater(up)


def _plant(g):
    top = VGroup(g[0], g[1], g[2])
    wobble(top, 0.07, 1.6, pivot=lambda m: m[0].get_start())


def _fire(g):
    for i, part in enumerate(g[1:]):
        def up(m, dt, i=i):
            k = 1 + 0.07 * np.sin(9 * _tick(m, dt) + i) + 0.03 * np.sin(23 * m.t_)
            m.stretch(k / getattr(m, "pk_", 1.0), 1, about_edge=DOWN)
            m.pk_ = k
        part.add_updater(up)


def _thermo(g):
    merc = g[2]

    def up(m, dt):
        k = 1 + 0.35 * np.sin(1.3 * _tick(m, dt))
        m.stretch(k / getattr(m, "pk_", 1.0), 1, about_edge=DOWN)
        m.pk_ = k
    merc.add_updater(up)


def _flicker(mob, base=1.0):
    def up(m, dt):
        t = _tick(m, dt)
        m.set_opacity(0.55 + 0.45 * (np.sin(13 * t) * np.sin(5 * t) > -0.3))
    mob.add_updater(up)


def _rainbow(g):
    for i, arc in enumerate(g):
        def up(m, dt, i=i):
            m.set_stroke(opacity=0.65 + 0.35 * np.sin(3 * _tick(m, dt) - i * 0.6))
        arc.add_updater(up)


def _glint(mob):
    def up(m, dt):
        m.set_stroke(opacity=max(0.0, np.sin(2.2 * _tick(m, dt))) ** 2)
    mob.add_updater(up)


ALIVE = {
    "sun": lambda g: (pulse(g[0], 0.08, 2.2), spin(g, 0.0)),
    "earth": lambda g: pulse(g[0], 0.06, 1.5),
    "moon": lambda g: pulse(g[0], 0.08, 1.2),
    "cloud": lambda g: drift(g, 0.3, 0.7),
    "drop": lambda g: wobble(g, 0.06, 2.5),
    "snowflake": lambda g: (spin(g[1], 0.45), pulse(g[0], 0.1, 2.5)),
    "atom": _atom,
    "lightning": lambda g: _flicker(g[1]),
    "plant": _plant,
    "star": lambda g: (spin(g[1], 0.3), pulse(g, 0.06, 3.0)),
    "magnet": lambda g: wobble(g, 0.04, 3.0),
    "wave_long": lambda g: _wave(g, 1.2, CORAL),
    "wave_short": lambda g: _wave(g, 4.0, BLUE),
    "thermometer": _thermo,
    "eye": _blink,
    "light_ray": _ray,
    "rainbow": _rainbow,
    "ice": lambda g: (_glint(g[2]), pulse(g[0], 0.08, 1.8)),
    "fire": _fire,
    "question": lambda g: wobble(g, 0.12, 2.2),
}


def _icon_alive(g):
    """Характерное движение значка по его имени; по умолчанию — лёгкое «дыхание»."""
    s = g.icon_slug
    has = lambda *ws: any(w in s.split("_") for w in ws)
    if has("snowflake", "gear", "atom", "cyclone", "dizzy", "recycling"):
        spin(g[1], 0.5)
    elif has("sun", "star", "glowing", "sparkles", "bulb", "gem"):
        pulse(g, 0.07, 2.4)
    elif has("cloud", "fog", "fish", "whale", "dolphin", "boat", "sailboat", "ship", "airplane", "balloon"):
        drift(g, 0.25, 0.8)
    elif has("leaf", "tree", "seedling", "herb", "tulip", "sunflower", "cactus", "plant", "clover", "flower"):
        wobble(g, 0.06, 1.6, pivot=lambda m: m.get_bottom())
    elif has("fire", "candle", "flame"):
        pulse(g, 0.06, 9.0)
    elif has("heart", "lungs"):
        pulse(g, 0.08, 6.0)
    elif has("clock", "bell", "stopwatch", "hourglass", "alarm"):
        wobble(g, 0.08, 5.0)
    elif has("butterfly", "bee", "honeybee", "bird", "bat", "eagle", "owl", "rocket", "comet", "satellite"):
        wobble(g, 0.1, 3.0)
    else:
        pulse(g, 0.035, 2.0)


def alive(name, g):
    f = ALIVE.get(name)
    if f:
        f(g)
    elif hasattr(g, "icon_slug"):
        _icon_alive(g)
    return g
