"""Шаблоны сцен и главная сцена Shorts.

Задание (job.json):
{
  "title": "Аспан неге көк?",
  "scenes": [
    {"template": "hook", "sub": "Аспан неге көк?", "audio": "build/audio/s0.mp3", "dur": 3.2,
     "params": {"title": "Аспан неге көк?"}},
    ...
  ]
}
Шаблоны: hook, show, compare, process, fact, outro, sky_scatter.
"""
import json
import os
from .style import *
from . import objects as OBJ

register_fonts()


def zerek(emotion="happy", height=4.5):
    path = os.path.join(ASSETS, f"zerek_{emotion}.svg")
    if not os.path.exists(path):
        path = os.path.join(ASSETS, "zerek_happy.svg")
    return SVGMobject(path).scale_to_fit_height(height)


def ushkyn(height=1.2):
    u = SVGMobject(os.path.join(ASSETS, "ushkyn.svg")).scale_to_fit_height(height)
    return VGroup(glow(height * 0.35, SUN, max_op=0.6), u)


def wrap_text(s, max_chars=20, size=58, color=WHITE, max_w=8.0):
    lines = [" ".join(l) for l in wrap_words(s.split(), max_chars)]
    t = Text("\n".join(lines), font=FONT, weight=BOLD, font_size=size, color=color, line_spacing=0.9)
    if t.width > max_w:
        t.scale_to_fit_width(max_w)
    return t


def obj_with_label(name, label, scale=1.0, size=46, max_w=3.9):
    o = OBJ.make(name).scale(scale)
    g = VGroup(o)
    if label:
        g.add(label_text(label, size=size, max_w=max_w).next_to(o, DOWN, buff=0.3))
    return g


# ---------------- ПЕРЕХОДЫ ----------------
def whoosh_path():
    """Короткий звук «вжух» (синтезируется один раз)."""
    path = os.path.join(ASSETS, "whoosh.wav")
    if not os.path.exists(path):
        import wave
        sr, dur = 44100, 0.45
        n = int(sr * dur)
        rng = np.random.default_rng(1)
        noise = rng.standard_normal(n)
        t = np.linspace(0, 1, n)
        # «свист» ветра: фильтр с плавающей частотой + огибающая
        out, y, prev = np.zeros(n), 0.0, 0.0
        for i in range(n):
            a = 0.02 + 0.25 * t[i]          # фильтр открывается
            y += a * (noise[i] - y)
            out[i] = y - prev * 0.6
            prev = y
        env = np.sin(np.pi * t) ** 2
        out = out * env
        out = (out / (np.abs(out).max() + 1e-9) * 0.5 * 32767).astype(np.int16)
        with wave.open(path, "w") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr)
            w.writeframes(out.tobytes())
    return path


def tr_slide(s, rest):
    """Всё уезжает вверх — как пролистывание ленты Shorts."""
    s.play(*[m.animate.shift(UP * 16) for m in rest], run_time=0.35, rate_func=rate_functions.ease_in_cubic)


def tr_zoom(s, rest):
    """Влетаем внутрь кадра."""
    s.play(*[m.animate.scale(2.6, about_point=ORIGIN).set_opacity(0) for m in rest],
           run_time=0.4, rate_func=rate_functions.ease_in_quad)


def tr_flash(s, rest):
    """Вспышка — перед «Ойпырмай!»."""
    fl = Rectangle(width=9.4, height=16.4, stroke_width=0, fill_color=WHITE, fill_opacity=0)
    s.add(fl)
    s.play(fl.animate.set_fill(opacity=0.85), *[m.animate.scale(1.15).set_opacity(0) for m in rest],
           run_time=0.2)
    s.remove(*rest)
    s.play(fl.animate.set_fill(opacity=0), run_time=0.25)
    s.remove(fl)


