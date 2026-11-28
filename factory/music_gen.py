"""Собственная фоновая музыка канала (без авторских прав — сочинена и синтезирована здесь).

Запуск:  python -m factory.music_gen assets/music
Получится 4 бесшовные петли (mp3):
  wonder  — тихое «чудо», космос, ночь (72 уд/мин)
  playful — весёлые опыты, пиццикато и маримба (112)
  japan   — «Зерек Жапонияда»: кото, тайко, флейта, пентатоника (88)
  think   — «почему?»: маримба-остинато и тиканье часов (96)
"""
import os
import subprocess
import sys

import numpy as np
from scipy.signal import butter, lfilter, fftconvolve

SR = 44100
RNG = np.random.default_rng(7)


def hz(m):
    return 440.0 * 2 ** ((m - 69) / 12)


NOTE = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}


def mid(name):
    """'C#5' → MIDI."""
    n = NOTE[name[0]]
    rest = name[1:]
    if rest.startswith("#"):
        n += 1
        rest = rest[1:]
    elif rest.startswith("b"):
        n -= 1
        rest = rest[1:]
    return 12 * (int(rest) + 1) + n


# ---------------- инструменты ----------------
def env_exp(n, a, tau):
    t = np.arange(n) / SR
    e = np.exp(-t / tau)
    na = max(1, int(a * SR))
    e[:na] *= np.linspace(0, 1, na)
    return e


def pluck(f, dur, damp=0.996, bright=0.6):
    """Щипок (Карплус–Стронг): кото, пиццикато, гитара."""
    n = int(dur * SR)
    N = max(2, int(SR / f))
    noise = RNG.uniform(-1, 1, N)
    b, a = butter(2, min(0.95, 0.05 + bright * 0.35))      # мягче «щипок», без резкого шума
    buf = lfilter(b, a, noise)
    y = np.zeros(n + N + 1)
    y[:N] = buf
    k = N
    while k < n + N:
        m = min(N, n + N - k)
        y[k:k + m] = damp * 0.5 * (y[k - N:k - N + m] + y[k - N - 1:k - N - 1 + m] if k - N - 1 >= 0
                                   else y[k - N:k - N + m] * 2)
        k += m
    out = y[N:N + n]
    out *= np.minimum(1, np.linspace(0, 1, n) * 400)
    return out / (np.abs(out).max() + 1e-9)


def marimba(f, dur):
    n = int(dur * SR)
    t = np.arange(n) / SR
    s = (np.sin(2 * np.pi * f * t) * np.exp(-t / 0.55) + 0.32 * np.sin(2 * np.pi * f * 3.93 * t) * np.exp(-t / 0.12)
         + 0.08 * np.sin(2 * np.pi * f * 9.5 * t) * np.exp(-t / 0.04))
    s *= np.minimum(1, t / 0.003)
    return s


def celesta(f, dur):
    n = int(dur * SR)
    t = np.arange(n) / SR
    s = (np.sin(2 * np.pi * f * t) * np.exp(-t / 1.4) + 0.25 * np.sin(2 * np.pi * 2 * f * t) * np.exp(-t / 0.5)
         + 0.12 * np.sin(2 * np.pi * 3.01 * f * t) * np.exp(-t / 0.25)
         + 0.05 * np.sin(2 * np.pi * 4.16 * f * t) * np.exp(-t / 0.12))
    s *= np.minimum(1, t / 0.004)
    return s


def pad(freqs, dur, attack=0.9, release=1.2):
    n = int((dur + release) * SR)
    t = np.arange(n) / SR
    s = np.zeros(n)
    for f in freqs:
        for det in (-0.006, 0.0, 0.0055):
            ff = f * (1 + det)
            ph = RNG.uniform(0, 6.28)
            s += np.sin(2 * np.pi * ff * t + ph) + 0.12 * np.sin(2 * np.pi * 3 * ff * t + ph)
    e = np.minimum(1, t / attack)
    rel = t > dur
    e[rel] *= np.exp(-(t[rel] - dur) / (release / 3))
    s *= e * (1 + 0.06 * np.sin(2 * np.pi * 0.25 * t))
    return s / (len(freqs) * 3)


