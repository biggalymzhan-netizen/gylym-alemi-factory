"""Конструктор сцен — шаблон "scene". Любая картинка из элементов и действий по ходу фразы.

params:
{
  "zerek": "aha" | {"emotion": "aha", "pos": "corner|left|right|center|none", "size": "small|normal|big"},
  "backdrop": "none|day|ground|sea|space|horizon",
  "items": [
    {"id": "c", "obj": "cloud" | "icon:leaf", "size": "tiny|small|normal|big|huge",
     "pos": "center|top|bottom|left|right|top-left|top-right|bottom-left|bottom-right"
            | [0.5, 0.8] (доли зоны по ширине и высоте) | "inside:c" | "left-of:c" | "right-of:c" | "above:c" | "below:c",
     "count": 1..30, "spread": "cluster|row|column|ring|rain|fill|scatter",
     "label": "подпись", "label_pos": "below|above|left|right",
     "contains": "drop",            # крошечные частицы внутри (для лупы и рассеяния света)
     "appear": "слово" | "40%" | "2с" | "start", "how": "pop|fade|grow|draw|fly-left|fly-right|fly-up|fly-down|fall",
     "motion": "auto|none|float|spin|pulse|wobble|drift|shake|fall|rise|blink|orbit:c",
     "tilt": 23},           # tilt — наклон предмета в градусах, плюс — верх вправо
    {"id": "t", "text": "Жүздеген тонна!", "style": "title|big|label|card", "color": "sun", "pos": "top"},
    {"id": "a", "arrow": ["c", "d"] | [[0.5, 0.2], [0.5, 0.8]] (можно координаты вместо id),
     "label": "...", "curved": true, "tip": false (линия без наконечника: ось, граница), "color": "sun"},
    {"id": "r", "ray": ["s", "c"], "mode": "scatter|pass|plain"}
  ],
  "actions": [
    {"at": "слово" | "60%" | "2с", "do": "show|hide|move|grow|shrink|scale|spin|shake|pulse|flash|highlight|cross|check|
             replace|split|gather|magnify|zoom|zoom-out|emotion|say|label|color",
     "id": "c", "to": позиция, "k": 1.5, "size": "big", "with": "ice", "count": 5, "value": "aha", "text": "...", "dur": 0.6}
  ]
}
Всё, что завод не понял, не роняет ролик: элемент/действие пропускается, а предупреждение уходит автору.
"""
import random
import re

from .style import *
from . import look as LK
from . import media as MEDIA
from . import objects as OBJ
from . import scenes as S

SIZE_H = {"tiny": 0.55, "small": 1.2, "normal": 2.3, "big": 3.5, "huge": 5.0}
ZONE = (-4.1, -1.15, 4.1, 7.35)          # x0, y0, x1, y1 — выше Зерека в углу и субтитров
GAP = 0.35


# ---------------- геометрия ----------------
def _leaves(m):
    if getattr(m, "is_glow", False):
        return []
    if isinstance(m, ImageMobject):
        return [m]
    if m.submobjects:
        out = []
        for sm in m.submobjects:
            out += _leaves(sm)
        return out
    return [m] if len(getattr(m, "points", [])) else []


def box(m):
    """Рамка видимой части (без свечения): x0, y0, x1, y1."""
    pts = [l.points for l in _leaves(m)]
    if not pts:
        c = m.get_center()
        return np.array([c[0], c[1], c[0], c[1]])
    a = np.vstack(pts)
    return np.array([a[:, 0].min(), a[:, 1].min(), a[:, 0].max(), a[:, 1].max()])


def dim(mob, f):
    """Анимации «притушить» видимые части (свечение не трогаем — иначе оно станет сплошным пятном)."""
    return [l.animate.set_fill(opacity=l.get_fill_opacity() * f).set_stroke(opacity=l.get_stroke_opacity() * f)
            for l in _leaves(mob) if isinstance(l, VMobject)]


def overlap(a, b):
    ox = min(a[2], b[2]) - max(a[0], b[0])
    oy = min(a[3], b[3]) - max(a[1], b[1])
    return max(0.0, ox) * max(0.0, oy)


def bcenter(b):
    return np.array([(b[0] + b[2]) / 2, (b[1] + b[3]) / 2, 0])


def bsize(b):
    return b[2] - b[0], b[3] - b[1]


def color_of(name, default=WHITE):
    if not name:
        return default
    if str(name).startswith("#") and len(str(name)) == 7:
        return str(name)
    return LK.COLORS.get(str(name).lower(), {"red": "#F0566A", "orange": WARM, "yellow": SUN, "ocean": OCEAN}
                         .get(str(name).lower(), default))


# ---------------- элемент ----------------
def sp_tilt(spec):
    """Наклон элемента из сценария, если он задан."""
    v = spec.get("tilt")
    return None if v in (None, "") else v


class Item:
    def __init__(self, spec, n):
        self.spec = spec
        self.id = str(spec.get("id") or f"_{n}")
        self.n = n
        self.kind = ("obj" if spec.get("obj") is not None else "text" if spec.get("text") is not None
                     else "media" if spec.get("media") is not None else "mark" if spec.get("mark")
                     else "arrow" if spec.get("arrow") else "ray" if spec.get("ray") else None)
        self.visual = VGroup()       # сам предмет (или его копии)
        self.copies = []             # отдельные копии при count > 1
        self.label = None
        self.label_str = ""
        self.shown = False
        self.attached = []           # элементы «внутри»/«рядом», которые едут вместе с этим
        self.host = None
        self.contains = None         # имя крошечных частиц внутри
        self.field = self.under = self.pattern = self.tiny_at = None
        self.lens_rest = None
        self.extra = VGroup()        # крестики, галочки, рамки — тоже двигаются с элементом
        self.tilt = 0                # наклон предмета в градусах (ось Земли, падающая башня)

    @property
    def mob(self):
        g = VGroup(self.visual) if isinstance(self.visual, VMobject) else Group(self.visual)
        if self.label is not None:
            g.add(self.label)
        if self.field is not None:
            g.add(self.field, self.under)
        if len(self.extra):
            g.add(self.extra)
        return g

    def box(self):
        return box(Group(self.visual, *([self.label] if self.label is not None else [])))

    def shift(self, v):
        self.mob.shift(v)
        if self.lens_rest is not None:
            self.lens_rest = self.lens_rest + v
        for a in self.attached:
            a.shift(v)


def one_object(name, height):
    o = OBJ.make(name)
    b = box(o)
    w, h = bsize(b)
    k = height / max(h, 0.01)
    if w * k > height * 1.8:                 # длинные (волна, луч) — по ширине
        k = height * 1.8 / max(w, 0.01)
    o.scale(k)
    o.shift(-bcenter(box(o)))
    o.obj_name = name
    return o


