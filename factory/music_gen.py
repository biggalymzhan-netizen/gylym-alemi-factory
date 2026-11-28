"""Своя фоновая музыка канала — на настоящих записанных инструментах.

Ноты сочинены здесь (авторские права — у канала), звучат через FluidSynth и банк звуков FluidR3_GM
(лицензия MIT: можно в монетизируемых роликах). Петли бесшовные: хвост реверберации переносится в начало.

Перегенерировать (на сервере не нужно — готовые mp3 лежат в assets/music):
  apt install fluidsynth fluid-soundfont-gm && pip install mido
  python -m factory.music_gen assets/music
Пьесы:
  wonder  — тайна, космос, ночь: фортепиано, струнные, челеста, арфа (72 уд/мин)
  playful — весёлые опыты: пиццикато, фагот, кларнет, ксилофон (112)
  japan   — «Зерек Жапонияда»: кото, сякухати, тайко, пентатоника (88)
  think   — «почему?»: маримба, пиццикато, тиканье часов (96)
"""
import os
import subprocess
import sys
import tempfile

import numpy as np

SF2 = os.environ.get("SF2", "/usr/share/sounds/sf2/FluidR3_GM.sf2")
SR = 44100
NOTE = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
DRUMS = 9
# General MIDI (с нуля)
PIANO, CELESTA, GLOCK, MARIMBA, XYLO = 0, 8, 9, 12, 13
CONTRABASS, PIZZ, HARP, STRINGS = 43, 45, 46, 49
BASSOON, CLARINET, FLUTE, SHAKUHACHI = 70, 71, 73, 77
KOTO, WOODBLOCK, TAIKO = 107, 115, 116


def m(name):
    """'Bb3' → номер MIDI."""
    n = NOTE[name[0]]
    rest = name[1:]
    if rest[:1] == "#":
        n, rest = n + 1, rest[1:]
    elif rest[:1] == "b":
        n, rest = n - 1, rest[1:]
    return 12 * (int(rest) + 1) + n


class Song:
    def __init__(self, bpm, bars, beats=4):
        self.bpm, self.bars, self.beats = bpm, bars, beats
        self.tpb = 480
        self.ev = {}                 # канал → [(тик, сообщение)]
        self.setup = {}

    @property
    def seconds(self):
        return self.bars * self.beats * 60 / self.bpm

    def inst(self, ch, program, volume=100, pan=64, reverb=70, chorus=10):
        self.setup[ch] = (program, volume, pan, reverb, chorus)

    def note(self, ch, pitch, beat, dur, vel=70):
        if isinstance(pitch, str):
            pitch = m(pitch)
        a, b = int(beat * self.tpb), int((beat + dur) * self.tpb)
        self.ev.setdefault(ch, []).append((a, 1, pitch, max(1, min(127, int(vel)))))
        self.ev.setdefault(ch, []).append((max(a + 1, b), 0, pitch, 0))

    def chord(self, ch, pitches, beat, dur, vel=60, strum=0.0):
        for i, p in enumerate(pitches):
            self.note(ch, p, beat + i * strum, dur - i * strum, vel)

    def save(self, path):
        import mido
        mf = mido.MidiFile(ticks_per_beat=self.tpb)
        meta = mido.MidiTrack()
        meta.append(mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(self.bpm), time=0))
        mf.tracks.append(meta)
        end = int((self.bars * self.beats + 4 * self.bpm / 60) * self.tpb)     # +4 с на хвост реверберации
        for ch in sorted(set(self.ev) | set(self.setup)):
            tr = mido.MidiTrack()
            msgs = []
            if ch in self.setup and ch != DRUMS:
                prog, vol, pan, rev, cho = self.setup[ch]
                msgs.append((0, mido.Message("program_change", channel=ch, program=prog)))
            if ch in self.setup:
                prog, vol, pan, rev, cho = self.setup[ch]
                for cc, v in ((7, vol), (10, pan), (91, rev), (93, cho)):
                    msgs.append((0, mido.Message("control_change", channel=ch, control=cc, value=v)))
            for t, on, p, v in sorted(self.ev.get(ch, []), key=lambda e: (e[0], e[1])):
                msgs.append((t, mido.Message("note_on" if on else "note_off", channel=ch, note=p, velocity=v)))
            msgs.append((end, mido.Message("control_change", channel=ch, control=7, value=0 if False else 100)))
            last = 0
            for t, msg in sorted(msgs, key=lambda x: x[0]):
                tr.append(msg.copy(time=t - last))
                last = t
            mf.tracks.append(tr)
        mf.save(path)