def tr_spark(s, rest):
    """Фирменный: Ұшқын пролетает через экран и «стирает» сцену светящимся следом."""
    u = ushkyn(1.1).move_to(DL * 9)
    trail = VGroup(*[Line(DL * 9, DL * 9, stroke_color=c, stroke_width=w, stroke_opacity=o)
                     for c, w, o in [(SUN, 120, 0.25), (SUN, 50, 0.6), (WHITE, 14, 0.9)]])
    s.add(trail, u)
    path = Line(LEFT * 6 + DOWN * 9, RIGHT * 6 + UP * 9)
    t = ValueTracker(0)

    def upd_u(m):
        m.move_to(path.point_from_proportion(t.get_value()))

    def upd_trail(g):
        a = path.point_from_proportion(max(0, t.get_value() - 0.35))
        b = path.point_from_proportion(t.get_value())
        for ln in g:
            ln.put_start_and_end_on(a, b + 1e-3 * RIGHT)
    u.add_updater(upd_u)
    trail.add_updater(upd_trail)
    s.play(t.animate.set_value(1), *[m.animate.set_opacity(0) for m in rest],
           run_time=0.7, rate_func=rate_functions.ease_in_out_sine)
    u.clear_updaters(); trail.clear_updaters()
    s.remove(u, trail)


TRANSITIONS = {"slide": tr_slide, "zoom": tr_zoom, "flash": tr_flash, "spark": tr_spark}


def pick_transition(scenes, i):
    """Переход ПОСЛЕ сцены i. Можно задать в сценарии: "transition": "spark"."""
    if scenes[i].get("transition") in TRANSITIONS:
        return scenes[i]["transition"]
    nxt = scenes[i + 1]["template"]
    if scenes[i]["template"] == "hook":
        return "zoom"
    if nxt == "fact":
        return "flash"
    if nxt == "outro":
        return "spark"
    return "slide"


# ---------------- ШАБЛОНЫ ----------------
# Каждый шаблон: (scene, params, dur) -> (группа_на_экране, сколько_секунд_использовано)

def t_hook(s, p, dur):
    z = zerek(p.get("emotion", "thinking"), 4.6).move_to(DOWN * 0.5)
    title = title_text(p.get("title", ""), size=84).move_to(UP * 4.9)
    q = OBJ.question().scale(0.7).move_to(UP * 2.6 + RIGHT * 2.9)
    s.play(FadeIn(z, shift=UP * 1.2, scale=0.7), run_time=0.6, rate_func=rate_functions.ease_out_back)
    s.play(Write(title), FadeIn(q, scale=0.3), run_time=0.8)
    bob(z, 0.06, 1.8)
    bob(q, 0.12, 2.4, 1.0)
    return VGroup(z, title, q), 1.4


def t_show(s, p, dur):
    names = p.get("objects", ["question"])[:3]
    labels = p.get("labels", [""] * len(names))
    labels += [""] * (len(names) - len(labels))
    n = len(names)
    sc = {1: 1.7, 2: 1.15, 3: 0.95}[n]
    items = VGroup(*[obj_with_label(nm, lb, sc) for nm, lb in zip(names, labels)])
    items.arrange(DOWN, buff=0.6)
    top = p.get("title")
    grp = VGroup()
    if top:
        tt = title_text(top, size=60, color=GLOW).move_to(UP * 6.4)
        grp.add(tt)
        if items.height > 8.0:
            items.scale_to_fit_height(8.0)
        items.move_to(UP * 1.4)
    else:
        if items.height > 8.8:
            items.scale_to_fit_height(8.8)
        items.move_to(UP * 1.7)
    s.play(*( [FadeIn(grp, shift=DOWN * 0.3)] if top else []),
           LaggedStart(*[FadeIn(it, scale=0.6, shift=UP * 0.4) for it in items], lag_ratio=0.35),
           run_time=1.2, rate_func=rate_functions.ease_out_back)
    for i, it in enumerate(items):
        bob(it, 0.07, 1.5, i)
    grp.add(items)
    return grp, 1.2


