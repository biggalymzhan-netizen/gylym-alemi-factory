"""Говорящий Зерек: рот открывается в такт голосу.

Финал: громкость записанной фразы (ffmpeg → огибающая 30 раз в секунду).
Превью (голоса ещё нет): «слоги» из текста фразы — рот двигается по гласным в темпе субтитров.
Рот строится от носа Зерека (он есть во всех эмоциях), поэтому работает при любом движении и размере.
"""
import re
import subprocess

import numpy as np
from manim import *

FPS = 30
STATE = {"env": None, "t0": 0.0, "scene": None, "rigs": []}
NOSE_D = "M -16 52 L 16 52 L 0 70 Z"
INK = "#14183A"
TONGUE = "#E77A95"
# эмоция → (тип рта, сколько элементов SVG после носа — это рот)
MOUTH = {"happy": ("smile", 1), "thinking": ("smile", 1), "aha": ("open", 2), "laugh": ("open", 2),
         "surprised": ("open", 1)}
VOWELS = set("аәеёиоөұүуыіэюяaeiouy")


# ---------------- огибающая ----------------
def _smooth(a):
    out = np.zeros_like(a)
    y = 0.0
    for i, v in enumerate(a):
        y += (v - y) * (0.75 if v > y else 0.4)          # открывается быстро, закрывается мягче
        out[i] = y
    return out


def envelope_from_audio(path, lead=1):
    """Громкость фразы → числа 0..1, 30 штук в секунду (рот чуть опережает звук, как у живых)."""
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-f", "s16le", "-ac", "1", "-ar", "16000", "-"],
                         capture_output=True, timeout=120).stdout
    x = np.frombuffer(raw, np.int16).astype(np.float32) / 32768.0
    hop = 16000 // FPS
    n = len(x) // hop
    if n < 2:
        return []
    rms = np.sqrt((x[:n * hop].reshape(n, hop) ** 2).mean(axis=1))
    voiced = rms[rms > 0.01]
    ref = np.percentile(voiced, 90) if len(voiced) > 5 else (rms.max() or 1.0)
    a = np.clip(rms / max(ref, 1e-4), 0, 1)
    a[a < 0.14] = 0
    a = _smooth(a)
    a = np.concatenate([a[lead:], np.zeros(lead)])
    return [round(float(v), 2) for v in a]


def envelope_from_text(text, dur):
    """Без голоса: рот открывается на каждой гласной, слова — в том же темпе, что и субтитры."""
    words = (text or "").replace("\n", " ").split()
    n = max(1, int(dur * FPS))
    env = np.zeros(n)
    if not words:
        return []
    lens = np.array([len(w) + 2 for w in words], dtype=float)
    starts = np.concatenate([[0], np.cumsum(lens)[:-1]]) / lens.sum() * dur * 0.95
    ends = starts + lens / lens.sum() * dur * 0.95 * 0.88
    for w, s, e in zip(words, starts, ends):
        syl = max(1, sum(1 for ch in w.lower() if ch in VOWELS))
        step = (e - s) / syl
        for k in range(syl):
            c = s + step * (k + 0.45)
            i0, i1 = int((c - step * 0.45) * FPS), int((c + step * 0.45) * FPS)
            peak = 0.65 + 0.35 * ((k * 7 + len(w)) % 3) / 2          # разная сила — живее
            for i in range(max(0, i0), min(n, i1 + 1)):
                x = (i / FPS - c) / max(1e-3, step * 0.45)
                env[i] = max(env[i], peak * max(0.0, 1 - x * x))
    env = _smooth(env)
    return [round(float(v), 2) for v in env]


def amp_now():
    env, s = STATE["env"], STATE["scene"]
    if not env or s is None:
        return 0.0
    i = int((s.renderer.time - STATE["t0"]) * FPS)
    return float(env[i]) if 0 <= i < len(env) else 0.0


# ---------------- рот ----------------
def _svg_elements(path):
    s = open(path, encoding="utf-8").read()
    return re.findall(r"<(?:path|circle|ellipse|rect|polygon|polyline|line)\b[^>]*>", s)


def _to_c(p):
    return complex(p[0], p[1])


