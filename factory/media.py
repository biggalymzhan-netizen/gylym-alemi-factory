"""Реальные кадры (фото и видео Галы) в роликах.

Два вида:
  • на весь экран — сцена с полем "media": {"id": 12, "move": "auto", "focus": [0.5, 0.4], "from": 0};
  • «открытка» на ночном фоне — элемент конструктора {"id": "f", "media": 12, "size": "big", "tilt": -3}.
Метка на кадре: {"id": "m", "mark": "f" (или "bg" — фон на весь экран), "at": [0.6, 0.3], "label": "кратер"}.

Кадры берутся из медиатеки бота: job["media_files"] = {"12": {"path": "...", "kind": "photo|video"}}.
Звук видео не используется. Видео читается ffmpeg-потоком кадр за кадром (память не растёт),
фото плавно «живёт»: наезд или панорама (Ken Burns).
"""
import json
import os
import subprocess

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageOps
from manim import *
from manim.camera.camera import Camera

from . import look as _look

try:                                   # фото с iPhone (HEIC); если библиотеки нет — просто не откроется
    import pillow_heif
    pillow_heif.register_heif_opener()
except Exception:
    pass

LOOK = _look.load()
FPS = 30
VIDEO_EXT = (".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi", ".3gp")
LIB = {}           # id -> {"path": ..., "kind": ...} — из задания
STREAMS = []       # открытые ffmpeg-потоки — закрываются после каждой сцены


# ---------------- файлы ----------------
def resolve(ref):
    """id из медиатеки ("12", 12, "#12"), путь к файлу или {"id": ...} → {"path", "kind"} или None."""
    if isinstance(ref, dict):
        ref = ref.get("id", ref.get("path"))
    if ref is None:
        return None
    key = str(ref).strip().lstrip("#")
    m = LIB.get(key)
    if m and os.path.exists(m.get("path", "")):
        out = dict(m)
    elif os.path.exists(str(ref)):
        out = {"path": str(ref)}
    else:
        return None
    if not out.get("kind"):
        out["kind"] = "video" if out["path"].lower().endswith(VIDEO_EXT) else "photo"
    return out


def probe(path):
    """Ширина, высота (с учётом поворота телефона) и длительность видео."""
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                        "stream=width,height:stream_side_data=rotation:stream_tags=rotate:format=duration",
                        "-of", "json", path], capture_output=True, text=True, timeout=60)
    d = json.loads(r.stdout or "{}")
    st = (d.get("streams") or [{}])[0]
    w, h = int(st.get("width") or 0), int(st.get("height") or 0)
    rot = 0
    for sd in st.get("side_data_list") or []:
        if "rotation" in sd:
            rot = int(float(sd["rotation"]))
    if (st.get("tags") or {}).get("rotate"):
        rot = int(float(st["tags"]["rotate"]))
    if abs(rot) % 180 == 90:
        w, h = h, w
    try:
        dur = float((d.get("format") or {}).get("duration") or 0)
    except ValueError:
        dur = 0.0
    return w, h, dur


TONEMAP = ("zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=tonemap=hable:desat=0,"
           "zscale=t=bt709:m=bt709:r=tv,format=yuv420p")


def is_hdr(path):
    """iPhone снимает HDR (HLG/Dolby Vision): без перевода в обычный цвет картинка выйдет блёклой."""
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=color_transfer",
                        "-of", "csv=p=0", path], capture_output=True, text=True, timeout=60)
    return (r.stdout or "").strip() in ("arib-std-b67", "smpte2084")


def open_photo(path):
    im = Image.open(path)
    im = ImageOps.exif_transpose(im)          # телефон хранит поворот отдельно — применяем
    return im.convert("RGB")