def bass(f, dur):
    n = int((dur + 0.15) * SR)
    t = np.arange(n) / SR
    s = np.sin(2 * np.pi * f * t) + 0.25 * np.sin(2 * np.pi * 2 * f * t)
    e = np.minimum(1, t / 0.006) * (0.55 + 0.45 * np.exp(-t / 0.18))
    rel = t > dur
    e[rel] *= np.exp(-(t[rel] - dur) / 0.04)
    return s * e


def flute(f, dur):
    """Мягкая флейта (как сякухати): дыхание + вибрато, которое появляется не сразу."""
    n = int((dur + 0.35) * SR)
    t = np.arange(n) / SR
    vib = 1 + 0.004 * np.sin(2 * np.pi * 5.2 * t) * np.minimum(1, np.maximum(0, t - 0.35) / 0.4)
    ph = 2 * np.pi * np.cumsum(f * vib) / SR
    s = np.sin(ph) + 0.18 * np.sin(2 * ph) + 0.05 * np.sin(3 * ph)
    b, a = butter(2, [min(0.98, f * 1.5 / (SR / 2)), min(0.99, f * 3.5 / (SR / 2))], btype="band")
    s += 0.12 * lfilter(b, a, RNG.normal(0, 1, n))
    e = np.minimum(1, t / 0.14)
    rel = t > dur
    e[rel] *= np.exp(-(t[rel] - dur) / 0.12)
    return s * e


def kick(dur=0.35):
    n = int(dur * SR)
    t = np.arange(n) / SR
    f = 45 + 70 * np.exp(-t / 0.03)
    return np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-t / 0.12)


def taiko(dur=0.9):
    n = int(dur * SR)
    t = np.arange(n) / SR
    f = 62 + 30 * np.exp(-t / 0.05)
    body = np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-t / 0.32)
    b, a = butter(2, 400 / (SR / 2))
    skin = lfilter(b, a, RNG.normal(0, 1, n)) * np.exp(-t / 0.05) * 0.8
    return body + skin


def shaker(dur=0.09):
    n = int(dur * SR)
    t = np.arange(n) / SR
    b, a = butter(2, 5000 / (SR / 2), btype="high")
    return lfilter(b, a, RNG.normal(0, 1, n)) * np.exp(-t / 0.025) * np.minimum(1, t / 0.01)


def snap(dur=0.15):
    n = int(dur * SR)
    t = np.arange(n) / SR
    b, a = butter(2, [1200 / (SR / 2), 3200 / (SR / 2)], btype="band")
    return lfilter(b, a, RNG.normal(0, 1, n)) * np.exp(-t / 0.04)


def wood(f=1100, dur=0.08):
    n = int(dur * SR)
    t = np.arange(n) / SR
    return (np.sin(2 * np.pi * f * t) + 0.5 * np.sin(2 * np.pi * f * 1.6 * t)) * np.exp(-t / 0.018)


