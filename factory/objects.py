"""Библиотека объектов в стиле канала. Каждый объект ~2.4 ед. в высоту, центр в (0,0).

Чтобы добавить объект: напиши функцию и добавь её в LIBRARY.
"""
from .style import *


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


def make(name):
    f = LIBRARY.get(name, question)
    return f()
