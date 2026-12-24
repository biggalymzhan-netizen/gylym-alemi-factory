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
Шаблоны: hook, show, compare, process, fact, outro, sky_scatter, reflect, color_mix.
"""
import json
import os
from .style import *
from . import objects as OBJ
from . import media as MEDIA
from . import talk as TALK

register_fonts()
WARNINGS = []          # что завод не понял в сценарии — бот покажет автору и добавит в /дорисовать


LAYOUT = []            # замечания контроля кадра: наложения, обрезка, контраст — отдельно от WARNINGS,
                       # чтобы не ронять автотесты и не смешиваться с «завод не понял»


def warn(msg):
    if msg not in WARNINGS:
        WARNINGS.append(msg)


def layout_warn(msg):
    if msg not in LAYOUT:
        LAYOUT.append(msg)
        print("КАДР: " + msg, flush=True)        # видно в «/лог сборка»


def _sticker(svg, height):
    """Белая обводка по контуру — Зерек как наклейка поверх реального кадра."""
    o = svg.copy()
    for m in o.family_members_with_points():
        m.set_fill(WHITE, opacity=1).set_stroke(WHITE, width=4.6 * height, opacity=1)
    return o


def _shadow(svg, height):
    """Мягкая тень: несколько тёмных слоёв всё шире и прозрачнее."""
    g = VGroup()
    for w, op in ((1.5, 0.16), (3.5, 0.12), (6.0, 0.09), (9.0, 0.07), (12.5, 0.05)):
        c = svg.copy()
        for m in c.family_members_with_points():
            m.set_fill(BLACK, opacity=0.0).set_stroke(BLACK, width=w * height, opacity=op)
        g.add(c)
    core = svg.copy()
    for m in core.family_members_with_points():
        m.set_fill(BLACK, opacity=0.3).set_stroke(width=0)
    g.add(core)
    g.shift(RIGHT * 0.05 * height + DOWN * 0.07 * height)
    return g


def zerek(emotion="happy", height=4.5):
    """Зерек нужной эмоции. Говорит (рот в такт голосу), а поверх реального кадра — с обводкой или тенью."""
    path = os.path.join(ASSETS, f"zerek_{emotion}.svg")
    if not os.path.exists(path):
        emotion, path = "happy", os.path.join(ASSETS, "zerek_happy.svg")
    svg = SVGMobject(path).scale_to_fit_height(height)
    style = LOOK.get("photo_zerek", "outline") if PHOTO["on"] else "none"
    back = _sticker(svg, height) if style == "outline" else _shadow(svg, height) if style == "shadow" else None
    TALK.attach(svg, emotion, path, float(LOOK.get("talk", 1.0)))
    z = VGroup(back, svg) if back is not None else svg
    z.base_h = height
    return z


def ushkyn(height=1.2):
    u = SVGMobject(os.path.join(ASSETS, "ushkyn.svg")).scale_to_fit_height(height)
    return VGroup(glow(height * 0.35, SUN, max_op=0.6), u)


def wrap_text(s, max_chars=20, size=58, color=WHITE, max_w=8.0):
    lines = [" ".join(l) for l in wrap_words(s.split(), max_chars)]
    t = Text("\n".join(lines), font=FONT, weight=BOLD, font_size=size, color=color, line_spacing=0.9)
    if t.width > max_w:
        t.scale_to_fit_width(max_w)
    try:
        dark = ManimColor(color).to_hex().upper() == ManimColor(INK).to_hex().upper()
    except Exception:
        dark = False
    return t if dark else photo_safe(t)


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
    s.play(fl.animate.set_fill(opacity=0.45), *[m.animate.scale(1.12).set_opacity(0) for m in rest],
           run_time=0.15)
    s.remove(*rest)
    s.play(fl.animate.set_fill(opacity=0), run_time=0.18)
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


def tr_fade(s, rest):
    """Мягкое растворение."""
    s.play(*[FadeOut(m) for m in rest], run_time=0.45)


def tr_cut(s, rest):
    """Без перехода — резкая смена кадра."""
    s.remove(*rest)


TRANSITIONS = {"slide": tr_slide, "zoom": tr_zoom, "flash": tr_flash, "spark": tr_spark, "fade": tr_fade,
               "cut": tr_cut}


class _Speed:
    """Все переходы быстрее/медленнее по настройке transition_speed."""
    def __init__(self, s):
        self.s = s

    def __getattr__(self, k):
        return getattr(self.s, k)

    def play(self, *a, **kw):
        kw["run_time"] = kw.get("run_time", 1.0) / max(0.3, LOOK["transition_speed"])
        return self.s.play(*a, **kw)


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
    title = title_text(p.get("title", ""), size=LOOK["hook_title_size"]).move_to(UP * 4.9)
    q = OBJ.question().scale(0.7).move_to(UP * 2.6 + RIGHT * 2.9)
    s.play(FadeIn(z, shift=UP * 1.2, scale=0.7), run_time=0.6, rate_func=rate_functions.ease_out_back)
    s.play(Write(title), FadeIn(q, scale=0.3), run_time=0.8)
    bob(z, 0.06, 1.8)
    bob(q, 0.12, 2.4, 1.0)
    return VGroup(z, title, q), 1.4


# ---------- общие помощники v3 ----------
CONTENT_Y = 2.9        # центр зоны объектов: от −1.1 (выше Зерека и субтитров) до 6.9
CONTENT_H = 8.0        # высота зоны объектов


def buddy(s, emotion="happy"):
    """Маленький Зерек в правом нижнем углу — «рассказывает» сцену."""
    z = zerek(emotion if emotion in ("happy", "thinking", "aha", "surprised", "laugh") else "happy",
              LOOK["buddy_size"])
    side = 1 if LOOK["buddy_side"] == "right" else -1
    # стоит прямо над субтитрами (их высота зависит от размера шрифта в /вид)
    sub_top = LOOK["subtitle_y"] + (0.0106 * LOOK["subtitle_size"] * 2 + 0.63) / 2
    z.move_to(RIGHT * side * (4.2 - z.width / 2 - 0.15) + UP * (sub_top + 0.15 + z.height / 2))
    s.play(FadeIn(z, shift=LEFT * 1.2 * side), run_time=0.35, rate_func=rate_functions.ease_out_back)
    bob(z, 0.05, 2.0, 0.7)
    return z, 0.35


def cue_times(sub, labels, dur, n):
    """Когда показывать каждый объект: в момент, когда его называют в речи.
    Ищем начало подписи (первые 4 буквы слова) в тексте фразы; не нашли — равномерно."""
    text = (sub or "").lower()
    out = []
    for i in range(n):
        lb = (labels[i] if i < len(labels) else "") or ""
        t = None
        for w in lb.lower().split():
            w = "".join(ch for ch in w if ch.isalpha())[:4]
            if len(w) >= 3 and w in text:
                t = text.index(w) / max(1, len(text)) * dur * 0.95
                break
        if t is None:
            t = dur * 0.55 * i / max(1, n)
        out.append(t)
    out[0] = min(out[0], 0.2)
    for i in range(1, n):                       # строго по очереди, с зазором
        out[i] = max(out[i], out[i - 1] + 0.7)
    return out


def core_of(o):
    """Сам объект без свечения — по нему считаем размер и место."""
    parts = [m for m in o.submobjects if not getattr(m, "is_glow", False)] if isinstance(o, VGroup) else [o]
    return VGroup(*parts) if parts else o


SIZES = {"tiny": 0.4, "small": 0.6, "normal": 1.0, "big": 1.3}


def obj_live(name, label, height, size=None, max_w=7.0, scale="normal"):
    """Объект нужной высоты (без учёта свечения) + подпись + невидимая рамка для раскладки.
    scale: tiny / small / normal / big — во сколько раз меньше/больше обычного."""
    height *= SIZES.get(scale or "normal", 1.0) * LOOK["object_scale"]
    size = size or LOOK["label_size"]
    o = OBJ.make(name)
    c = core_of(o)
    k = height / max(c.height, 0.01)
    if c.width * k > height * 1.8:                 # длинные объекты (волна, луч) — по ширине
        k = height * 1.8 / c.width
    o.scale(k)
    o.shift(-core_of(o).get_center())
    OBJ.alive(name, o)
    g = VGroup(o)
    c = core_of(o)
    box_parts = [c]
    if label:
        lb = label_text(label, size=size, max_w=max_w).next_to(c, DOWN, buff=0.3)
        g.add(lb)
        box_parts.append(lb)
    bb = VGroup(*box_parts)
    frame = Rectangle(width=bb.width + 0.1, height=bb.height + 0.1, stroke_width=0, fill_opacity=0).move_to(bb)
    g.add(frame)
    g.obj, g.frame = o, frame
    return g


def place(items, center, max_h, max_w=7.4, buff=0.6):
    """Расставить объекты столбиком по их рамкам (свечение не мешает) и вписать в зону."""
    ph = VGroup(*[Rectangle(width=it.frame.width, height=it.frame.height) for it in items]).arrange(DOWN, buff=buff)
    k = min(1.0, max_h / ph.height, max_w / ph.width)
    ph.scale(k).move_to(center)
    for it, p in zip(items, ph):
        it.scale(k, about_point=it.frame.get_center())
        it.shift(p.get_center() - it.frame.get_center())
    return items


def put(it, point):
    it.shift(point - it.frame.get_center())
    return it


def wait_until(s, used, t):
    if t > used + 0.05:
        s.wait(t - used)
        return t
    return used


def t_show(s, p, dur):
    names = p.get("objects", ["question"])[:3]
    labels = (p.get("labels") or [])[:len(names)]
    labels += [""] * (len(names) - len(labels))
    n = len(names)
    h = {1: 4.6, 2: 3.2, 3: 2.3}[n]
    sizes = (p.get("sizes") or [])[:n]
    sizes += ["normal"] * (n - len(sizes))
    items = place([obj_live(nm, lb, h, scale=sz) for nm, lb, sz in zip(names, labels, sizes)],
                  UP * CONTENT_Y, CONTENT_H)
    col = VGroup(*items)
    z, used = buddy(s, p.get("emotion", "happy"))
    times = cue_times(p.get("_sub", ""), labels, dur, n)
    for i, (it, t) in enumerate(zip(items, times)):
        used = wait_until(s, used, t)
        it.save_state()
        s.play(FadeIn(it, scale=0.4, shift=UP * 0.5), run_time=0.6, rate_func=rate_functions.ease_out_back)
        used += 0.6
        bob(it, 0.07, 1.5, i)
    return VGroup(col, z), used


def t_compare(s, p, dur):
    L, R = p.get("left", {}), p.get("right", {})
    a = put(obj_live(L.get("obj", "question"), L.get("label", ""), 2.3, 50, 3.9, L.get("size")), LEFT * 2.2 + UP * 2.8)
    b = put(obj_live(R.get("obj", "question"), R.get("label", ""), 2.3, 50, 3.9, R.get("size")), RIGHT * 2.2 + UP * 2.8)
    vs = Text("vs", font=FONT, weight=BOLD, font_size=72, color=SUN).move_to(UP * 5.6)
    z, used = buddy(s, p.get("emotion", "thinking"))
    s.play(FadeIn(a, shift=RIGHT * 1.0), FadeIn(vs, scale=2), run_time=0.6, rate_func=smooth)
    used += 0.6
    bob(a, 0.08, 1.6, 0)
    t = cue_times(p.get("_sub", ""), [L.get("label", ""), R.get("label", "")], dur, 2)[1]
    used = wait_until(s, used, min(t, dur * 0.6))
    s.play(FadeIn(b, shift=LEFT * 1.0), run_time=0.6, rate_func=smooth)
    used += 0.6
    bob(b, 0.08, 1.6, 1.5)
    return VGroup(a, b, vs, z), used


def t_process(s, p, dur):
    steps = p.get("steps", [])[:3]
    labels = [st.get("label", "") for st in steps]
    items = place([obj_live(st.get("obj", "question"), st.get("label", ""), 2.0, 50, scale=st.get("size"))
                   for st in steps],
                  UP * CONTENT_Y, CONTENT_H, buff=1.4)
    arrows = []
    for a_, b_ in zip(items, items[1:]):
        top, bot = a_.frame.get_bottom(), b_.frame.get_top()
        arrows.append(Arrow(top, bot, buff=0.12, color=SUN, stroke_width=14, max_tip_length_to_length_ratio=0.45))
    col = VGroup(*items, *arrows)
    z, used = buddy(s, p.get("emotion", "happy"))
    times = cue_times(p.get("_sub", ""), labels, dur, len(items))
    for i, it in enumerate(items):
        if i > 0:
            used = wait_until(s, used, times[i] - 0.4)
            s.play(GrowArrow(arrows[i - 1]), run_time=0.4)
            used += 0.4
        else:
            used = wait_until(s, used, times[0])
        s.play(FadeIn(it, scale=0.5), run_time=0.5, rate_func=rate_functions.ease_out_back)
        used += 0.5
        bob(it, 0.06, 1.5, i)
    return VGroup(col, z), used


# ---------- свет: отражение и рассеяние ----------
RAINBOW = [CORAL, WARM, SUN, GREEN, BLUE, "#3B5BDB", PURPLE]


def beam(a, b, color=WHITE, width=12):
    core = Line(a, b, stroke_width=width, color=color)
    halo = Line(a, b, stroke_width=width * 3.5, color=color, stroke_opacity=0.18)
    return VGroup(halo, core)


def scatter_rays(center, n=14, r0=0.9, r1=3.4, seed=2, white=False):
    rnd = random.Random(seed)
    rays = VGroup()
    for i in range(n):
        ang = i * TAU / n + rnd.uniform(-0.12, 0.12)
        d = np.array([np.cos(ang), np.sin(ang), 0])
        col = WHITE if white else RAINBOW[i % len(RAINBOW)]
        rays.add(beam(center + d * r0, center + d * rnd.uniform(r0 + (r1 - r0) * 0.7, r1), col, 9))
    return rays


def particles_in(obj, name, n=5, seed=4):
    """Мелкие частицы внутри предмета (например капли в облаке) — на них и рассеивается свет."""
    core = core_of(obj)
    c, w, h = core.get_center(), core.width, core.height
    rnd = random.Random(seed)
    pts = VGroup()
    for i in range(n):
        a = i * TAU / n + rnd.uniform(-0.3, 0.3)
        r = rnd.uniform(0.15, 0.3)
        m = OBJ.make(name)
        m.scale(min(w, h) * 0.2 / max(core_of(m).height, 0.01))
        m.move_to(c + np.array([np.cos(a) * w * r, np.sin(a) * h * r, 0]))
        pts.add(m)
    return pts


def sparks_from(s, pts, reach=(1.8, 2.6)):
    """От каждой частицы отлетают 3 светящиеся искорки (форма частицы не меняется — не «звёздочка»)."""
    rnd = random.Random(11)
    sparks, moves = VGroup(), []
    for pp in pts:
        pc = pp.get_center()
        for j in range(3):
            a = rnd.uniform(0, TAU)
            d = np.array([np.cos(a), np.sin(a), 0])
            sp = VGroup(glow(0.16, GLOW, layers=8, max_op=0.9), Dot(radius=0.07, color=GLOW))  # голубые — видно на белом
            sp.move_to(pc + d * max(pp.height, 0.1) * 0.6)
            sparks.add(sp)
            moves.append(sp.animate(rate_func=rate_functions.ease_out_sine).move_to(
                pc + d * rnd.uniform(*reach)).set_opacity(0))
    s.add(sparks)
    s.play(*[pp.animate.scale(1.25) for pp in pts], run_time=0.15)
    s.play(*moves, *[pp.animate.scale(0.8) for pp in pts], run_time=0.9)
    s.remove(sparks)


def light_hit(s, obj, sun_pt, mode, ray_len=3.4, inside=None, particles=None):
    """Луч от солнца к объекту; mode='scatter' — разлетается во все стороны, 'pass' — проходит насквозь,
    'plain' — просто луч до предмета.
    inside — название мелких частиц внутри (например drop в cloud): свет рассеивается на каждой;
    particles — уже нарисованные частицы (конструктор сцен)."""
    core = core_of(obj)
    c, w = core.get_center(), core.width
    d = (c - sun_pt) / np.linalg.norm(c - sun_pt)
    hit = c - d * w * 0.35
    b1 = beam(sun_pt, hit)
    s.play(Create(b1), run_time=0.7, rate_func=rate_functions.ease_in_sine)
    out = VGroup(b1)
    if mode == "plain":
        return out
    if mode == "pass":
        b2 = beam(hit, c + d * (w * 0.5 + ray_len * 0.9))
        s.play(Create(b2), run_time=0.5, rate_func=linear)
        out.add(b2)
    else:
        flash = glow(w * 0.16, WHITE, layers=20, max_op=0.55, spread=0.9).move_to(c)
        r0 = w * 0.42
        rays = scatter_rays(c, r0=r0, r1=r0 + ray_len, white=True)   # белый свет разлетается белым
        if particles is not None:
            sparks_from(s, particles)
        elif inside and OBJ.exists(inside):
            pts = particles_in(obj, inside)
            s.play(LaggedStart(*[FadeIn(pp, scale=0.3) for pp in pts], lag_ratio=0.15), run_time=0.6)
            sparks_from(s, pts)
            out.add(pts)
        s.play(FadeIn(flash, scale=0.3), run_time=0.2)
        s.play(LaggedStart(*[Create(r) for r in rays], lag_ratio=0.05), flash.animate.scale(0.7),
               run_time=0.8)
        OBJ.pulse(flash, 0.06, 3.0)
        for i, r in enumerate(rays):
            r.add_updater(lambda m, dt, i=i: m[1].set_stroke(opacity=0.6 + 0.4 * np.sin(4 * OBJ._tick(m, dt) + i)))
        out.add(flash, rays)
    return out


def t_reflect(s, p, dur):
    """Свет и вещество. params: {"obj": "snowflake", "mode": "scatter"|"pass", "label": "..."}
    или пара: {"left": {"obj": "ice", "mode": "pass", "label": "мөлдір"},
               "right": {"obj": "snowflake", "mode": "scatter", "label": "ақ"}}"""
    z, used = buddy(s, p.get("emotion", "surprised"))
    sun = OBJ.alive("sun", OBJ.sun().scale(0.75))
    grp = VGroup(z)
    if p.get("left") and p.get("right"):
        sun.move_to(UP * 6.6)
        L, R = p["left"], p["right"]
        a = put(obj_live(L.get("obj", "ice"), L.get("label", ""), 2.1, 52, 3.9), LEFT * 2.3 + UP * 1.6)
        b = put(obj_live(R.get("obj", "snowflake"), R.get("label", ""), 2.1, 52, 3.9), RIGHT * 2.3 + UP * 1.6)
        s.play(FadeIn(sun, scale=0.4), FadeIn(a.obj, scale=0.5), FadeIn(b.obj, scale=0.5), run_time=0.6)
        used += 0.6
        la = light_hit(s, a.obj, sun.get_center() + DOWN * 0.6, L.get("mode", "pass"), 2.0)
        if L.get("label"):
            s.play(FadeIn(a[1]), run_time=0.3)
        used += 0.3 + 1.2
        used = wait_until(s, used, dur * 0.45)  # второй предмет — ко второй половине фразы
        lb = light_hit(s, b.obj, sun.get_center() + DOWN * 0.6, R.get("mode", "scatter"), 1.6)
        if R.get("label"):
            s.play(FadeIn(b[1]), run_time=0.3)
        used += 0.3 + 1.7
        grp.add(sun, a, b, la, lb)
    else:
        name = p.get("obj", "snowflake")
        o = put(obj_live(name, "", 3.8, scale=p.get("size")), UP * 2.6)
        sun.move_to(UP * 6.6 + LEFT * 2.9)
        lab = label_text(p["label"], size=60, max_w=4.2).move_to(UP * 6.6 + RIGHT * 1.8) if p.get("label") else None
        s.play(FadeIn(sun, scale=0.4), FadeIn(o.obj, scale=0.5), run_time=0.6)
        used += 0.6
        li = light_hit(s, o.obj, sun.get_center(), p.get("mode", "scatter"), 2.6, p.get("inside"))
        used += (1.7 if p.get("mode", "scatter") == "scatter" else 1.2) + (1.2 if p.get("inside") else 0)
        if lab is not None:
            s.play(FadeIn(lab, scale=1.3), run_time=0.3)
            used += 0.3
            grp.add(lab)
        grp.add(sun, o, li)
    return grp, used


def t_color_mix(s, p, dur):
    """Все цвета сливаются в белый. params: {"label": "ақ"}"""
    z, used = buddy(s, p.get("emotion", "aha"))
    c = UP * 3.2
    starts = [c + 3.1 * np.array([np.cos(a), np.sin(a), 0]) for a in np.linspace(PI * 0.12, PI * 0.88, 7)]
    beams = VGroup(*[beam(st, c, col, 10) for st, col in zip(starts, RAINBOW)])
    s.play(LaggedStart(*[Create(b) for b in beams], lag_ratio=0.12), run_time=1.1)
    white = VGroup(glow(0.75, WHITE, layers=24, max_op=0.7), Circle(radius=0.45, stroke_width=0, fill_color=WHITE,
                                                                     fill_opacity=1)).move_to(c)
    grp = VGroup(z, beams, white)
    anims = [FadeIn(white, scale=0.2), *[b.animate.set_opacity(0.3) for b in beams]]
    if p.get("label"):    # «ақ» — сразу, крупно и ярко
        lb = title_text(p["label"], size=120, color=WHITE).next_to(white, RIGHT, buff=0.6)
        anims.append(FadeIn(lb, scale=1.6))
        grp.add(lb)
    s.play(*anims, run_time=0.7)
    OBJ.pulse(white, 0.06, 3.0)
    used += 1.8
    e = OBJ.alive("eye", OBJ.eye().scale(1.8)).move_to(DOWN * 0.3)
    look = DashedLine(c + DOWN * 0.7, e.get_top() + UP * 0.15, color=WHITE, stroke_width=5, dash_length=0.2)
    used = wait_until(s, used, dur * 0.4)
    s.play(FadeIn(e, scale=0.5), Create(look), run_time=0.6)
    used += 0.6
    grp.add(e, look)
    return grp, used


# ---------- лупа: мелкое внутри большого ----------
def magnifier(R=1.35):
    ring = Circle(radius=R, stroke_color="#DDE6F2", stroke_width=16)
    rim = Circle(radius=R + 0.1, stroke_color="#8FA3BF", stroke_width=5)
    glass = Circle(radius=R, stroke_width=0, fill_color=GLOW, fill_opacity=0.12)
    glint = Arc(radius=R * 0.72, start_angle=PI * 0.55, angle=PI * 0.35, stroke_color=WHITE,
                stroke_width=8, stroke_opacity=0.7)
    handle = RoundedRectangle(corner_radius=0.16, width=0.42, height=1.9, stroke_width=0,
                              fill_color="#B07A45", fill_opacity=1)
    handle.rotate(PI / 4).move_to(np.array([1, -1, 0]) / np.sqrt(2) * (R + 1.05))
    neck = Rectangle(width=0.5, height=0.35, stroke_width=0, fill_color="#8FA3BF", fill_opacity=1)
    neck.rotate(PI / 4).move_to(np.array([1, -1, 0]) / np.sqrt(2) * (R + 0.2))
    g = VGroup(glass, handle, neck, rim, ring, glint)
    g.lens_r = R
    return g


def fill_color_of(o, default=SNOW):
    for m in core_of(o).get_family():
        if isinstance(m, VMobject) and len(m.points) and m.get_fill_opacity() > 0.5:
            return m.get_fill_color()
    return default


def tiny_field(core, inner, rest, n=22, seed=7):
    """Крошечные частицы inner по всему предмету core + 5 частиц под точкой rest (их покажет лупа)."""
    c, w, h = core.get_center(), core.width, core.height
    tiny_h = min(w, h) * 0.05                        # «очень мелкие» — едва видны
    rnd = random.Random(seed)

    def tiny_at(pt):
        m = OBJ.make(inner)
        m.scale(tiny_h / max(core_of(m).height, 0.01)).move_to(pt)
        return m
    field = VGroup(*[tiny_at(c + np.array([rnd.uniform(-0.36, 0.36) * w, rnd.uniform(-0.28, 0.28) * h, 0]))
                     for _ in range(n)])
    pattern = [(-0.17, 0.1), (0.12, 0.17), (0.0, -0.05), (-0.12, -0.18), (0.18, -0.12)]
    under = VGroup(*[tiny_at(rest + np.array([dx, dy, 0])) for dx, dy in pattern])
    for i, f in enumerate(field):          # чуть мерцают — кадр живой
        f.add_updater(lambda m, dt, i=i: m.set_opacity(0.55 + 0.45 * np.sin(3 * OBJ._tick(m, dt) + i)))
    return field, under, pattern, tiny_at


def lens_show(s, rest, under, pattern, tiny_at, fill, R=1.35, K=4.0):
    """Лупа заезжает справа сверху к точке rest, и в линзе частицы вырастают в K раз."""
    mg = magnifier(R).move_to(rest + RIGHT * 5.5 + UP * 2.5)
    s.play(mg.animate(path_arc=0.5).move_to(rest), run_time=0.9, rate_func=rate_functions.ease_out_cubic)
    disc = Circle(radius=R - 0.05, stroke_width=0, fill_color=fill, fill_opacity=1).move_to(rest)
    big = VGroup(*[tiny_at(rest + np.array([dx, dy, 0]) * K).scale(K) for dx, dy in pattern])
    grow = [Transform(u.copy(), b) for u, b in zip(under, big)]
    s.add(disc, mg)
    s.bring_to_front(mg)
    s.play(FadeIn(disc), run_time=0.15)
    s.play(*grow, run_time=0.8, rate_func=rate_functions.ease_out_back)
    s.remove(*[g.mobject for g in grow])
    s.add(big)
    s.bring_to_front(mg)
    for i, b in enumerate(big):
        bob(b, 0.04, 2.0, i)
    OBJ.drift(VGroup(disc, big, mg), 0.15, 0.9)     # лупа чуть «ведёт» по предмету
    return VGroup(disc, big, mg)


def t_magnify(s, p, dur):
    """Лупа: большой предмет (облако) с крошечными частицами (каплями) внутри; лупа наезжает,
    и в линзе частицы видны крупно. params: {"obj": "cloud", "inside": "drop", "label": "тамшы"}"""
    name = p.get("obj") if OBJ.exists(p.get("obj")) else "cloud"
    inner = p.get("inside") if OBJ.exists(p.get("inside")) else "drop"
    z, used = buddy(s, p.get("emotion", "surprised"))
    o = put(obj_live(name, "", 4.2, scale=p.get("size")), UP * 3.0)
    core = core_of(o.obj)
    c, w, h = core.get_center(), core.width, core.height
    rest = c + RIGHT * w * 0.08 + DOWN * h * 0.02    # куда встанет линза
    field, under, pattern, tiny_at = tiny_field(core, inner, rest)
    s.play(FadeIn(o.obj, scale=0.6), run_time=0.6)
    s.play(FadeIn(field), FadeIn(under), run_time=0.4)
    used += 1.0
    # лупа появляется, когда в речи звучит подпись (например «тамшы»), иначе к трети фразы
    t = cue_times(p.get("_sub", ""), ["", p.get("label", "")], dur, 2)[1]
    used = wait_until(s, used, min(max(t - 0.9, used), dur * 0.45))
    lens = lens_show(s, rest, under, pattern, tiny_at, fill_color_of(o.obj))
    used += 1.85
    grp = VGroup(o, field, under, lens, z)
    if p.get("label"):
        lb = label_text(p["label"], size=60, max_w=4.0).next_to(core, DOWN, buff=0.35)   # под облаком, на тёмном
        s.play(FadeIn(lb, scale=1.3), run_time=0.3)
        used += 0.3
        grp.add(lb)
    return grp, used


def t_fact(s, p, dur):
    ex = title_text(p.get("exclaim", "Ойпырмай!"), size=90, color=SUN).move_to(UP * 6.2)
    card_t = wrap_text(p.get("text", ""), 20, 54, max_w=7.2)
    card = VGroup(RoundedRectangle(corner_radius=0.35, width=card_t.width + 0.8, height=card_t.height + 0.6,
                                   stroke_color=GLOW, stroke_width=4, fill_color=BG_BOT, fill_opacity=0.9), card_t)
    card.move_to(UP * 3.3)
    obj = None
    if not p.get("obj") and p.get("objects"):          # агент иногда пишет objects вместо obj — понимаем оба
        p["obj"] = p["objects"][0]
    if p.get("obj") and OBJ.exists(p.get("obj")):
        z = zerek(p.get("emotion", "surprised"), 3.2).move_to(DOWN * 1.0 + RIGHT * 1.7)
        obj = put(obj_live(p["obj"], "", 2.4, scale=p.get("size")), DOWN * 0.6 + LEFT * 2.0)
    else:
        z = zerek(p.get("emotion", "surprised"), 3.8).move_to(DOWN * 0.8)
    s.play(FadeIn(z, scale=0.6, shift=UP), *([FadeIn(obj, scale=0.4)] if obj else []), run_time=0.5,
           rate_func=rate_functions.ease_out_back)
    if obj:
        bob(obj, 0.08, 1.4)
    s.play(FadeIn(ex, scale=1.6), run_time=0.4, rate_func=rate_functions.ease_out_back)
    s.play(FadeIn(card, shift=UP * 0.4), run_time=0.5)
    bob(z, 0.06, 2.0)
    # Ұшқын кружит над головой удивлённого Зерека (как нимб) — не заходит на плашку с текстом
    u = ushkyn(0.8)
    cc = z.get_top() + DOWN * z.height * 0.12
    rx, ry = z.width * 0.55, 0.35
    u.t_ = 0.0

    def orbit(m, dt):
        m.t_ += dt
        a = 1.6 * m.t_
        m.move_to(cc + np.array([rx * np.cos(a), ry * np.sin(a), 0]))
    orbit(u, 0)
    u.add_updater(orbit)
    s.add(u)
    OBJ.pulse(ex, 0.04, 4.0)
    return VGroup(ex, card, z, u, *([obj] if obj else [])), 1.4


def t_outro(s, p, dur):
    z = zerek(p.get("emotion", "aha"), 4.0).move_to(UP * 0.9)
    u = ushkyn(1.3).move_to(UP * 3.8 + RIGHT * 1.6)
    name = title_text("Ғылым әлемі", size=96, color=WHITE).move_to(UP * 5.6)
    btn_t = Text(p.get("text", "Жазыл!"), font=FONT, weight=BOLD, font_size=60, color=INK)
    btn = VGroup(RoundedRectangle(corner_radius=0.45, width=btn_t.width + 1.0, height=1.0, stroke_width=0,
                                  fill_color=SUN, fill_opacity=1), btn_t).move_to(DOWN * 2.4)
    s.play(FadeIn(z, scale=0.6, shift=UP), FadeIn(name, scale=1.2), run_time=0.5)
    s.play(FadeIn(u, scale=0.2), FadeIn(btn, scale=0.5), run_time=0.5, rate_func=rate_functions.ease_out_back)
    # Зерек машет (покачивается от «плеч»), Ұшқын кружит вокруг него
    OBJ.wobble(z, 0.09, 3.2, pivot=lambda m: m.get_bottom())
    zc, u.t_ = z.get_center(), 0.0

    def orbit(m, dt):
        m.t_ += dt
        a = 1.8 * m.t_
        m.move_to(zc + np.array([2.6 * np.cos(a), 2.4 * np.sin(a), 0]))
    u.add_updater(orbit)
    btn.p_t = 0.0

    def pulse(m, dt):
        m.p_t += dt
        k = 1 + 0.04 * np.sin(5 * m.p_t)
        m.scale(k / getattr(m, "p_k", 1.0))
        m.p_k = k
    btn.add_updater(pulse)
    return VGroup(z, u, name, btn), 1.0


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
             "fact": t_fact, "outro": t_outro, "sky_scatter": t_sky_scatter,
             "reflect": t_reflect, "color_mix": t_color_mix, "magnify": t_magnify}


def t_fallback(s, p, dur):
    """Запасная сцена, если шаблон сломался: Зерек думает, чтобы ролик всё равно собрался."""
    z = zerek("thinking", 3.6).move_to(UP * 1.6)
    q = OBJ.question().scale(0.6).move_to(UP * 4.6 + RIGHT * 2.2)
    s.play(FadeIn(z, scale=0.7), FadeIn(q, scale=0.3), run_time=0.5)
    bob(z, 0.06, 1.8)
    bob(q, 0.12, 2.4, 1.0)
    return VGroup(z, q), 0.5


FOOTAGE = {"bg": None}      # реальный кадр на весь экран в текущей сцене (для меток "mark": "bg")


def footage_params(name, p):
    """Шаблон поверх реального кадра: большой Зерек и крупные предметы закрыли бы фото —
    собираем ту же мысль конструктором: Зерек в углу, текст сверху."""
    emo = p.get("emotion")
    items = []
    if name == "hook":
        if p.get("title"):
            items.append({"id": "t", "text": p["title"], "style": "title", "pos": "top"})
        emo = emo or "thinking"
    elif name == "fact":
        items.append({"id": "e", "text": p.get("exclaim", "Ойпырмай!"), "style": "big", "color": "sun", "pos": "top"})
        if p.get("text"):
            items.append({"id": "c", "text": p["text"], "style": "card", "pos": [0.5, 0.55], "appear": "30%"})
        emo = emo or "surprised"
    elif name == "outro":
        items.append({"id": "t", "text": "Ғылым әлемі", "style": "title", "pos": "top"})
        items.append({"id": "b", "text": p.get("text", "Жазыл!"), "style": "card", "pos": [0.5, 0.5]})
        emo = emo or "aha"
    else:
        warn(f"сцена {p.get('_scene')}: шаблон «{name}» поверх реального кадра упрощён (Зерек в углу)")
    return {"zerek": {"emotion": emo or "happy", "pos": "corner"}, "items": items, "actions": [],
            "_sub": p.get("_sub", ""), "_scene": p.get("_scene")}


class Short(Scene):
    def construct(self):
        job = json.load(open(os.environ.get("JOB_FILE", "build/job.json"), encoding="utf-8"))
        MEDIA.LIB.update({str(k): v for k, v in (job.get("media_files") or {}).items()})
        bg, stars = gradient_bg(), starfield()
        stars.t = float(job.get("_t0", 0) or 0)     # кэш сцен: звёзды мерцают с того же места ролика
        self.add(bg, stars)
        single = bool(job.get("_single"))            # кэш сцен: одна сцена ролика со своим переходом
        starts = []                                  # реальная секунда начала каждой сцены — для контролёра
        for i, sc in enumerate(job["scenes"]):
            starts.append(round(float(self.renderer.time), 2))
            num = int(job.get("_index", 0)) + 1 if single else i + 1    # номер сцены в ролике
            dur = float(sc.get("dur", 3))
            if sc.get("audio") and os.path.exists(sc["audio"]):
                self.add_sound(sc["audio"])
            name = sc.get("template")
            params = dict(sc.get("params") or {})
            params["_sub"] = sc.get("sub", "")
            params["_scene"] = num
            # реальный кадр на весь экран — под всем остальным
            PHOTO["on"], FOOTAGE["bg"] = False, None
            if sc.get("media"):
                spec = dict(sc["media"]) if isinstance(sc["media"], dict) else {"id": sc["media"]}
                # метка «вот здесь» на кадре: держим её предмет в кадре (горизонтальное фото обрезается по бокам)
                marks = [x for x in (params.get("items") or []) if isinstance(x, dict)
                         and str(x.get("mark")) in ("bg", "фон") and isinstance(x.get("at"), (list, tuple))]
                if marks:
                    if not spec.get("focus"):
                        spec["focus"] = list(marks[0]["at"])[:2]
                    if str(spec.get("move", "auto")).lower() == "auto":
                        spec["move"] = "zoom-in"          # панорама увела бы предмет за край
                try:
                    f = MEDIA.FullFootage(spec.get("id"), dur=dur + 0.8, move=spec.get("move", "auto"),
                                          focus=spec.get("focus"), start=float(spec.get("from", 0) or 0),
                                          fit=spec.get("fit", "auto"))
                    self.add(f, MEDIA.vignette())
                    PHOTO["on"], FOOTAGE["bg"] = True, f
                    if name != "scene":
                        params, name = footage_params(name, params), "scene"
                except Exception as e:
                    warn(f"сцена {num}: кадр {spec.get('id')} не показался ({e})")
            sub = karaoke_subtitle(sc.get("sub", ""), dur) if sc.get("sub") else VGroup()
            self.add_foreground_mobject(sub)
            TALK.scene_start(self, sc.get("mouth") or TALK.envelope_from_text(sc.get("sub", ""), dur))
            fn = TEMPLATES.get(name, t_show)
            if name not in TEMPLATES:
                warn(f"сцена {num}: нет шаблона «{name}» — показал как «show»")
            t0 = self.renderer.time
            before = set(map(id, self.mobjects))
            try:
                fn(self, params, dur)
            except Exception as e:
                # шаблон сломался — убираем его остатки и показываем запасную сцену, ролик всё равно соберётся
                import traceback
                traceback.print_exc()
                warn(f"сцена {num} ({name}): ошибка «{e}» — показана запасная сцена")
                self.remove(*[m for m in self.mobjects if id(m) not in before and m is not sub])
                t_fallback(self, params, dur)
            used = self.renderer.time - t0          # сколько секунд реально заняла анимация
            self.wait(max(0.1, dur - used))
            TALK.scene_end()                        # рот закрыть до перехода
            # убираем всё, что появилось в сцене (кроме фона и звёзд)
            rest = [m for m in list(self.mobjects) + list(self.foreground_mobjects) if m is not bg and m is not stars]
            for m in rest:
                for f in m.get_family():
                    f.clear_updaters()
            last = bool(job.get("_last")) if single else i == len(job["scenes"]) - 1
            if rest:
                if last:
                    self.play(*[FadeOut(m) for m in rest], run_time=0.5)
                else:
                    kind = job.get("_kind") if single else pick_transition(job["scenes"], i)
                    if kind != "cut":
                        self.add_sound(whoosh_path(), gain=-12 if kind == "slide" else -9)
                    TRANSITIONS[kind](_Speed(self), rest)
            self.remove(*rest)
            self.foreground_mobjects = []
            MEDIA.close_all()
            PHOTO["on"], FOOTAGE["bg"] = False, None
        if not single or job.get("_last"):
            self.wait(0.3)
        try:
            out = os.path.join(os.environ.get("BUILD_DIR", "build"), "warnings.json")
            from . import icons as _ICONS       # значки, подобранные «по догадке», — тоже предупреждение
            json.dump(WARNINGS + _ICONS.guess_warnings(), open(out, "w", encoding="utf-8"),
                      ensure_ascii=False)
        except Exception:
            pass
        try:
            out = os.path.join(os.environ.get("BUILD_DIR", "build"), "layout.json")
            json.dump(LAYOUT, open(out, "w", encoding="utf-8"), ensure_ascii=False)
        except Exception:
            pass
        try:
            out = os.path.join(os.environ.get("BUILD_DIR", "build"), "timing.json")
            json.dump({"starts": starts, "end": round(float(self.renderer.time), 2)}, open(out, "w", encoding="utf-8"))
        except Exception:
            pass


def t_scene(s, p, dur):
    """Конструктор сцен — отдельным модулем builder.py (он пользуется помощниками отсюда)."""
    from .builder import t_scene as build
    return build(s, p, dur)


TEMPLATES["scene"] = t_scene