# ---------------- микшер ----------------
class Track:
    def __init__(self, seconds):
        self.n = int(seconds * SR)
        self.L = np.zeros(self.n + SR * 6)
        self.R = np.zeros(self.n + SR * 6)

    def add(self, sig, t, gain=1.0, pan=0.0):
        sig = np.array(sig, dtype=float)
        k = min(len(sig) // 2, int(0.025 * SR))       # без щелчков: мягкий край в начале и в конце ноты
        if k > 1:
            sig[-k:] *= np.linspace(1, 0, k)
            sig[: min(k, 88)] *= np.linspace(0, 1, min(k, 88))
        i = int(t * SR)
        m = min(len(sig), len(self.L) - i)
        if m <= 0:
            return
        gl, gr = gain * np.sqrt((1 - pan) / 2), gain * np.sqrt((1 + pan) / 2)
        self.L[i:i + m] += sig[:m] * gl
        self.R[i:i + m] += sig[:m] * gr


def reverb(x, seconds=1.8, seed=1, dark=3500):
    n = int(seconds * SR)
    t = np.arange(n) / SR
    rng = np.random.default_rng(seed)
    ir = rng.normal(0, 1, n) * np.exp(-t * 6.9 / seconds)
    b, a = butter(1, dark / (SR / 2))
    ir = lfilter(b, a, ir)
    ir[: int(0.012 * SR)] = 0                 # небольшая пауза до отражений
    ir /= np.sqrt((ir ** 2).sum())
    return fftconvolve(x, ir)[: len(x)]


def finish(tr, wet=0.28, name="out", outdir="."):
    L, R = tr.L, tr.R
    L = L + wet * reverb(L, seed=1)
    R = R + wet * reverb(R, seed=2)
    # бесшовная петля: хвост после конца прибавляем к началу
    for ch in (L, R):
        tail = ch[tr.n:]
        ch[:len(tail)] += tail
    L, R = L[:tr.n], R[:tr.n]
    peak = max(np.abs(L).max(), np.abs(R).max()) + 1e-9
    st = np.stack([L, R], axis=1) / peak * 0.85
    raw = (st * 32767).astype(np.int16).tobytes()
    os.makedirs(outdir, exist_ok=True)
    out = os.path.join(outdir, f"{name}.mp3")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "s16le", "-ar", str(SR), "-ac", "2", "-i", "-",
                    "-af", "loudnorm=I=-17:TP=-1.5:LRA=9", "-ar", "44100", "-c:a", "libmp3lame", "-q:a", "3", out],
                   input=raw, check=True)
    return out


# ---------------- пьесы ----------------
def wonder(outdir):
    bpm = 72
    beat = 60 / bpm
    bar = 4 * beat
    tr = Track(16 * bar)
    chords = [["F3", "A3", "C4", "E4"], ["G3", "B3", "D4", "E4"], ["E3", "G3", "B3", "D4"], ["A3", "C4", "E4", "G4"]]
    roots = ["F2", "G2", "E2", "A2"]
    arps = [["A4", "C5", "E5", "F5", "E5", "C5", "A4", "C5"], ["B4", "D5", "E5", "G5", "E5", "D5", "B4", "D5"],
            ["G4", "B4", "D5", "E5", "D5", "B4", "G4", "B4"], ["A4", "C5", "E5", "G5", "E5", "C5", "B4", "C5"]]
    melody = [[("E5", 2), ("G5", 1), ("A5", 1)], [("G5", 3), ("D5", 1)], [("E5", 2), ("B4", 2)], [("C5", 4)]]
    for b in range(16):
        c = b % 4
        t0 = b * bar
        tr.add(pad([hz(mid(x)) for x in chords[c]], bar), t0, 0.55)
        tr.add(bass(hz(mid(roots[c])), beat * 1.8), t0, 0.5)
        tr.add(bass(hz(mid(roots[c])), beat * 1.5), t0 + 2 * beat, 0.3)
        sec = b // 4
        if sec == 0:
            for k in (0, 2):
                tr.add(celesta(hz(mid(arps[c][k * 2])), 2.0), t0 + k * 2 * beat, 0.22, pan=-0.3)
        else:
            for k, nn in enumerate(arps[c]):
                g = 0.2 if sec != 2 else 0.13
                tr.add(celesta(hz(mid(nn)), 1.8), t0 + k * beat / 2, g * (1.0 if k % 2 == 0 else 0.75),
                       pan=-0.35 if k % 2 else 0.35)
        if sec == 2 or (sec == 3 and c < 2):
            t = t0
            for nn, d in melody[c]:
                tr.add(flute(hz(mid(nn)), d * beat * 0.95), t, 0.16, pan=0.1)
                t += d * beat
    return finish(tr, 0.35, "wonder", outdir)