def render(song, name, outdir, gain=0.45):
    """MIDI → FluidSynth → бесшовная петля → громкость как у остальных → mp3."""
    os.makedirs(outdir, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        mid, wav = os.path.join(tmp, "s.mid"), os.path.join(tmp, "s.wav")
        song.save(mid)
        subprocess.run(["fluidsynth", "-ni", "-g", str(gain), "-r", str(SR), "-F", wav, SF2, mid],
                       check=True, capture_output=True)
        raw = subprocess.run(["ffmpeg", "-v", "error", "-i", wav, "-f", "s16le", "-ac", "2", "-ar", str(SR), "-"],
                             capture_output=True, check=True).stdout
    x = np.frombuffer(raw, np.int16).astype(np.float32).reshape(-1, 2) / 32768
    n = int(song.seconds * SR)
    if len(x) < n:
        x = np.vstack([x, np.zeros((n - len(x), 2), np.float32)])
    loop = x[:n].copy()
    tail = x[n:]
    loop[:len(tail)] += tail[:n]
    loop /= max(1e-6, np.abs(loop).max()) / 0.85
    out = os.path.join(outdir, f"{name}.mp3")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "s16le", "-ar", str(SR), "-ac", "2", "-i", "-",
                    "-af", "loudnorm=I=-17:TP=-1.5:LRA=9", "-ar", "44100", "-c:a", "libmp3lame", "-q:a", "2", out],
                   input=(loop * 32767).astype(np.int16).tobytes(), check=True)
    return out


# ---------------- пьесы ----------------
def wonder(outdir):
    s = Song(72, 16)
    s.inst(0, PIANO, 95, 64, 80)
    s.inst(1, STRINGS, 80, 64, 90, 30)
    s.inst(2, CELESTA, 90, 76, 90)
    s.inst(3, HARP, 85, 52, 80)
    pads = [["F3", "A3", "C4", "E4"], ["G3", "B3", "D4", "E4"], ["E3", "G3", "B3", "D4"], ["A3", "C4", "E4", "G4"]]
    lows = [("F2", "C3"), ("G2", "D3"), ("E2", "B2"), ("A2", "E3")]
    arps = [["A4", "C5", "E5", "F5", "E5", "C5", "A4", "C5"], ["B4", "D5", "E5", "G5", "E5", "D5", "B4", "D5"],
            ["G4", "B4", "D5", "E5", "D5", "B4", "G4", "B4"], ["A4", "C5", "E5", "G5", "E5", "C5", "B4", "C5"]]
    mel1 = [[("E5", 2), ("G5", 1), ("A5", 1)], [("G5", 3), ("D5", 1)], [("E5", 2), ("B4", 2)], [("C5", 4)]]
    mel2 = [[("A5", 2), ("G5", 1), ("E5", 1)], [("D5", 3), ("E5", 1)], [("B4", 2), ("D5", 2)], [("C5", 2), ("E5", 2)]]
    for b in range(16):
        c, t0, sec = b % 4, b * 4, b // 4
        s.chord(1, pads[c], t0, 4, 52)
        lo, fi = lows[c]
        s.note(0, lo, t0, 2, 58)
        s.note(0, fi, t0 + 2, 2, 48)
        if sec == 0:
            for k in (0, 2, 4, 6):
                s.note(0, arps[c][k], t0 + k / 2, 1.0, 50)
        else:
            for k, nn in enumerate(arps[c]):
                s.note(0, nn, t0 + k / 2, 0.6, (56 if k % 2 == 0 else 46) - (8 if sec == 2 else 0))
        if c == 0:                                   # арфа: лёгкий взлёт в начале каждой четверти пьесы
            for k, nn in enumerate(["F3", "A3", "C4", "E4", "F4", "A4", "C5", "E5"]):
                s.note(3, nn, t0 + k * 0.125, 1.5, 50 + k * 3)
        if sec == 1:
            s.note(2, arps[c][3], t0, 2, 62)
        if sec >= 2:
            t = t0
            for nn, d in (mel1 if sec == 2 else mel2)[c]:
                s.note(2, nn, t, d * 0.95, 72)
                t += d
    return render(s, "wonder", outdir)