def t_compare(s, p, dur):
    L, R = p.get("left", {}), p.get("right", {})
    a = obj_with_label(L.get("obj", "question"), L.get("label", ""), 0.72, 40, 3.5).move_to(LEFT * 2.25 + UP * 1.2)
    b = obj_with_label(R.get("obj", "question"), R.get("label", ""), 0.72, 40, 3.5).move_to(RIGHT * 2.25 + UP * 1.2)
    vs = Text("vs", font=FONT, weight=BOLD, font_size=56, color=SUN).move_to(UP * 3.2)
    grp = VGroup(a, b, vs)
    if p.get("title"):
        grp.add(title_text(p["title"], size=64, color=GLOW).move_to(UP * 5.6))
    s.play(FadeIn(a, shift=RIGHT * 0.8), FadeIn(b, shift=LEFT * 0.8), FadeIn(vs, scale=2),
           *([FadeIn(grp[3])] if len(grp) > 3 else []), run_time=0.9, rate_func=smooth)
    bob(a, 0.08, 1.6, 0)
    bob(b, 0.08, 1.6, 1.5)
    return grp, 0.9


def t_process(s, p, dur):
    steps = p.get("steps", [])[:3]
    items = [obj_with_label(st.get("obj", "question"), st.get("label", ""), 0.85) for st in steps]
    col = VGroup()
    for i, it in enumerate(items):
        col.add(it)
        if i < len(items) - 1:
            col.add(Arrow(UP * 0.5, DOWN * 0.5, color=SUN, stroke_width=10, max_tip_length_to_length_ratio=0.4))
    col.arrange(DOWN, buff=0.3)
    if col.height > 9:
        col.scale_to_fit_height(9)
    col.move_to(UP * 1.7)
    per = max(0.5, min(1.2, (dur - 0.5) / max(1, len(col))))
    used = 0
    for m in col:
        anim = GrowArrow(m) if isinstance(m, Arrow) else FadeIn(m, scale=0.6)
        s.play(anim, run_time=per * (0.6 if isinstance(m, Arrow) else 1))
        used += per * (0.6 if isinstance(m, Arrow) else 1)
    return col, used


def t_fact(s, p, dur):
    ex = title_text(p.get("exclaim", "Ойпырмай!"), size=90, color=SUN).move_to(UP * 6.2)
    card_t = wrap_text(p.get("text", ""), 20, 54, max_w=7.2)
    card = VGroup(RoundedRectangle(corner_radius=0.35, width=card_t.width + 0.8, height=card_t.height + 0.6,
                                   stroke_color=GLOW, stroke_width=4, fill_color=BG_BOT, fill_opacity=0.9), card_t)
    card.move_to(UP * 3.3)
    z = zerek(p.get("emotion", "surprised"), 3.8).move_to(DOWN * 0.8)
    s.play(FadeIn(z, scale=0.6, shift=UP), run_time=0.5, rate_func=rate_functions.ease_out_back)
    s.play(FadeIn(ex, scale=1.6), run_time=0.4, rate_func=rate_functions.ease_out_back)
    s.play(FadeIn(card, shift=UP * 0.4), run_time=0.5)
    bob(z, 0.06, 2.0)
    return VGroup(ex, card, z), 1.4


def t_outro(s, p, dur):
    z = zerek(p.get("emotion", "aha"), 4.0).move_to(UP * 0.9)
    u = ushkyn(1.3).move_to(UP * 3.8 + RIGHT * 1.6)
    name = title_text("Ғылым әлемі", size=96, color=WHITE).move_to(UP * 5.6)
    btn_t = Text(p.get("text", "Жазыл!"), font=FONT, weight=BOLD, font_size=60, color=INK)
    btn = VGroup(RoundedRectangle(corner_radius=0.45, width=btn_t.width + 1.0, height=1.0, stroke_width=0,
                                  fill_color=SUN, fill_opacity=1), btn_t).move_to(DOWN * 2.4)
    s.play(FadeIn(z, scale=0.6, shift=UP), Write(name), run_time=0.8)
    s.play(FadeIn(u, scale=0.2), FadeIn(btn, scale=0.5), run_time=0.5, rate_func=rate_functions.ease_out_back)
    bob(u, 0.15, 2.5)
    bob(z, 0.05, 1.8)
    btn.p_t = 0.0

    def pulse(m, dt):
        m.p_t += dt
        k = 1 + 0.04 * np.sin(5 * m.p_t)
        m.scale(k / getattr(m, "p_k", 1.0))
        m.p_k = k
    btn.add_updater(pulse)
    return VGroup(z, u, name, btn), 1.3