def playful(outdir):
    bpm = 112
    beat = 60 / bpm
    bar = 4 * beat
    tr = Track(16 * bar)
    chords = [["F4", "A4", "C5"], ["D4", "F4", "A4"], ["Bb3", "D4", "F4"], ["C4", "E4", "G4"]]
    roots = ["F2", "D2", "Bb1", "C2"]
    fifths = ["C3", "A2", "F2", "G2"]
    mel = [["C5", "D5", "F5", "A5", "G5", "F5", "D5", "C5"], ["D5", "F5", "A5", "F5", "E5", "D5", "C5", "A4"],
           ["Bb4", "D5", "F5", "D5", "C5", "Bb4", "A4", "G4"], ["G4", "C5", "E5", "G5", "F5", "E5", "D5", "E5"]]
    for b in range(16):
        c = b % 4
        t0 = b * bar
        sec = b // 4
        # бас: раз — квинта — октава — квинта
        for k, (nn, d) in enumerate([(roots[c], 0), (fifths[c], 1.5), (roots[c], 2), (fifths[c], 3.5)]):
            f = hz(mid(nn) + (12 if k == 2 else 0))
            tr.add(pluck(f, 0.5, damp=0.993, bright=0.35), t0 + d * beat, 0.42)
        # пиццикато-аккорды на «и»
        for k in range(4):
            for j, nn in enumerate(chords[c]):
                tr.add(pluck(hz(mid(nn)), 0.25, damp=0.985, bright=0.7), t0 + (k + 0.5) * beat + j * 0.006, 0.16,
                       pan=(-0.4, 0.0, 0.4)[j])
        if sec in (1, 3) or (sec == 2 and b % 2 == 1):
            for k, nn in enumerate(mel[c]):
                if sec == 2 and k % 2:
                    continue
                tr.add(marimba(hz(mid(nn)), 0.8), t0 + k * beat / 2, 0.3 * (1 if k % 2 == 0 else 0.8), pan=0.25)
        if sec != 2:
            for k in (0, 2):
                tr.add(kick(), t0 + k * beat, 0.42)
            for k in (1, 3):
                tr.add(snap(), t0 + k * beat, 0.12, pan=0.1)
        for k in range(8):
            tr.add(shaker(), t0 + k * beat / 2, 0.05 if k % 2 else 0.035, pan=0.5)
    return finish(tr, 0.2, "playful", outdir)