def spread_points(kind, n, h, rnd):
    """Точки для n копий размера h вокруг (0,0)."""
    if n <= 1:
        return [ORIGIN]
    if kind == "row":
        return [RIGHT * (i - (n - 1) / 2) * h * 1.15 for i in range(n)]
    if kind == "column":
        return [UP * ((n - 1) / 2 - i) * h * 1.15 for i in range(n)]
    if kind == "ring":
        r = max(h * 1.1, h * n * 1.15 / TAU)
        return [r * np.array([np.cos(i * TAU / n), np.sin(i * TAU / n), 0]) for i in range(n)]
    if kind in ("scatter", "rain", "fill"):
        w = (ZONE[2] - ZONE[0]) * (0.9 if kind != "scatter" else 0.55)
        hh = (ZONE[3] - ZONE[1]) * (0.85 if kind != "scatter" else 0.5)
        if kind == "fill":
            cols = max(1, int(np.ceil(np.sqrt(n * w / hh))))
            rows = int(np.ceil(n / cols))
            return [np.array([(i % cols - (cols - 1) / 2) * w / cols, ((rows - 1) / 2 - i // cols) * hh / rows, 0])
                    for i in range(n)]
        return [np.array([rnd.uniform(-w / 2, w / 2), rnd.uniform(-hh / 2, hh / 2), 0]) for _ in range(n)]
    # cluster — подсолнух (равномерно и плотно)
    c = h * 0.62
    return [c * np.sqrt(i + 0.5) * np.array([np.cos(i * 2.39996), np.sin(i * 2.39996), 0]) for i in range(n)]


def make_text(spec):
    st = spec.get("style", "label")
    txt = str(spec.get("text", ""))
    col = color_of(spec.get("color"), SUN if st in ("title", "big") else WHITE)
    if st == "big":
        t = S.wrap_text(txt, 12, 120, col, max_w=8.0)
    elif st == "title":
        t = S.wrap_text(txt, 14, 84, col, max_w=8.0)
    elif st == "card":
        tt = S.wrap_text(txt, 13, 54, col, max_w=6.0)          # узкая карточка легче встаёт рядом с предметом
        t = VGroup(RoundedRectangle(corner_radius=0.35, width=tt.width + 0.8, height=tt.height + 0.6,
                                    stroke_color=GLOW, stroke_width=4, fill_color=BG_BOT, fill_opacity=0.9), tt)
    else:
        t = S.wrap_text(txt, 18, LOOK["label_size"], col, max_w=7.0)
    t.shift(-t.get_center())
    return t


class Builder:
    def __init__(self, s, p, dur):
        self.s, self.p, self.dur = s, p, dur
        self.sub = (p.get("_sub") or "").lower()
        self.scene_no = p.get("_scene", "?")
        self.items, self.by_id = [], {}
        self.place_order = []
        self.z = None
        self.zoom_stack = []
        self.bubble = None
        self.t0 = s.renderer.time
        self.rnd = random.Random(5)
        self.obstacles = []
        self.audit_seen = set()

    def warn(self, msg):
        S.warn(f"сцена {self.scene_no}: {msg}")

    # ---------- время ----------
    def now(self):
        return self.s.renderer.time - self.t0

    def wait_to(self, t):
        if t > self.now() + 0.04:
            self.s.wait(t - self.now())

    def when(self, at, default=0.0):
        if at is None or at == "" or at == "start":
            return default
        if isinstance(at, (int, float)):
            return float(at)
        a = str(at).strip().lower()
        if a == "end":
            return self.dur * 0.8
        try:
            if a.replace(".", "", 1).replace(",", "", 1).isdigit():
                return float(a.replace(",", "."))
            if a.endswith("%"):
                return self.dur * float(a[:-1]) / 100
            if a.endswith(("s", "с")):
                return float(a[:-1].replace(",", "."))
        except ValueError:
            pass
        # слово из фразы: ищем начало слова (первые 4 буквы)
        for w in re.findall(r"[^\W\d_]+", a):          # «жан-жаққа» → «жан», «жаққа»
            w = w[:4]
            if len(w) >= 2 and w in self.sub:
                return self.sub.index(w) / max(1, len(self.sub)) * self.dur * 0.95
        self.warn(f"слово «{at}» не нашлось во фразе — показал по порядку")
        return None

    # ---------- Зерек и фон ----------
    def setup_zerek(self):
        spec = self.p.get("zerek", self.p.get("emotion", "happy"))
        if isinstance(spec, str):
            spec = {"emotion": spec}
        if not isinstance(spec, dict):
            spec = {}
        emo = spec.get("emotion", "happy")
        pos = spec.get("pos", "corner")
        if pos == "none":
            return
        if pos == "corner":
            self.z, _ = S.buddy(self.s, emo)
            zb = box(self.z)
            if zb[3] > ZONE[1]:                  # большой Зерек (настройка /вид) заходит в зону — обходим его
                self.obstacles.append(zb + np.array([-0.2, -0.2, 0.2, 0.2]))
            return
        h = {"small": 2.4, "normal": 3.2, "big": 4.2}.get(spec.get("size", "normal"), 3.2)
        z = S.zerek(emo, h)
        x = {"left": -2.7, "right": 2.7, "center": 0}.get(pos, 0)
        z.move_to(np.array([x, ZONE[1] + h / 2 + 0.1, 0]))
        self.s.play(FadeIn(z, shift=UP * 0.8, scale=0.8), run_time=0.4, rate_func=rate_functions.ease_out_back)
        bob(z, 0.05, 1.8)
        self.z = z
        self.obstacles.append(box(z) + np.array([-0.2, -0.2, 0.2, 0.2]))

    def backdrop(self):
        kind = self.p.get("backdrop", "none")
        g = None
        if kind == "day":
            g = Rectangle(width=9.4, height=16.4, stroke_width=0, fill_color="#5AB8FF", fill_opacity=0.35)
        elif kind == "ground":
            g = Ellipse(width=14, height=4, stroke_width=0, fill_color=GREEN, fill_opacity=1).move_to(DOWN * 1.9)
        elif kind == "sea":
            water = Rectangle(width=9.4, height=4.5, stroke_width=0, fill_color=OCEAN, fill_opacity=0.9).move_to(DOWN * 0.2)
            waves = VGroup(*[FunctionGraph(lambda x, k=k: 0.12 * np.sin(2.2 * x + k), x_range=[-4.7, 4.7],
                                           stroke_color=BLUE, stroke_width=6).shift(UP * (1.9 - k * 0.9))
                             for k in range(3)])
            g = VGroup(water, waves)
            OBJ.drift(waves, 0.3, 0.9)
        elif kind == "space":
            g = VGroup(*[Dot([self.rnd.uniform(-4.5, 4.5), self.rnd.uniform(-1, 8), 0], radius=0.03, color=WHITE)
                         for _ in range(60)])
        elif kind == "horizon":
            g = VGroup(glow(7.0, GLOW, layers=30, max_op=0.3, spread=0.2),
                       Circle(radius=7, stroke_width=0, fill_color=OCEAN, fill_opacity=1)).move_to(DOWN * 7.6)
        elif kind not in (None, "", "none"):
            self.warn(f"фон «{kind}» неизвестен")
        if g is not None:
            self.s.add(g)            # фон и звёзды уже в кадре — новый слой ляжет поверх них, под предметы

    # ---------- создание элементов ----------
    def create(self):
        for n, spec in enumerate(self.p.get("items") or []):
            if not isinstance(spec, dict):
                continue
            it = Item(spec, n)
            if it.kind is None:
                self.warn(f"элемент {it.id}: непонятно, что это (нужно obj, text, media, mark, arrow или ray)")
                continue
            try:
                if it.kind == "obj":
                    self.make_obj(it)
                elif it.kind == "text":
                    it.visual = VGroup(make_text(spec))
                elif it.kind == "media":
                    self.make_media(it)
                if it.kind in ("obj", "text") and sp_tilt(spec) is not None:
                    self.tilt_item(it, sp_tilt(spec))
            except Exception as e:
                self.warn(f"элемент {it.id}: {e}")
                continue
            self.items.append(it)
            self.by_id[it.id] = it

    def tilt_item(self, it, deg):
        """Наклонить предмет на N градусов: плюс — верх вправо. Подпись не наклоняется."""
        try:
            d = max(-90.0, min(90.0, float(deg)))
        except (TypeError, ValueError):
            self.warn(f"элемент {it.id}: наклон «{deg}» — нужно число градусов")
            return
        if abs(d) < 0.5:
            return
        it.visual.rotate(-d * DEGREES)
        it.tilt = d

    def make_obj(self, it):
        sp = it.spec
        name = str(sp.get("obj"))
        if not OBJ.exists(name):
            self.warn(f"нет предмета «{name}» — показал «?» (добавлю в /дорисовать)")
        size = sp.get("size", "normal")
        h = float(size) if isinstance(size, (int, float)) else SIZE_H.get(size, SIZE_H["normal"])
        h *= LOOK["object_scale"]
        count = max(1, min(30, int(sp.get("count", 1) or 1)))
        spread = sp.get("spread", "rain" if sp.get("motion") in ("fall", "rise") and count > 3 else "cluster")
        if count > 1 and spread == "cluster":
            h = min(h, 4.0 / np.sqrt(count) + 0.3)   # много копий — каждая меньше
        pts = spread_points(spread, count, h, self.rnd)
        for pt in pts:
            o = one_object(name, h).move_to(pt)
            it.copies.append(o)
            it.visual.add(o)
        it.name = name
        if sp.get("label"):
            it.label = label_text(str(sp["label"]), size=LOOK["label_size"], max_w=6.5)
            it.label_str = str(sp["label"])
            self.place_label(it)
        if sp.get("contains"):
            if OBJ.exists(sp["contains"]):
                it.contains = sp["contains"]
            else:
                self.warn(f"элемент {it.id}: нет частиц «{sp['contains']}»")
        it.spread = spread

    def make_media(self, it):
        """Реальное фото/видео «открыткой» на ночном фоне."""
        sp = it.spec
        n_media = sum(1 for x in self.items if x.kind == "media")
        tilt = sp.get("tilt", -2.5 if n_media % 2 == 0 else 2.5)
        it.visual = MEDIA.CardFootage(sp.get("media"), size=sp.get("size", "big"), tilt=tilt, dur=self.dur + 0.8,
                                      start=float(sp.get("from", 0) or 0), move=sp.get("move", "auto"),
                                      focus=sp.get("focus"))
        it.name = "media"
        if sp.get("label"):
            it.label = label_text(str(sp["label"]), size=LOOK["label_size"], max_w=6.5)
            it.label_str = str(sp["label"])
            self.place_label(it)

    def make_mark(self, it):
        """Пульсирующее кольцо на месте предмета в реальном кадре (+ подпись) — «вот он!»."""
        sp = it.spec
        ref = str(sp.get("mark"))
        try:
            u, v = float(sp["at"][0]), float(sp["at"][1])
        except Exception:
            u, v = 0.5, 0.5
        if ref in ("bg", "фон"):
            src = S.FOOTAGE["bg"]
        else:
            host = self.by_id.get(ref)
            src = host.visual if host is not None and host.kind == "media" else None
        if src is None or not hasattr(src, "point_of"):
            self.warn(f"метка {it.id}: нет кадра «{ref}»")
            return None
        ring = MEDIA.marker(color=color_of(sp.get("color"), SUN))
        g = VGroup(ring)

        def inside(p):          # предмет может оказаться за краем кадра (фото обрезано по вертикали) — держим в кадре
            return np.array([min(max(p[0], -4.1), 4.1), min(max(p[1], -3.0), 7.6), 0])
        p0 = src.point_of(u, v)
        if abs(p0[0]) > 4.2 or p0[1] > 7.7 or p0[1] < -3.2:
            self.warn(f"метка {it.id}: точка [{u}, {v}] за краем кадра — поставь focus кадра на этот предмет")
        p0 = inside(p0)
        ring.move_to(p0)
        if sp.get("label"):
            lb = label_text(str(sp["label"]), size=LOOK["label_size"] * 0.85, max_w=4.6)
            pill = RoundedRectangle(corner_radius=0.22, width=lb.width + 0.45, height=lb.height + 0.3,
                                    stroke_width=0, fill_color=INK, fill_opacity=0.82)
            lab = VGroup(pill, lb.move_to(pill))
            up = p0[1] + 1.4 < ZONE[3]
            lab.next_to(ring, UP if up else DOWN, buff=0.25)
            if lab.get_left()[0] < ZONE[0]:
                lab.shift(RIGHT * (ZONE[0] - lab.get_left()[0]))
            if lab.get_right()[0] > ZONE[2]:
                lab.shift(LEFT * (lab.get_right()[0] - ZONE[2]))
            g.add(lab)

        def follow(m, dt, src=src, u=u, v=v):
            p = inside(src.point_of(u, v))
            m.shift(p - m[0][2].get_center())
        g.add_updater(follow)
        return g

    def place_label(self, it):
        b = box(it.visual)
        where = it.spec.get("label_pos", "below")
        lb = it.label
        if where == "above":
            lb.move_to(np.array([bcenter(b)[0], b[3] + GAP + lb.height / 2, 0]))
        elif where == "left":
            lb.move_to(np.array([b[0] - GAP - lb.width / 2, bcenter(b)[1], 0]))
        elif where == "right":
            lb.move_to(np.array([b[2] + GAP + lb.width / 2, bcenter(b)[1], 0]))
        else:
            lb.move_to(np.array([bcenter(b)[0], b[1] - GAP - lb.height / 2, 0]))

    # ---------- раскладка ----------
    def anchor(self, pos, it=None):
        """Позиция → точка центра (или None, если «относительная» и хозяина нет)."""
        x0, y0, x1, y1 = ZONE
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        dx, dy = (x1 - x0) * 0.28, (y1 - y0) * 0.32
        names = {"center": (cx, cy), "middle": (cx, cy), "top": (cx, cy + dy), "bottom": (cx, cy - dy),
                 "left": (cx - dx, cy), "right": (cx + dx, cy), "top-left": (cx - dx, cy + dy),
                 "top-right": (cx + dx, cy + dy), "bottom-left": (cx - dx, cy - dy),
                 "bottom-right": (cx + dx, cy - dy)}
        if isinstance(pos, (list, tuple)) and len(pos) == 2:
            try:
                fx, fy = float(pos[0]), float(pos[1])
                return np.array([x0 + (x1 - x0) * fx, y0 + (y1 - y0) * fy, 0])
            except (TypeError, ValueError):
                return None
        p = str(pos).strip().lower()
        if p in names:
            return np.array([*names[p], 0])
        if ":" in p:
            rel, ref = p.split(":", 1)
            host = self.by_id.get(ref.strip()) or self.by_id.get(pos.split(":", 1)[1].strip())
            if host is None:
                self.warn(f"«{pos}»: нет элемента «{ref}»")
                return None
            hb = host.box()
            mw, mh = bsize(it.box()) if it is not None else (1, 1)
            hc = bcenter(hb)
            if rel == "inside":
                return hc
            if rel in ("left-of", "left"):
                return np.array([hb[0] - GAP - mw / 2, hc[1], 0])
            if rel in ("right-of", "right"):
                return np.array([hb[2] + GAP + mw / 2, hc[1], 0])
            if rel in ("above", "on", "over"):
                return np.array([hc[0], hb[3] + GAP + mh / 2, 0])
            if rel in ("below", "under"):
                return np.array([hc[0], hb[1] - GAP - mh / 2, 0])
            if rel == "near":
                return np.array([hb[2] + GAP + mw / 2, hc[1], 0]) if hb[2] + mw < ZONE[2] else \
                    np.array([hb[0] - GAP - mw / 2, hc[1], 0])
        self.warn(f"позиция «{pos}» непонятна — поставил автоматически")
        return None

    def layout(self):
        placeable = [it for it in self.items if it.kind in ("obj", "text", "media")]
        absolute, relative, auto = [], [], []
        for it in placeable:
            pos = it.spec.get("pos")
            if pos is None:
                auto.append(it)
            elif isinstance(pos, str) and ":" in pos:
                relative.append(it)
            else:
                absolute.append(it)
        for it in absolute:
            pt = self.anchor(it.spec.get("pos"), it)
            if pt is None:
                auto.append(it)
            else:
                it.shift(pt - bcenter(it.box()))
                it.placed = True
                self.place_order.append(it)
        self.auto_layout(auto)
        # относительные позиции — от уже расставленных хозяев (до 3 проходов: хозяин сам может быть относительным)
        pending = relative
        for _ in range(3):
            left = []
            for it in pending:
                rel, ref = [x.strip() for x in it.spec["pos"].split(":", 1)]
                host = self.by_id.get(ref)
                if host is None:
                    self.warn(f"элемент {it.id}: «{it.spec['pos']}» — нет элемента «{ref}»")
                    self.auto_layout([it])
                    continue
                if not getattr(host, "placed", False):
                    left.append(it)
                    continue
                if rel.lower() == "inside":
                    self.put_inside(it, host)
                else:
                    pt = self.anchor(it.spec["pos"], it)
                    if pt is None:
                        self.auto_layout([it])
                        continue
                    it.shift(pt - bcenter(it.box()))
                    host.attached.append(it)
                    it.host = host
                it.placed = True
                self.place_order.append(it)
            pending = left
            if not pending:
                break
        if pending:
            self.auto_layout(pending)
        self.untangle()
        for it in placeable:
            self.clamp(it)
        # частицы внутри — после окончательной раскладки
        for it in self.items:
            if it.contains:
                self.make_field(it, it.contains)

    def make_field(self, it, name):
        core = VGroup(*[S.core_of(o) for o in it.copies]) if it.copies else it.visual
        b = box(core)
        rest = bcenter(b) + RIGHT * (b[2] - b[0]) * 0.08
        it.contains = name
        it.field, it.under, it.pattern, it.tiny_at = S.tiny_field(core, name, rest)
        it.lens_rest, it.fill = rest, S.fill_color_of(core)

    def auto_layout(self, auto):
        """Без позиции: тексты — сверху, предметы — в ряд или столбиком посередине."""
        if not auto:
            return
        taken_top = max([it.box()[3] for it in self.items if getattr(it, "placed", False)] + [ZONE[1]])
        texts = [it for it in auto if it.kind == "text"]
        objs = [it for it in auto if it.kind == "obj"]
        y = ZONE[3] - 0.3
        for it in texts:
            b = it.box()
            it.shift(np.array([0, y - bsize(b)[1] / 2, 0]) - bcenter(b))
            y -= bsize(b)[1] + GAP
            it.placed = True
            self.place_order.append(it)
        if not objs:
            return
        top = y if texts else ZONE[3]
        zone = (ZONE[0], ZONE[1], ZONE[2], top)
        sizes = [bsize(it.box()) for it in objs]
        zw, zh = zone[2] - zone[0], zone[3] - zone[1]
        row_w = sum(w for w, _ in sizes) + GAP * 2 * (len(objs) - 1)
        col_h = sum(h for _, h in sizes) + GAP * 2 * (len(objs) - 1)
        horizontal = row_w <= zw * 0.95 or (row_w / zw) < (col_h / zh)
        total = row_w if horizontal else col_h
        k = min(1.0, (zw * 0.95 if horizontal else zh * 0.95) / max(total, 0.01))
        if k < 1.0:
            for it in objs:
                it.mob.scale(k, about_point=bcenter(it.box()))
            sizes = [bsize(it.box()) for it in objs]
            total *= k
        cx, cy = (zone[0] + zone[2]) / 2, (zone[1] + zone[3]) / 2
        cur = (cx - total / 2) if horizontal else (cy + total / 2)
        for it, (w, h) in zip(objs, sizes):
            if horizontal:
                pt = np.array([cur + w / 2, cy, 0])
                cur += w + GAP * 2
            else:
                pt = np.array([cx, cur - h / 2, 0])
                cur -= h + GAP * 2
            it.shift(pt - bcenter(it.box()))
            it.placed = True
            self.place_order.append(it)

    def put_inside(self, it, host):
        hb = host.box()
        w, h = bsize(hb)
        if it.copies and len(it.copies) > 1:
            # много мелких внутри хозяина — равномерно по его рамке
            rnd = random.Random(3)
            for o in it.copies:
                o.move_to(np.array([rnd.uniform(hb[0] + w * 0.2, hb[2] - w * 0.2),
                                    rnd.uniform(hb[1] + h * 0.25, hb[3] - h * 0.25), 0]))
            if it.label is not None:
                self.place_label(it)
        else:
            mw, mh = bsize(it.box())
            k = min(1.0, w * 0.5 / max(mw, 0.01), h * 0.5 / max(mh, 0.01))
            if k < 1:
                it.mob.scale(k)
            it.shift(bcenter(hb) - bcenter(it.box()))
        host.attached.append(it)
        it.host = host
        it.inside = True

    def untangle(self):
        """Жадная раскладка без наложений: кто поставлен раньше — тот главнее; остальные ищут ближайшее свободное место
        (не на Зереке, не на субтитрах, не на других элементах). «Внутри» и привязанные едут вместе с хозяином."""
        taken = [ob for ob in self.obstacles]
        for it in self.place_order:
            if getattr(it, "inside", False):
                continue
            self.clamp(it)
            want = bcenter(it.box())
            for attempt in range(5):
                if sum(overlap(it.box(), t) for t in taken) <= 0.01:
                    break
                c = self.best_spot(it, want, taken)
                it.shift(c - bcenter(it.box()))
                self.clamp(it)
                if sum(overlap(it.box(), t) for t in taken) <= 0.01:
                    break
                # места нет — чуть уменьшаем элемент (вместе с тем, что внутри него) и ищем снова
                c = bcenter(it.box())
                it.mob.scale(0.85, about_point=c)
                for x in it.attached:
                    if getattr(x, "inside", False):
                        x.mob.scale(0.85, about_point=c)
            taken.append(it.box() + np.array([-0.12, -0.12, 0.12, 0.12]))

    def best_spot(self, it, want, taken):
        """Ближайшая к want точка, где рамка элемента ни с чем не пересекается (или пересекается меньше всего)."""
        w, h = bsize(it.box())
        best, best_cost = want, None
        for r in [0] + [0.4 * k for k in range(1, 16)]:
            for k in range(16 if r else 1):
                a = k * TAU / 16
                c = want + r * np.array([np.cos(a), np.sin(a), 0])
                # не выходить за зону
                c[0] = min(max(c[0], ZONE[0] + w / 2), ZONE[2] - w / 2)
                c[1] = min(max(c[1], ZONE[1] + h / 2), ZONE[3] - h / 2)
                bx = np.array([c[0] - w / 2, c[1] - h / 2, c[0] + w / 2, c[1] + h / 2])
                cost = sum(overlap(bx, t) for t in taken) * 10 + np.linalg.norm(c - want) * 0.05
                if best_cost is None or cost < best_cost:
                    best, best_cost = c, cost
            if best_cost is not None and best_cost < 1.0 and r > 0:
                # свободное место нашли на этом радиусе — ближе уже не будет
                if sum(overlap(np.array([best[0] - w / 2, best[1] - h / 2, best[0] + w / 2, best[1] + h / 2]), t)
                       for t in taken) < 0.01:
                    break
        return best

    def clamp(self, it):
        if getattr(it, "inside", False):
            return
        b = it.box()
        w, h = bsize(b)
        zw, zh = ZONE[2] - ZONE[0], ZONE[3] - ZONE[1]
        k = min(1.0, zw / max(w, 0.01), zh / max(h, 0.01))
        if k < 1.0:
            c = bcenter(b)
            it.mob.scale(k * 0.98, about_point=c)
            for a in it.attached:
                a.mob.scale(k * 0.98, about_point=c)
            b = it.box()
        v = np.zeros(3)
        if b[0] < ZONE[0]:
            v[0] = ZONE[0] - b[0]
        elif b[2] > ZONE[2]:
            v[0] = ZONE[2] - b[2]
        if b[1] < ZONE[1]:
            v[1] = ZONE[1] - b[1]
        elif b[3] > ZONE[3]:
            v[1] = ZONE[3] - b[3]
        if np.any(v):
            it.shift(v)

    # ---------- появление и движение ----------
    def appear(self, it):
        if it.shown:
            return
        how = it.spec.get("how") or ("pop" if it.kind == "obj" else "fade")
        s = self.s
        if it.kind in ("arrow", "ray"):
            return self.draw_link(it)
        if it.kind == "mark":
            g = self.make_mark(it)
            if g is not None:
                it.visual = g
                self.s.play(FadeIn(g, scale=0.5), run_time=0.4, rate_func=rate_functions.ease_out_back)
            it.shown = True
            return
        if it.kind == "media" and how in ("draw", "grow"):
            how = "pop"
        m = it.mob
        st = it.spec.get("style")
        if it.kind == "text" and st in ("title", "big") and not it.spec.get("how"):
            how = "pop"
        anims = {
            "pop": lambda: FadeIn(m, scale=0.4),
            "fade": lambda: FadeIn(m),
            "grow": lambda: GrowFromCenter(m),
            "draw": lambda: DrawBorderThenFill(m) if it.kind == "obj" else Write(m),
            "fly-left": lambda: FadeIn(m, shift=RIGHT * 3),
            "fly-right": lambda: FadeIn(m, shift=LEFT * 3),
            "fly-up": lambda: FadeIn(m, shift=UP * 3),
            "fly-down": lambda: FadeIn(m, shift=DOWN * 3),
            "fall": lambda: FadeIn(m, shift=DOWN * 4),
        }
        a = anims.get(how, anims["pop"])()
        rf = rate_functions.ease_out_back if how in ("pop", "fall") else smooth
        s.play(a, run_time=0.55 if len(self.items) <= 3 else 0.38, rate_func=rf)
        it.shown = True
        self.motion(it)

    def motion(self, it):
        mo = str(it.spec.get("motion", "auto")).lower()
        if it.kind == "text":
            if mo in ("pulse", "auto") and it.spec.get("style") in ("title", "big"):
                OBJ.pulse(it.visual, 0.04, 4.0)
            return
        if it.kind == "media":
            if mo not in ("none", "spin", "shake", "blink", "fall", "rise"):
                bob(it.visual, 0.05, 1.1, it.n)
            return
        if it.kind != "obj":
            return
        if mo == "none":
            return
        if mo == "auto":
            for i, o in enumerate(it.copies):
                OBJ.alive(getattr(o, "obj_name", ""), o)
                if len(it.copies) > 1:
                    bob(o, 0.05, 1.8, i * 0.7)
            if len(it.copies) == 1 and not getattr(it, "inside", False):
                bob(it.visual, 0.07, 1.5, it.n)
            return
        if mo == "float":
            bob(it.visual, 0.14, 1.4, it.n)
        elif mo == "spin":
            for o in it.copies:
                OBJ.spin(o, 0.8)
        elif mo == "pulse":
            OBJ.pulse(it.visual, 0.08, 3.0)
        elif mo == "wobble":
            for o in it.copies:
                OBJ.wobble(o, 0.12, 2.5)
        elif mo == "drift":
            OBJ.drift(it.visual, 0.4, 0.8)
        elif mo == "shake":
            for o in it.copies:
                OBJ.wobble(o, 0.06, 14.0)
        elif mo == "blink":
            leaves = [(l, l.get_fill_opacity(), l.get_stroke_opacity()) for l in _leaves(it.visual)]

            def blink(m, dt, leaves=leaves):
                f = 0.45 + 0.55 * abs(np.sin(3 * OBJ._tick(m, dt)))
                for l, fo, so in leaves:
                    l.set_fill(opacity=fo * f)
                    l.set_stroke(opacity=so * f)
            it.visual.add_updater(blink)
        elif mo in ("fall", "rise"):
            sign = -1 if mo == "fall" else 1
            if it.host is not None and getattr(it, "inside", False):
                hb = it.host.box()              # внутри хозяина — падают/поднимаются в его рамке
                lo, hi = hb[1], hb[3]
            else:                               # снаружи — от своего места до края зоны
                ib = it.box()
                lo, hi = (ZONE[1] - 0.3, ib[3]) if sign < 0 else (ib[1], ZONE[3] + 0.3)
            for i, o in enumerate(it.copies):
                o.v_ = (1.6 + (i % 3) * 0.35) * MOTION

                def up(m, dt, lo=lo, hi=hi):
                    m.shift(UP * sign * m.v_ * dt)
                    y = m.get_center()[1]
                    if sign < 0 and y < lo:
                        m.shift(UP * (hi - lo))
                    elif sign > 0 and y > hi:
                        m.shift(DOWN * (hi - lo))
                o.add_updater(up)
        elif mo.startswith("orbit"):
            ref = mo.split(":", 1)[1] if ":" in mo else ""
            host = self.by_id.get(ref.strip())
            if host is None:
                self.warn(f"элемент {it.id}: orbit без хозяина")
                return
            c = bcenter(host.box())
            r = max(0.8, np.linalg.norm(bcenter(it.box()) - c))
            it.visual.t_ = np.arctan2(*(bcenter(it.box()) - c)[[1, 0]])

            def orb(m, dt, c=c, r=r):
                m.t_ += dt * 1.2 * MOTION
                m.move_to(c + r * np.array([np.cos(m.t_), np.sin(m.t_), 0]))
            it.visual.add_updater(orb)
        else:
            self.warn(f"элемент {it.id}: движение «{mo}» неизвестно")

    def arrow_end(self, e):
        """Конец стрелки: id элемента или координаты [x, y] в долях зоны."""
        if isinstance(e, (list, tuple)) and len(e) == 2:
            return self.anchor(list(e))
        return self.by_id.get(str(e))

    def endpoints(self, a, b):
        ba, bb = a.box(), b.box()
        ca, cb = bcenter(ba), bcenter(bb)

        def clip(bx, c, d):
            # точка на краю рамки bx по лучу из центра c в направлении d
            t = []
            for i, (lo, hi) in enumerate(((bx[0], bx[2]), (bx[1], bx[3]))):
                if abs(d[i]) > 1e-6:
                    t.append(((hi if d[i] > 0 else lo) - c[i]) / d[i])
            return c + d * (min(t) if t else 0)
        d = cb - ca
        d = d / (np.linalg.norm(d) or 1)
        return clip(ba, ca, d) + d * 0.15, clip(bb, cb, -d) - d * 0.15

    def draw_link(self, it):
        s = self.s
        if it.kind == "arrow":
            ids = it.spec.get("arrow") or []
            ends = [self.arrow_end(e) for e in ids] if len(ids) == 2 else []
            if len(ends) != 2 or any(e is None for e in ends):
                self.warn(f"стрелка {it.id}: нужны два элемента или координаты вида [0.5, 0.8]")
                it.shown = True
                return
            a, b = ends
            for x in (a, b):
                if isinstance(x, Item) and not x.shown:
                    self.appear(x)
            if isinstance(a, Item) and isinstance(b, Item):
                p0, p1 = self.endpoints(a, b)
            else:   # хотя бы один конец — точка на экране: от края предмета не отступаем
                p0 = bcenter(a.box()) if isinstance(a, Item) else a
                p1 = bcenter(b.box()) if isinstance(b, Item) else b
            col = color_of(it.spec.get("color"), SUN)
            if it.spec.get("curved"):
                ar = CurvedArrow(p0, p1, angle=-PI / 3, color=col, stroke_width=10)
            elif it.spec.get("tip") is False:      # просто линия: ось вращения, граница, уровень
                ar = Line(p0, p1, color=col, stroke_width=10)
            else:
                ar = Arrow(p0, p1, buff=0, color=col, stroke_width=12, max_tip_length_to_length_ratio=0.3)
            it.visual = VGroup(ar)
            anims = [Create(ar) if it.spec.get("curved") or it.spec.get("tip") is False else GrowArrow(ar)]
            if it.spec.get("label"):
                mid = (p0 + p1) / 2
                n = np.array([-(p1 - p0)[1], (p1 - p0)[0], 0])
                n = n / (np.linalg.norm(n) or 1)
                it.label = label_text(str(it.spec["label"]), size=46, max_w=3.6).move_to(mid + n * 0.55)
                it.label_str = str(it.spec["label"])
                anims.append(FadeIn(it.label))
            s.play(*anims, run_time=0.55)
        else:
            ids = it.spec.get("ray") or []
            if len(ids) != 2 or ids[1] not in self.by_id:
                self.warn(f"луч {it.id}: нужны «откуда» и «куда»")
                it.shown = True
                return
            tgt = self.by_id[ids[1]]
            if not tgt.shown:
                self.appear(tgt)
            src = self.by_id.get(ids[0])
            if src is None:
                # «солнце» по умолчанию — в верхнем левом углу
                sun = OBJ.alive("sun", OBJ.sun().scale(0.7)).move_to(np.array([ZONE[0] + 1.0, ZONE[3] - 0.8, 0]))
                s.play(FadeIn(sun, scale=0.4), run_time=0.4)
                from_pt = sun.get_center()
                it.extra.add(sun)
            else:
                if not src.shown:
                    self.appear(src)
                from_pt = bcenter(src.box())
            core = VGroup(*[S.core_of(o) for o in tgt.copies]) if tgt.copies else tgt.visual
            parts = None
            if tgt.contains and tgt.under is not None:
                parts = tgt.under
            mode = it.spec.get("mode", "scatter")
            if mode not in ("scatter", "pass", "plain"):
                self.warn(f"луч {it.id}: режим «{mode}» неизвестен — scatter")
                mode = "scatter"
            it.visual = S.light_hit(s, core, from_pt, mode, 2.4, particles=parts)
        it.shown = True

    # ---------- действия ----------
    def act(self, a):
        do = str(a.get("do", "")).lower()
        it = self.by_id.get(str(a.get("id", "")))
        s = self.s
        rt = max(0.2, min(3.0, float(a.get("dur", 0.6) or 0.6)))
        need = do not in ("emotion", "say", "zoom-out")
        if need and it is None:
            self.warn(f"действие «{do}»: нет элемента «{a.get('id')}»")
            return
        if it is not None and do not in ("show",) and not it.shown:
            self.appear(it)
        if do == "show":
            self.appear(it)
        elif do == "hide":
            s.play(FadeOut(it.mob), run_time=rt)
            s.remove(it.mob)
            it.shown = False
        elif do == "move":
            pt = self.anchor(a.get("to", "center"), it)
            if pt is None:
                return
            mine = {id(it)} | {id(x) for x in it.attached}
            taken = list(self.obstacles) + [x.box() for x in self.items
                                            if x.shown and id(x) not in mine and x.kind in ("obj", "text", "media")]
            pt = self.best_spot(it, pt, taken)
            v = pt - bcenter(it.box())
            group = VGroup(it.mob, *[x.mob for x in it.attached])
            s.play(group.animate.shift(v), run_time=rt, rate_func=smooth)
            if it.lens_rest is not None:
                it.lens_rest = it.lens_rest + v
        elif do in ("grow", "shrink", "scale"):
            if a.get("size") in SIZE_H:
                k = SIZE_H[a["size"]] * LOOK["object_scale"] / max(bsize(it.box())[1], 0.01)
            else:
                k = float(a.get("k", 1.5 if do == "grow" else 0.6 if do == "shrink" else 1.0))
            k = max(0.1, min(4.0, k))
            c = bcenter(it.box())
            s.play(VGroup(it.mob, *[x.mob for x in it.attached]).animate.scale(k, about_point=c), run_time=rt)
        elif do == "spin":
            s.play(Rotate(it.visual, angle=TAU * float(a.get("turns", 1))), run_time=max(rt, 0.8))
        elif do == "shake":
            s.play(Wiggle(it.mob, scale_value=1.1, rotation_angle=0.08 * TAU), run_time=max(rt, 0.6))
        elif do == "pulse":
            s.play(it.mob.animate(rate_func=there_and_back).scale(1.25), run_time=rt)
        elif do == "flash":
            c = bcenter(it.box())
            w, h = bsize(it.box())
            g = glow(max(w, h) * 0.45, WHITE, layers=20, max_op=0.8).move_to(c)
            s.play(FadeIn(g, scale=0.3), Flash(c, color=SUN, line_length=0.5, flash_radius=max(w, h) * 0.6,
                                                num_lines=12), run_time=max(rt, 0.5))
            s.play(FadeOut(g), run_time=0.3)
        elif do == "highlight":
            b = it.box()
            w, h = bsize(b)
            ring = Ellipse(width=w + 0.6, height=h + 0.6, stroke_color=SUN, stroke_width=8).move_to(bcenter(b))
            s.play(Create(ring), run_time=rt)
            it.extra.add(ring)
        elif do == "cross":
            b = it.box() + np.array([-0.15, -0.15, 0.15, 0.15])
            x = VGroup(Line([b[0], b[1], 0], [b[2], b[3], 0]), Line([b[0], b[3], 0], [b[2], b[1], 0]))
            x.set_stroke("#F0566A", 14)
            s.play(Create(x), *dim(it.visual, 0.55), run_time=rt)
            it.extra.add(x)
        elif do == "check":
            b = it.box()
            r = max(0.5, min(1.0, bsize(b)[1] * 0.3))
            c = np.array([b[2], b[3], 0])
            mark = VGroup(Circle(radius=r, stroke_width=0, fill_color=GREEN, fill_opacity=1),
                          VMobject(stroke_color=WHITE, stroke_width=12).set_points_as_corners(
                              [[-0.45 * r, 0, 0], [-0.1 * r, -0.38 * r, 0], [0.5 * r, 0.35 * r, 0]])).move_to(c)
            s.play(FadeIn(mark, scale=0.3), run_time=rt, rate_func=rate_functions.ease_out_back)
            it.extra.add(mark)
        elif do in ("replace", "split", "gather", "magnify") and it.kind != "obj":
            self.warn(f"«{do}» работает только с предметами (obj), а {it.id} — {it.kind}")
        elif do == "replace":
            name = str(a.get("with", ""))
            if not OBJ.exists(name):
                self.warn(f"replace: нет предмета «{name}»")
                return
            old = it.visual
            h = bsize(box(old))[1] if len(it.copies) == 1 else bsize(box(it.copies[0]))[1]
            new = VGroup(*[one_object(name, h).move_to(bcenter(box(o))) for o in it.copies])
            c = bcenter(box(old))
            # превращение: старое сжимается, новое «выскакивает», искорки вокруг
            s.play(FadeOut(old, scale=0.4), FadeIn(new, scale=0.4),
                   Flash(c, color=SUN, line_length=0.4, flash_radius=h * 0.7, num_lines=10),
                   run_time=max(rt, 0.7), rate_func=rate_functions.ease_out_back)
            s.remove(old)
            it.visual, it.copies, it.name = new, list(new), name
            for o in new:
                o.obj_name = name
            self.motion(it)
        elif do == "split":
            n = max(2, min(20, int(a.get("count", 5))))
            c = bcenter(it.box())
            h = bsize(box(it.copies[0]))[1] * 0.55
            pts = spread_points(a.get("spread", "cluster"), n, h, self.rnd)
            # вся «россыпь» должна поместиться в кадр
            xs = [c[0] + p[0] for p in pts]
            ys = [c[1] + p[1] for p in pts]
            span_w, span_h = max(xs) - min(xs) + h, max(ys) - min(ys) + h
            kk = min(1.0, (ZONE[2] - ZONE[0]) * 0.9 / span_w, (ZONE[3] - ZONE[1]) * 0.9 / span_h)
            pts = [p * kk for p in pts]
            h *= kk
            lo_x, hi_x = c[0] + min(p[0] for p in pts) - h / 2, c[0] + max(p[0] for p in pts) + h / 2
            lo_y, hi_y = c[1] + min(p[1] for p in pts) - h / 2, c[1] + max(p[1] for p in pts) + h / 2
            c = c + np.array([max(0, ZONE[0] - lo_x) + min(0, ZONE[2] - hi_x),
                              max(0, ZONE[1] - lo_y) + min(0, ZONE[3] - hi_y), 0])
            new = VGroup(*[one_object(it.name, h).move_to(bcenter(it.box())) for _ in range(n)])
            s.add(new)
            s.play(FadeOut(it.visual), *[o.animate.move_to(c + p) for o, p in zip(new, pts)], run_time=max(rt, 0.8))
            s.remove(it.visual)
            it.visual, it.copies = new, list(new)
            for o in new:
                o.obj_name = it.name
                OBJ.alive(it.name, o)
        elif do == "gather":
            c = bcenter(it.box())
            s.play(*[o.animate.move_to(c).scale(0.5) for o in it.copies], run_time=max(rt, 0.7))
            keep = it.copies[0]
            others = it.copies[1:]
            if others:
                s.remove(*others)
            s.play(keep.animate.scale(2.0), run_time=0.3)
            it.copies = [keep]
            it.visual = VGroup(keep)
        elif do == "magnify":
            if not it.contains:
                name = a.get("inside") or a.get("with")
                if name and OBJ.exists(name):
                    self.make_field(it, name)
                    s.play(FadeIn(it.field), FadeIn(it.under), run_time=0.4)
                else:
                    self.warn(f"лупа над {it.id}: не сказано, что внутри (contains)")
                    return
            lens = S.lens_show(s, it.lens_rest, it.under, it.pattern, it.tiny_at, it.fill)
            it.extra.add(lens)
        elif do == "zoom":
            k = max(1.1, min(3.0, float(a.get("k", 1.6))))
            c = bcenter(it.box())
            zc = np.array([(ZONE[0] + ZONE[2]) / 2, (ZONE[1] + ZONE[3]) / 2, 0])
            content = VGroup(*[x.mob for x in self.items if x.shown])
            s.play(content.animate.scale(k, about_point=c).shift(zc - c), run_time=max(rt, 0.7))
            self.zoom_stack.append((k, c, zc, content))
        elif do == "zoom-out":
            if not self.zoom_stack:
                return
            k, c, zc, content = self.zoom_stack.pop()
            s.play(content.animate.shift(c - zc).scale(1 / k, about_point=c), run_time=max(rt, 0.7))
        elif do == "emotion":
            if self.z is None:
                return
            emo = str(a.get("value", "happy"))
            z2 = S.zerek(emo, self.z.height).move_to(self.z)
            s.play(FadeOut(self.z), FadeIn(z2), run_time=0.3)
            s.remove(self.z)
            bob(z2, 0.05, 2.0)
            self.z = z2
        elif do == "say":
            txt = str(a.get("text", ""))[:60]
            if self.bubble is not None:
                s.remove(self.bubble)
            t = S.wrap_text(txt, 18, 44, INK, max_w=4.6)
            bub = VGroup(RoundedRectangle(corner_radius=0.35, width=t.width + 0.6, height=t.height + 0.45,
                                          stroke_width=0, fill_color=WHITE, fill_opacity=0.95), t)
            if self.z is not None:
                zb = box(self.z)
                side = -1 if bcenter(zb)[0] > 0 else 1
                bub.next_to(self.z, LEFT if side < 0 else RIGHT, buff=0.2).shift(UP * 0.3)
            else:
                bub.move_to(DOWN * 2.6)
            s.play(FadeIn(bub, scale=0.5), run_time=0.35, rate_func=rate_functions.ease_out_back)
            self.bubble = bub
        elif do == "label":
            new = label_text(str(a.get("text", "")), size=LOOK["label_size"], max_w=6.5)
            it.label_str = str(a.get("text", ""))
            if it.label is None:
                it.label = new
                self.place_label(it)
                s.play(FadeIn(it.label), run_time=rt)
            else:
                new.move_to(it.label)
                s.play(FadeTransform(it.label, new), run_time=rt)
                s.remove(it.label)
                it.label = new
        elif do == "color":
            col = color_of(a.get("value"), None)
            if col is None:
                self.warn(f"цвет «{a.get('value')}» неизвестен")
                return
            if it.kind in ("text", "arrow"):
                s.play(it.visual.animate.set_color(col), run_time=rt)
            else:
                tint = VGroup(*[l.copy().set_fill(col, opacity=0.55).set_stroke(width=0)
                                for o in it.copies for l in _leaves(o)])
                s.play(FadeIn(tint), run_time=rt)
                it.extra.add(tint)
        else:
            self.warn(f"действие «{do}» неизвестно")

    # ---------- главный проход ----------
    # ---------- контроль кадра ----------
    # Только смотрит и сообщает. Ничего не двигает и не перекрашивает:
    # пока это замер, а не лечение. Найденное уходит в warnings.json.

    AUDIT_PART = 0.25        # какая доля площади надписи должна быть перекрыта, чтобы считать это браком
    AUDIT_EDGE = 0.05        # допуск по краю кадра
    AUDIT_CONTRAST = 4.5     # минимальный контраст надписи к фону (норма WCAG AA)

    def _flag(self, msg):
        if msg in self.audit_seen:
            return
        self.audit_seen.add(msg)
        S.layout_warn(f"сцена {self.scene_no}, {self.now():.1f}с: {msg}")

    def _audit_texts(self):
        """Видимые надписи: подписи предметов, текстовые элементы, подписи стрелок."""
        out = []
        for it in self.items:
            if not it.shown:
                continue
            if it.kind == "text":
                out.append((it, box(it.visual), str(it.spec.get("text", ""))[:30], it.visual))
            if it.label is not None:
                out.append((it, box(it.label), (it.label_str or "подпись")[:30], it.label))
        return out

    def _audit_solids(self):
        out = []
        for it in self.items:
            if it.shown and it.kind in ("obj", "media") and len(it.visual):
                out.append((it, box(it.visual)))
        return out

    def _out_of_frame(self, b):
        e = self.AUDIT_EDGE
        return b[0] < ZONE[0] - e or b[2] > ZONE[2] + e or b[1] < ZONE[1] - e or b[3] > ZONE[3] + e

    @staticmethod
    def _luma_rgb(rgb):
        def f(u):
            u = float(u)
            return u / 12.92 if u <= 0.03928 else ((u + 0.055) / 1.055) ** 2.4
        r, g, b = rgb[0], rgb[1], rgb[2]
        return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b)

    @classmethod
    def _luma(cls, c):
        return cls._luma_rgb(color_to_rgb(c)[:3])

    def _contrast(self, mob, b):
        """Контраст надписи к фону под ней. Фон — градиент, берём цвет на её высоте."""
        try:
            leaves = [l for l in _leaves(mob) if isinstance(l, VMobject)]
            if not leaves:
                return None
            fg = leaves[0].get_fill_color() if leaves[0].get_fill_opacity() > 0.1 else leaves[0].get_stroke_color()
            k = (bcenter(b)[1] - ZONE[1]) / max(ZONE[3] - ZONE[1], 0.01)
            k = min(1.0, max(0.0, k))
            top = color_to_rgb(LOOK["bg_top"])[:3]
            bot = color_to_rgb(LOOK["bg_bottom"])[:3]
            bg = [bot[i] + (top[i] - bot[i]) * k for i in range(3)]
            a, z = self._luma(fg), self._luma_rgb(bg)
            hi, lo = max(a, z), min(a, z)
            return (hi + 0.05) / (lo + 0.05)
        except Exception:
            return None

    def audit(self):
        texts, solids = self._audit_texts(), self._audit_solids()
        for i, (it, b, s_, mob) in enumerate(texts):
            area = max((b[2] - b[0]) * (b[3] - b[1]), 0.01)
            for jt, c, t_, _m in texts[i + 1:]:
                if overlap(b, c) / area > self.AUDIT_PART:
                    self._flag(f"надписи «{s_}» и «{t_}» налезают друг на друга")
            for jt, c in solids:
                if jt is it:
                    continue
                if overlap(b, c) / area > self.AUDIT_PART:
                    self._flag(f"надпись «{s_}» легла на предмет «{jt.id}»")
            if it.label is mob and len(it.extra) and overlap(b, box(it.extra)) / area > self.AUDIT_PART:
                self._flag(f"пометка перечёркивает надпись «{s_}»")
            if self._out_of_frame(b):
                self._flag(f"надпись «{s_}» вылезла за кадр")
            k = self._contrast(mob, b)
            if k is not None and k < self.AUDIT_CONTRAST:
                self._flag(f"надпись «{s_}» плохо видна на фоне (контраст {k:.1f} при норме {self.AUDIT_CONTRAST:.1f})")
        for it, b in solids:
            if self._out_of_frame(b):
                self._flag(f"предмет «{it.id}» обрезан краем кадра")
        if not texts and not solids and self.now() > 1.0:
            self._flag("в кадре нет ни одного предмета и ни одной надписи")

    def run(self):
        self.backdrop()
        self.setup_zerek()
        self.create()
        self.layout()
        events, order = [], 0
        seq = 0.15
        for it in self.items:
            at = it.spec.get("appear")
            t = self.when(at, default=None) if at not in (None, "", "start") else None
            if t is None:
                t = seq
                seq += 0.25
            events.append((t, order, "appear", it))
            order += 1
        last = 0.3
        for a in self.p.get("actions") or []:
            if not isinstance(a, dict):
                continue
            t = self.when(a.get("at"), default=None)
            if t is None:
                t = last + 0.6
            last = t
            events.append((t, order, "act", a))
            order += 1
        events.sort(key=lambda e: (e[0], e[1]))
        for t, _, kind, x in events:
            self.wait_to(min(t, self.dur - 0.4))
            try:
                if kind == "appear":
                    self.appear(x)
                else:
                    self.act(x)
            except Exception as e:
                what = x.id if kind == "appear" else x.get("do")
                self.warn(f"«{what}» не получилось: {e}")
            try:
                self.audit()
            except Exception as e:
                self.warn(f"контроль кадра не отработал: {e}")
        try:
            self.audit()
        except Exception as e:
            self.warn(f"контроль кадра не отработал: {e}")
        return self.now()


def t_scene(s, p, dur):
    b = Builder(s, p, dur)
    used = b.run()
    return VGroup(), used