def cover_box(sw, sh, tw, th, focus=(0.5, 0.5), zoom=1.0):
    """Часть исходника (x0, y0, x1, y1), которая заполнит кадр tw×th без полос.
    focus — где самое интересное (доли ширины и высоты), zoom > 1 — ближе."""
    ta = tw / th
    if sw / sh > ta:
        ch, cw = sh, sh * ta
    else:
        cw, ch = sw, sw / ta
    cw, ch = cw / zoom, ch / zoom
    fx, fy = focus
    x0 = min(max(fx * sw - cw / 2, 0), sw - cw)
    y0 = min(max(fy * sh - ch / 2, 0), sh - ch)
    return x0, y0, x0 + cw, y0 + ch


def _ease(t):
    t = min(1.0, max(0.0, t))
    return 0.5 - 0.5 * np.cos(np.pi * t)


def _focus(v, default=(0.5, 0.45)):
    try:
        x, y = float(v[0]), float(v[1])
        return min(1.0, max(0.0, x)), min(1.0, max(0.0, y))
    except Exception:
        return default


def kb_path(move, sw, sh, tw, th, focus):
    """Ken Burns: функция t∈[0,1] → (zoom, focus). auto: широкое фото — панорама, вертикальное — наезд."""
    k = float(LOOK.get("photo_move", 1.0))
    move = (move or "auto").lower()
    if k <= 0 or move == "none":
        return lambda t: (1.0, focus)
    if move == "auto":
        move = "pan-right" if sw / sh > tw / th * 1.6 else "zoom-in"
    z = 0.14 * k
    fx, fy = focus
    if move == "zoom-in":
        return lambda t: (1.0 + z * _ease(t), focus)
    if move == "zoom-out":
        return lambda t: (1.0 + z * (1 - _ease(t)), focus)
    d = 0.18 * k
    paths = {"pan-right": ((fx - d, fy), (fx + d, fy)), "pan-left": ((fx + d, fy), (fx - d, fy)),
             "pan-down": ((fx, fy - d), (fx, fy + d)), "pan-up": ((fx, fy + d), (fx, fy - d))}
    if move in paths:
        (ax, ay), (bx, by) = paths[move]
        # панорама с лёгким наездом, чтобы было куда двигаться даже у вертикального фото
        return lambda t: (1.06, (ax + (bx - ax) * _ease(t), ay + (by - ay) * _ease(t)))
    return lambda t: (1.0 + z * _ease(t), focus)


# ---------------- видео: поток кадров ----------------
class Shared:
    """Обёртка: при копировании объекта Manim (анимации делают копии) общий ресурс не копируется."""

    def __init__(self, obj):
        self.obj = obj

    def __deepcopy__(self, memo):
        return self