def japan(outdir):
    bpm = 88
    beat = 60 / bpm
    bar = 4 * beat
    tr = Track(16 * bar)
    phrase_a = [("A4", 1), ("B4", .5), ("D5", .5), ("E5", 1), ("D5", .5), ("B4", .5), ("A4", 2), ("G4", 1), ("A4", 1)]
    phrase_b = [("D5", 1), ("E5", .5), ("G5", .5), ("A5", 1), ("G5", .5), ("E5", .5), ("D5", 3), (None, 1)]
    phrase_c = [("B4", 1), ("A4", .5), ("G4", .5), ("E4", 1), ("G4", 1), ("A4", 3), (None, 1)]
    arp = ["D3", "A3", "D4", "E4", "A4", "E4", "D4", "A3"]
    flute_line = [("A4", 4), ("B4", 2), ("D5", 2), ("E5", 4), ("D5", 4), ("B4", 3), ("A4", 5), ("G4", 4), ("A4", 4)]

    def play(phr, start, gain=0.5, pan=0.15):
        t = start
        for nn, d in phr:
            if nn:
                tr.add(pluck(hz(mid(nn)), max(0.6, d * beat * 1.3), damp=0.9975, bright=0.85), t, gain, pan)
                # «тремоло» кото на длинных нотах
                if d >= 2:
                    for r in range(1, 4):
                        tr.add(pluck(hz(mid(nn)), 0.4, damp=0.996, bright=0.8), t + r * beat * 0.5, gain * 0.35, pan)
            t += d * beat

    for b in range(16):
        t0 = b * bar
        sec = b // 4
        if b % 2 == 0:
            tr.add(pad([hz(mid(x)) for x in ("D3", "A3", "E4")], 2 * bar, attack=1.5), t0, 0.35)
            tr.add(bass(hz(mid("D2")), 2 * bar * 0.9), t0, 0.32)
        tr.add(taiko(), t0, 0.5 if sec != 2 else 0.3)
        if b % 2 == 1:
            tr.add(taiko(), t0 + 2.5 * beat, 0.25)
        if sec in (1, 3):
            tr.add(wood(1250), t0 + 3.5 * beat, 0.12, pan=-0.4)
        if sec == 2:                     # середина: арпеджио кото + флейта
            for k, nn in enumerate(arp):
                tr.add(pluck(hz(mid(nn)), 0.9, damp=0.997, bright=0.75), t0 + k * beat / 2, 0.22,
                       pan=-0.3 if k % 2 else 0.3)
    play(phrase_a, 0 * bar, 0.5)
    play(phrase_b, 2 * bar, 0.5)
    play(phrase_a, 4 * bar, 0.5)
    play(phrase_c, 6 * bar, 0.5)
    t = 8 * bar
    for nn, d in flute_line:
        tr.add(flute(hz(mid(nn)), d * beat * 0.95), t, 0.2, pan=-0.1)
        t += d * beat
    play(phrase_b, 12 * bar, 0.45)
    play(phrase_c, 14 * bar, 0.45)
    return finish(tr, 0.32, "japan", outdir)


def think(outdir):
    bpm = 96
    beat = 60 / bpm
    bar = 4 * beat
    tr = Track(16 * bar)
    chords = [["A3", "C4", "E4"], ["F3", "A3", "C4", "E4"], ["C4", "E4", "G4"], ["G3", "B3", "D4"]]
    roots = ["A2", "F2", "C3", "G2"]
    ost = [["A4", "C5", "E5", "C5", "D5", "C5", "E5", "C5"], ["A4", "C5", "F5", "C5", "E5", "C5", "F5", "C5"],
           ["G4", "C5", "E5", "C5", "D5", "C5", "E5", "G5"], ["G4", "B4", "D5", "B4", "D5", "B4", "G5", "D5"]]
    question = [("E5", 0), ("G5", 0.5), ("A5", 1.0)]
    for b in range(16):
        c = b % 4
        t0 = b * bar
        sec = b // 4
        tr.add(pad([hz(mid(x)) for x in chords[c]], bar), t0, 0.32)
        tr.add(bass(hz(mid(roots[c])), beat * 1.7), t0, 0.42)
        tr.add(bass(hz(mid(roots[c])), beat * 1.2), t0 + 2 * beat, 0.25)
        for k, nn in enumerate(ost[c]):
            if sec == 0 and k % 2:
                continue
            tr.add(marimba(hz(mid(nn)), 0.9), t0 + k * beat / 2, 0.26 * (1 if k % 2 == 0 else 0.75),
                   pan=0.3 if k % 2 else -0.2)
        for k in range(4):                       # тиканье часов
            tr.add(wood(1500 if k % 2 == 0 else 1150, 0.05), t0 + k * beat, 0.06, pan=0.55)
        if c == 3 and sec in (1, 3):             # «вопрос?» — восходящие звоночки
            for nn, d in question:
                tr.add(celesta(hz(mid(nn)), 1.6), t0 + 2 * beat + d * beat, 0.2, pan=-0.3)
    return finish(tr, 0.25, "think", outdir)


PIECES = {"wonder": wonder, "playful": playful, "japan": japan, "think": think}

if __name__ == "__main__":
    outdir = sys.argv[1] if len(sys.argv) > 1 else "assets/music"
    for name, fn in PIECES.items():
        print(fn(outdir))