def playful(outdir):
    s = Song(112, 16)
    s.inst(0, PIZZ, 100, 70, 50)
    s.inst(1, BASSOON, 95, 58, 40)
    s.inst(2, CLARINET, 92, 64, 55)
    s.inst(3, XYLO, 85, 76, 50)
    s.inst(4, GLOCK, 70, 84, 60)
    s.inst(DRUMS, 0, 90, 64, 40)
    stabs = [["F4", "A4", "C5"], ["D4", "F4", "A4"], ["Bb3", "D4", "F4"], ["C4", "E4", "G4"]]
    roots, fifths = ["F2", "D2", "Bb1", "C2"], ["C3", "A2", "F2", "G2"]
    mel = [["C5", "D5", "F5", "A5", "G5", "F5", "D5", "C5"], ["D5", "F5", "A5", "F5", "E5", "D5", "C5", "A4"],
           ["Bb4", "D5", "F5", "D5", "C5", "Bb4", "A4", "G4"], ["G4", "C5", "E5", "G5", "F5", "E5", "D5", "E5"]]
    for b in range(16):
        c, t0, sec = b % 4, b * 4, b // 4
        for k in range(4):
            s.chord(0, stabs[c], t0 + k + 0.5, 0.35, 66 if k % 2 == 0 else 58)
        for p, at, d in ((roots[c], 0, 0.45), (fifths[c], 1.5, 0.4), (m(roots[c]) + 12, 2, 0.45), (fifths[c], 3.5, 0.4)):
            s.note(1, p, t0 + at, d, 82)
        if sec in (1, 3):
            for k, nn in enumerate(mel[c]):
                s.note(2, nn, t0 + k / 2, 0.42, 80 if k % 2 == 0 else 66)
                if sec == 3 and k % 2 == 0:
                    s.note(4, m(nn) + 12, t0 + k / 2, 0.4, 48)
        if sec == 2:
            for k in range(0, 8, 2):
                s.note(3, mel[c][k], t0 + k / 2, 0.5, 70)
        if sec != 2:
            for k in (0, 2):
                s.note(DRUMS, 36, t0 + k, 0.2, 72)
            if sec != 0:
                for k in (1, 3):
                    s.note(DRUMS, 39, t0 + k, 0.2, 42)
        for k in range(8):
            s.note(DRUMS, 70, t0 + k / 2, 0.1, 30 if k % 2 else 22)
        if b % 2 == 1:
            s.note(DRUMS, 54, t0 + 3.5, 0.2, 34)
    return render(s, "playful", outdir)