class FrameStream:
    """Кадры видео точно нужного размера (tw×th, RGBA) по одному, по мере надобности."""

    def __deepcopy__(self, memo):          # поток ffmpeg один на всех копиях
        return self

    def __init__(self, path, tw, th, focus=(0.5, 0.5), start=0.0, need=6.0, contain=False, fit=None):
        sw, sh, dur = probe(path)
        if not sw or not sh:
            raise RuntimeError("видео не читается")
        avail = max(0.3, dur - start) if dur else need
        slow = min(1.6, need / avail) if avail < need else 1.0       # коротковато — чуть замедлим
        if contain:
            vf = f"scale={tw}:{th}:flags=bicubic"
        elif fit:                      # целиком по ширине, фон — та же картинка, размытая (fit = (y0, высота))
            fy0, fh = fit
            k = max(tw / sw, th / sh)
            w2, h2 = int(np.ceil(sw * k)), int(np.ceil(sh * k))
            vf = (f"split[a][b];[a]scale={w2 // 8}:{h2 // 8},crop={tw // 8}:{th // 8},boxblur=6:2,"
                  f"scale={tw}:{th},eq=brightness=-0.18:saturation=0.8[bg];"
                  f"[b]scale={tw}:{fh}:flags=bicubic[fg];[bg][fg]overlay=0:{fy0}")
        else:
            k = max(tw / sw, th / sh)
            w2, h2 = int(np.ceil(sw * k)), int(np.ceil(sh * k))
            x = int(min(max(focus[0] * w2 - tw / 2, 0), w2 - tw))
            y = int(min(max(focus[1] * h2 - th / 2, 0), h2 - th))
            vf = f"scale={w2}:{h2}:flags=bicubic,crop={tw}:{th}:{x}:{y}"
        vf = f"setpts={slow:.3f}*PTS,fps={FPS}," + vf + ",format=rgba"
        if is_hdr(path):
            vf = TONEMAP + "," + vf
        self.n = tw * th * 4
        self.shape = (th, tw, 4)
        self.p = subprocess.Popen(["ffmpeg", "-v", "error", "-ss", f"{start:.2f}", "-i", path, "-an", "-vf", vf,
                                   "-f", "rawvideo", "-pix_fmt", "rgba", "-"],
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.idx, self.last = -1, None
        STREAMS.append(self)
        self.frame(0)
        if self.last is None:
            raise RuntimeError("в видео нет кадров")

    def frame(self, i):
        while self.idx < i and self.p is not None:
            buf = self.p.stdout.read(self.n)
            if len(buf) < self.n:          # видео кончилось — держим последний кадр
                self.close()
                break
            self.last = buf
            self.idx += 1
        return np.frombuffer(self.last, np.uint8).reshape(self.shape).copy()

    def close(self):
        if self.p is not None:
            try:
                self.p.kill()
                self.p.wait(timeout=5)
            except Exception:
                pass
            self.p = None


def close_all():
    while STREAMS:
        STREAMS.pop().close()


def px_per_unit():
    return config.pixel_width / config.frame_width


# ---------------- на весь экран ----------------
def is_wide(sw, sh, fit="auto"):
    """Показывать кадр целиком по ширине с размытым фоном? auto — да для горизонтальных и квадратных."""
    f = str(fit or "auto").lower()
    if f in ("cover", "full", "crop"):
        return False
    if f in ("blur", "fit", "contain"):
        return bool(sw and sh)
    if str(LOOK.get("photo_fit", "auto")).lower() == "cover":
        return False
    return bool(sw and sh) and sw / sh > 0.8


def blur_fill(im, tw, th):
    """Фон под горизонтальным кадром: та же картинка на весь экран, сильно размытая и чуть темнее."""
    x0, y0, x1, y1 = cover_box(im.width, im.height, tw, th)
    small = im.crop((int(x0), int(y0), int(x1), int(y1))).convert("RGB").resize((max(1, tw // 8), max(1, th // 8)))
    small = small.filter(ImageFilter.GaussianBlur(4))
    arr = np.array(small).astype(np.float32) * 0.72
    big = Image.fromarray(arr.clip(0, 255).astype(np.uint8)).resize((tw, th), Image.BICUBIC)
    return big.convert("RGBA")


class FullFootage(ImageMobject):
    """Фото или видео на весь кадр. Фото плавно наезжает/панорамирует, видео играет без звука."""

    def __init__(self, ref, dur=6.0, move="auto", focus=None, start=0.0, fade=0.35, fit="auto", **kw):
        m = resolve(ref)
        if m is None:
            raise FileNotFoundError(f"кадр {ref} не найден")
        tw, th = int(config.pixel_width), int(config.pixel_height)
        self.tw, self.th = tw, th
        self.kind = m["kind"]
        self.focus = _focus(focus, (0.5, 0.45))
        self.stream = None
        self.src = None
        self.bg = None
        if self.kind == "video":
            sw, sh, _ = probe(m["path"])
        else:
            im = open_photo(m["path"])
            sw, sh = im.size
        # горизонтальный/квадратный кадр: целиком по ширине экрана, вокруг — он же, размытый (без обрезки и 3× увеличения)
        self.wide = is_wide(sw, sh, fit)
        self.fh = min(th, int(round(tw * sh / max(1, sw)))) if self.wide else th
        self.fy0 = max(0, min(th - self.fh, int(th * float(LOOK.get("photo_fit_y", 0.40)) - self.fh / 2))) if self.wide else 0
        if self.kind == "video":
            self.stream = FrameStream(m["path"], tw, th, self.focus, float(start or 0), dur + 1.0,
                                      fit=(self.fy0, self.fh) if self.wide else None)
            first = self.stream.frame(0)
            self.sw, self.sh = (sw, sh) if self.wide else (tw, th)
            self.box_now = (0, 0, self.sw, self.sh)
            self.path_fn = lambda t: (1.0, self.focus)
        else:
            fw, fh = (tw, self.fh) if self.wide else (tw, th)
            # уменьшаем заранее: окно кадра чуть больше экрана с запасом на наезд — быстро и чётко
            x0, y0, x1, y1 = cover_box(sw, sh, fw, fh)
            s = min(1.0, 1.2 * fh / (y1 - y0))
            if s < 1.0:
                im = im.resize((max(1, int(sw * s)), max(1, int(sh * s))), Image.LANCZOS)
            self.src = Shared(im.convert("RGBA"))
            self.sw, self.sh = self.src.obj.size
            if self.wide:
                self.bg = Shared(blur_fill(self.src.obj, tw, th))
            self.path_fn = kb_path(move, self.sw, self.sh, fw, fh, self.focus)
            first = self._photo_frame(0.0)
        super().__init__(first, scale_to_resolution=th, **kw)
        self.stretch_to_fit_width(config.frame_width).stretch_to_fit_height(config.frame_height).move_to(ORIGIN)
        self.fullframe = True
        self.blend = 0.0 if fade else 1.0
        self.t_ = 0.0
        self.dur = max(0.5, float(dur))
        self.fade_t = fade          # не «fade» — так называется метод Manim
        if self.kind == "video" or self.path_fn(0.0) != self.path_fn(1.0) or fade:
            self.add_updater(FullFootage._tick)

    def _photo_frame(self, t):
        zoom, focus = self.path_fn(t)
        if self.wide:
            box = cover_box(self.sw, self.sh, self.tw, self.fh, focus, zoom)
            self.box_now = box
            out = self.bg.obj.copy()
            out.paste(self.src.obj.resize((self.tw, self.fh), Image.BICUBIC, box=box), (0, self.fy0))
            return np.array(out)
        box = cover_box(self.sw, self.sh, self.tw, self.th, focus, zoom)
        self.box_now = box
        return np.array(self.src.obj.resize((self.tw, self.th), Image.BICUBIC, box=box))

    @staticmethod
    def _tick(m, dt):
        m.t_ += dt
        if m.fade_t:
            m.blend = min(1.0, m.t_ / m.fade_t)
        if m.stream is not None:
            m.pixel_array = m.stream.frame(int(round(m.t_ * FPS)))
        elif m.path_fn(0.0) != m.path_fn(1.0):
            m.pixel_array = m._photo_frame(m.t_ / m.dur)

    def point_of(self, u, v):
        """Точка кадра (доли исходного фото) → координаты на экране (с учётом наезда)."""
        x0, y0, x1, y1 = self.box_now
        fu = (u * self.sw - x0) / max(1e-6, x1 - x0)
        fv = (v * self.sh - y0) / max(1e-6, y1 - y0)
        if self.wide:                       # кадр занимает полосу fy0…fy0+fh, вокруг — размытый фон
            fv = (self.fy0 + fv * self.fh) / self.th
        ul, ur, dl = self.points[0], self.points[1], self.points[2]
        return ul + fu * (ur - ul) + fv * (dl - ul)


def vignette():
    """Мягкое затемнение сверху и снизу реального кадра — чтобы читались субтитры и заголовок."""
    k = float(LOOK.get("photo_dim", 0.35))
    g = VGroup()
    if k <= 0:
        return g
    n = 18
    for i in range(n):          # низ: 6 единиц, сильнее к краю
        a = (i + 1) / n
        g.add(Rectangle(width=9.4, height=6.0 / n + 0.01, stroke_width=0, fill_color=BLACK,
                        fill_opacity=k * 1.5 * a ** 2 / n * 3).move_to(DOWN * (2.0 + 6.0 * a - 3.0 / n)))
    for i in range(n):          # верх: 3.5 единицы
        a = (i + 1) / n
        g.add(Rectangle(width=9.4, height=3.5 / n + 0.01, stroke_width=0, fill_color=BLACK,
                        fill_opacity=k * 1.2 * a ** 2 / n * 3).move_to(UP * (4.5 + 3.5 * a - 1.75 / n)))
    return g


# ---------------- «открытка» ----------------
def _round_mask(w, h, r):
    big = Image.new("L", (w * 2, h * 2), 0)
    ImageDraw.Draw(big).rounded_rectangle([0, 0, w * 2 - 1, h * 2 - 1], radius=r * 2, fill=255)
    return np.array(big.resize((w, h), Image.LANCZOS))


class CardFootage(Group):
    """Фото/видео как открытка: белые поля, скруглённые углы, мягкая тень, лёгкий наклон."""
    SIZES = {"tiny": 1.8, "small": 2.8, "normal": 4.2, "big": 5.6, "huge": 7.0}

    def __init__(self, ref, size="big", tilt=0.0, dur=6.0, start=0.0, move="auto", focus=None,
                 max_w=7.6, max_h=7.6):
        m = resolve(ref)
        if m is None:
            raise FileNotFoundError(f"кадр {ref} не найден")
        self.kind = m["kind"]
        if self.kind == "video":
            sw, sh, _ = probe(m["path"])
        else:
            src = open_photo(m["path"])
            sw, sh = src.size
        aspect = min(2.0, max(0.5, sw / max(1, sh)))       # слишком вытянутые обрежем до 2:1
        H = float(size) if isinstance(size, (int, float)) else self.SIZES.get(str(size), 5.6)
        H = min(H, max_h)
        W = H * aspect
        if W > max_w:
            W, H = max_w, max_w / aspect
        ppu = px_per_unit()
        pw, ph = max(8, int(round(W * ppu))), max(8, int(round(H * ppu)))
        self.mask = _round_mask(pw, ph, int(0.16 * ppu))
        self.focus = _focus(focus, (0.5, 0.5))
        self.t_, self.dur = 0.0, max(0.5, float(dur))
        self.stream = self.src = None
        if self.kind == "video":
            self.stream = FrameStream(m["path"], pw, ph, self.focus, float(start or 0), dur + 1.0)
            arr = self.stream.frame(0)
            self.sw, self.sh = pw, ph
            self.box_now = (0, 0, pw, ph)
        else:
            s = min(1.0, 1.25 * ph / sh) if sw / sh <= aspect else min(1.0, 1.25 * pw / sw)
            if s < 1.0:
                src = src.resize((max(1, int(sw * s)), max(1, int(sh * s))), Image.LANCZOS)
            self.src = Shared(src.convert("RGBA"))
            self.sw, self.sh = self.src.obj.size
            mv = "zoom-in" if (move or "auto") == "auto" else move
            self.path_fn = kb_path(mv, self.sw, self.sh, pw, ph, self.focus)
            self.pw, self.ph = pw, ph
            arr = self._photo_frame(0.0)
        arr[:, :, 3] = self.mask
        img = ImageMobject(arr, scale_to_resolution=config.pixel_height)
        img.stretch_to_fit_width(W).stretch_to_fit_height(H)
        self.img = img
        mg = 0.13
        paper = RoundedRectangle(corner_radius=0.16 + mg, width=W + 2 * mg, height=H + 2 * mg, stroke_width=0,
                                 fill_color=SNOW_, fill_opacity=1)
        shadow = VGroup(*[RoundedRectangle(corner_radius=0.3 + 0.05 * i, width=W + 2 * mg + 0.08 * i,
                                           height=H + 2 * mg + 0.08 * i, stroke_width=0, fill_color=BLACK,
                                           fill_opacity=0.07) for i in range(7)])
        shadow.shift(RIGHT * 0.07 + DOWN * 0.12)
        shadow.is_glow = True                     # не учитывать тень в размере при раскладке
        super().__init__(shadow, paper, img)
        self.paper = paper
        if tilt:
            self.rotate(float(tilt) * DEGREES)
        if self.stream is not None or self.path_fn(0.0) != self.path_fn(1.0):
            img.add_updater(self._tick)

    def _photo_frame(self, t):
        zoom, focus = self.path_fn(t)
        box = cover_box(self.sw, self.sh, self.pw, self.ph, focus, zoom)
        self.box_now = box
        return np.array(self.src.obj.resize((self.pw, self.ph), Image.BICUBIC, box=box))

    def _tick(self, img, dt):
        self.t_ += dt
        if self.stream is not None:
            arr = self.stream.frame(int(round(self.t_ * FPS)))
        else:
            arr = self._photo_frame(self.t_ / self.dur)
        arr[:, :, 3] = self.mask
        # прозрачность картинки следует за открыткой (появление/исчезновение)
        op = self.paper.get_fill_opacity()
        if op < 0.999:
            arr[:, :, 3] = (arr[:, :, 3] * op).astype(np.uint8)
        img.pixel_array = arr

    def point_of(self, u, v):
        x0, y0, x1, y1 = self.box_now
        fu = (u * self.sw - x0) / max(1e-6, x1 - x0)
        fv = (v * self.sh - y0) / max(1e-6, y1 - y0)
        ul, ur, dl = self.img.points[0], self.img.points[1], self.img.points[2]
        return ul + fu * (ur - ul) + fv * (dl - ul)


SNOW_ = "#F7F9FC"


def marker(radius=0.32, color="#FFC94A"):
    """Пульсирующее кольцо — «вот здесь» на реальном кадре."""
    ring = Circle(radius=radius, stroke_color=color, stroke_width=7)
    halo = Circle(radius=radius, stroke_color=BLACK, stroke_width=13, stroke_opacity=0.35)
    dot = Dot(radius=0.07, color=color)
    g = VGroup(halo, ring, dot)
    g.p_t, g.p_k = 0.0, 1.0

    def pulse(m, dt):
        m.p_t += dt
        k = 1 + 0.12 * np.sin(5 * m.p_t)
        m[0].scale(k / m.p_k)
        m[1].scale(k / m.p_k)
        m.p_k = k
    g.add_updater(pulse)
    return g


# ---------------- быстрый вывод кадра на весь экран ----------------
_orig_display = Camera.display_image_mobject


def _fast_display(self, im, pixel_array):
    """Кадр точно на весь экран без поворота — просто копируем пиксели (в разы быстрее PIL-преобразования)."""
    if getattr(im, "fullframe", False):
        try:
            pa = im.pixel_array
            if pa.shape[0] == self.pixel_height and pa.shape[1] == self.pixel_width and pa[0, 0, 3] == 255 \
                    and pa[-1, -1, 3] == 255:
                c = self.points_to_pixel_coords(im, im.points[:3])
                exp = np.array([[0, 0], [self.pixel_width, 0], [0, self.pixel_height]])
                if np.abs(c - exp).max() <= 1.5:
                    a = float(getattr(im, "blend", 1.0))
                    if a >= 0.999:
                        pixel_array[:, :, :] = pa
                    else:
                        base = pixel_array.astype(np.uint16)
                        pixel_array[:, :, :] = ((pa.astype(np.uint16) * int(a * 256) +
                                                 base * (256 - int(a * 256))) >> 8).astype(np.uint8)
                    return
        except Exception:
            pass
    return _orig_display(self, im, pixel_array)


Camera.display_image_mobject = _fast_display