def t_sky_scatter(s, p, dur):
    """Специальная сцена: свет рассеивается в атмосфере."""
    ec = DOWN * 11.0
    earth = VGroup(glow(7.0, GLOW, layers=40, max_op=0.35, spread=0.2),
                   Circle(radius=7, stroke_width=0, fill_color=OCEAN, fill_opacity=1).move_to(ec),
                   Ellipse(width=3.2, height=1.1, stroke_width=0, fill_color=GREEN, fill_opacity=1).move_to(ec + UP * 6.3 + LEFT * 1.6).rotate(0.15))
    earth[0].move_to(ec)
    sc = UP * 5.8 + LEFT * 3.0
    sun = OBJ.sun().scale(0.9).move_to(sc)
    hit = ec + UP * 7.1 + RIGHT * 0.6
    ray = Line(sc, hit, stroke_width=10, color=WHITE)
    rg = Line(sc, hit, stroke_width=34, color=WHITE, stroke_opacity=0.15)
    s.play(FadeIn(earth, shift=UP), FadeIn(sun, scale=0.5), run_time=0.8)
    s.play(Create(rg), Create(ray), run_time=0.8)
    rnd = random.Random(3)
    parts = VGroup(*[Dot(hit, radius=rnd.uniform(0.05, 0.1), color=BLUE) for _ in range(36)])
    s.add(parts)
    s.play(*[d.animate.move_to(hit + rnd.uniform(1.5, 4.5) * np.array([np.cos(a), np.sin(a), 0]))
             for d, a in zip(parts, [rnd.uniform(0.1, PI - 0.1) for _ in parts])],
           run_time=1.4, rate_func=rate_functions.ease_out_cubic)
    for i, d in enumerate(parts):
        bob(d, 0.06, 1.2 + (i % 5) * 0.3, i)
    return VGroup(earth, sun, ray, rg, parts), 3.0


TEMPLATES = {"hook": t_hook, "show": t_show, "compare": t_compare, "process": t_process,
             "fact": t_fact, "outro": t_outro, "sky_scatter": t_sky_scatter}


class Short(Scene):
    def construct(self):
        job = json.load(open(os.environ.get("JOB_FILE", "build/job.json"), encoding="utf-8"))
        bg, stars = gradient_bg(), starfield()
        self.add(bg, stars)
        for i, sc in enumerate(job["scenes"]):
            dur = float(sc.get("dur", 3))
            if sc.get("audio") and os.path.exists(sc["audio"]):
                self.add_sound(sc["audio"])
            sub = karaoke_subtitle(sc.get("sub", ""), dur) if sc.get("sub") else VGroup()
            self.add_foreground_mobject(sub)
            fn = TEMPLATES.get(sc.get("template"), t_show)
            grp, used = fn(self, sc.get("params", {}), dur)
            self.wait(max(0.1, dur - used))
            # убираем всё, что появилось в сцене (кроме фона и звёзд)
            rest = [m for m in list(self.mobjects) + list(self.foreground_mobjects) if m is not bg and m is not stars]
            for m in rest:
                for f in m.get_family():
                    f.clear_updaters()
            last = i == len(job["scenes"]) - 1
            if rest:
                if last:
                    self.play(*[FadeOut(m) for m in rest], run_time=0.5)
                else:
                    kind = pick_transition(job["scenes"], i)
                    self.add_sound(whoosh_path(), gain=-12 if kind == "slide" else -9)
                    TRANSITIONS[kind](self, rest)
            self.remove(*rest)
            self.foreground_mobjects = []
        self.wait(0.3)