def japan(outdir):
    s = Song(88, 16)
    s.inst(0, KOTO, 105, 70, 70)
    s.inst(1, SHAKUHACHI, 88, 56, 85)
    s.inst(2, STRINGS, 70, 64, 90, 30)
    s.inst(3, CONTRABASS, 85, 64, 60)
    s.inst(4, TAIKO, 100, 64, 60)
    s.inst(5, KOTO, 80, 50, 70)
    s.inst(DRUMS, 0, 80, 74, 50)
    A = [("A4", 1), ("B4", .5), ("D5", .5), ("E5", 1), ("D5", .5), ("B4", .5), ("A4", 2), ("G4", 1), ("A4", 1)]
    B = [("D5", 1), ("E5", .5), ("G5", .5), ("A5", 1), ("G5", .5), ("E5", .5), ("D5", 3), (None, 1)]
    C = [("B4", 1), ("A4", .5), ("G4", .5), ("E4", 1), ("G4", 1), ("A4", 3), (None, 1)]
    flute = [("A4", 4), ("B4", 2), ("D5", 2), ("E5", 3), ("D5", 1), ("B4", 4)]

    def koto(phr, bar, vel=86):
        t = bar * 4
        for nn, d in phr:
            if nn:
                s.note(0, nn, t, max(0.5, d * 0.95), vel)
                if d >= 2:                          # «тремоло» кото на долгих нотах
                    for r in (1, 1.5):
                        s.note(0, nn, t + r, 0.4, vel - 30)
            t += d

    for b in range(16):
        t0, sec = b * 4, b // 4
        if b % 2 == 0:
            s.chord(2, ["D3", "A3", "E4"], t0, 8, 46)
            s.note(3, "D2", t0, 7.5, 58)
        s.note(4, 41, t0, 1.5, 96 if sec != 2 else 72)         # тайко
        if b % 2 == 1:
            s.note(4, 41, t0 + 2.5, 1.0, 70)
        if sec in (1, 3):
            s.note(DRUMS, 76, t0 + 3.5, 0.2, 58)
        if sec == 2:
            for k, nn in enumerate(["D3", "A3", "D4", "E4", "A4", "E4", "D4", "A3"]):
                s.note(5, nn, t0 + k / 2, 0.9, 58)
    koto(A, 0)
    koto(B, 2)
    koto(A, 4)
    koto(C, 6)
    t = 8 * 4
    for nn, d in flute:
        s.note(1, nn, t, d * 0.95, 76)
        t += d
    koto(B, 12, 80)
    koto(C, 14, 80)
    return render(s, "japan", outdir)


def think(outdir):
    s = Song(96, 16)
    s.inst(0, MARIMBA, 100, 64, 55)
    s.inst(1, PIZZ, 95, 56, 45)
    s.inst(2, PIANO, 80, 64, 75)
    s.inst(3, STRINGS, 65, 64, 90, 30)
    s.inst(4, CELESTA, 90, 80, 85)
    s.inst(DRUMS, 0, 75, 80, 40)
    ost = [["A4", "C5", "E5", "C5", "D5", "C5", "E5", "C5"], ["A4", "C5", "F5", "C5", "E5", "C5", "F5", "C5"],
           ["G4", "C5", "E5", "C5", "D5", "C5", "E5", "G5"], ["G4", "B4", "D5", "B4", "D5", "B4", "G5", "D5"]]
    chords = [["A3", "C4", "E4"], ["F3", "A3", "C4", "E4"], ["G3", "C4", "E4"], ["G3", "B3", "D4"]]
    roots = ["A2", "F2", "C3", "G2"]
    for b in range(16):
        c, t0, sec = b % 4, b * 4, b // 4
        for k, nn in enumerate(ost[c]):
            if sec == 0 and k % 2:
                continue
            s.note(0, nn, t0 + k / 2, 0.45, 72 if k % 2 == 0 else 56)
        s.note(1, roots[c], t0, 0.6, 74)
        s.note(1, roots[c], t0 + 2, 0.6, 62)
        if sec >= 1:
            s.chord(2, chords[c], t0, 2, 46, strum=0.03)
        if sec >= 2:
            s.chord(3, chords[c], t0, 4, 40)
        for k in range(4):                           # «тик-так»
            s.note(DRUMS, 76 if k % 2 == 0 else 77, t0 + k, 0.1, 40 if k % 2 == 0 else 32)
        if c == 3 and sec in (1, 3):                 # звоночки-«вопрос?»
            for nn, at in (("E5", 2), ("G5", 2.5), ("A5", 3)):
                s.note(4, nn, t0 + at, 1.0, 74)
    return render(s, "think", outdir)


PIECES = {"wonder": wonder, "playful": playful, "japan": japan, "think": think}

if __name__ == "__main__":
    outdir = sys.argv[1] if len(sys.argv) > 1 else "assets/music"
    only = sys.argv[2:] or list(PIECES)
    for name in only:
        print(PIECES[name](outdir))