class Rig:
    """Рот одного Зерека. Карта «координаты рисунка → экран» берётся от носа каждый кадр."""

    def __init__(self, svg, emotion, svg_path, strength=1.0):
        els = _svg_elements(svg_path)
        ni = next(i for i, e in enumerate(els) if NOSE_D in e)
        if len(svg.submobjects) != len(els):
            raise ValueError("рисунок Зерека разобран иначе")
        self.svg, self.nose = svg, svg.submobjects[ni]
        self.kind, cnt = MOUTH.get(emotion, ("smile", 1))
        self.k = float(strength)
        self.a = 0.0
        if self.kind == "open":
            self.parts = svg.submobjects[ni + 1: ni + 1 + cnt]
            self.base = [np.array([self.to_svg(p) for p in m.points]) for m in self.parts]
            self.top = max(b.imag.max() for b in self.base)            # верх рта (в перевёрнутых координатах)
        else:
            self.mouth = VMobject(stroke_width=0, fill_color=INK, fill_opacity=1)
            self.tongue = VMobject(stroke_width=0, fill_color=TONGUE, fill_opacity=1)
            self._shape(0.0)
            # рот рисуем ПОД линией улыбки: она остаётся «верхней губой»
            svg.submobjects.insert(ni + 1, self.tongue)
            svg.submobjects.insert(ni + 1, self.mouth)
        svg.add_updater(self._tick)
        STATE["rigs"].append(self)

    # координаты рисунка (x, y вниз) ↔ экран: подобие по двум углам носа
    def _ab(self):
        p = self.nose.points
        return _to_c(p[0]), _to_c(p[3])

    def to_svg(self, pt):
        A, B = self._ab()
        z = complex(-16, -52) + (_to_c(pt) - A) * 32 / (B - A)
        return z

    def to_screen(self, zs):
        A, B = self._ab()
        w = A + (B - A) / 32 * (np.asarray(zs) - complex(-16, -52))
        return np.stack([w.real, w.imag, np.zeros(len(w))], axis=1)

    def _shape(self, a):
        """Открытый рот под «ω»-улыбкой: верх поднимается к носу, низ опускается — по громкости.
        В тишине рот схлопывается в линию под улыбкой (не виден)."""
        w, base, up, d = 14 + 6 * a, 84.0, 11 * a, 30 * a
        top = base - up
        pts = [(-w, base), (-2 * w / 3, base - up / 3), (-w / 3, base - 2 * up / 3), (0, top),
               (0, top), (w / 3, base - 2 * up / 3), (2 * w / 3, base - up / 3), (w, base),
               (w, base), (w, base + 0.6 * d), (0.55 * w, base + d), (0, base + d),
               (0, base + d), (-0.55 * w, base + d), (-w, base + 0.6 * d), (-w, base)]
        z = np.array([complex(x, -y) for x, y in pts])
        self.mouth.set_points(self.to_screen(z))
        # язык — уменьшенная нижняя часть того же рта, касается дна
        bottom = complex(0, -(base + d))
        zt = bottom + (z - bottom) * 0.5
        self.tongue.set_points(self.to_screen(zt))

    def _tick(self, m, dt):
        try:
            a = min(1.0, amp_now() * self.k)
            self.a = a
            if self.kind == "open":
                f = 0.72 + 0.5 * a
                for part, b in zip(self.parts, self.base):
                    z = b.real + 1j * (self.top + (b.imag - self.top) * f)
                    part.set_points(self.to_screen(z))
            else:
                self._shape(a)
        except Exception:
            pass

    def close(self):
        """Конец сцены: рот закрыть (иначе застынет открытым на переходе)."""
        STATE["env"] = None
        self._tick(self.svg, 0)


def attach(svg, emotion, svg_path, strength=1.0):
    if strength <= 0:
        return None
    try:
        return Rig(svg, emotion, svg_path, strength)
    except Exception:
        return None


def scene_start(scene, env):
    STATE.update(scene=scene, env=list(env or []), t0=scene.renderer.time)


def scene_end():
    STATE["env"] = None
    for r in STATE["rigs"]:
        try:
            r._tick(r.svg, 0)
            r.svg.clear_updaters()
        except Exception:
            pass
    STATE["rigs"] = []
