"""Сборщик видео: задание -> звук -> анимация -> видео в Telegram.

Запуск:  python -m factory.render jobs/example.json
Переменные окружения:
  TELEGRAM_BOT_TOKEN — токен бота (секрет GitHub)
  QUALITY            — draft (540x960, быстро), final (1080x1920) или test (270x480, автотесты)
"""
import json
import os
import subprocess
import sys
import traceback
import urllib.request
import urllib.parse

BUILD = os.environ.get("BUILD_DIR", "build")
TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")


# ---------- Telegram ----------
def tg_api(method, data=None, files=None):
    url = f"https://api.telegram.org/bot{TOKEN}/{method}"
    if files:
        # с пределом времени и повторами (раньше curl мог висеть без конца)
        cmd = ["curl", "-s", "-X", "POST", "--max-time", "600", "--retry", "2", "--retry-delay", "10", url]
        for k, v in (data or {}).items():
            cmd += ["--form-string", f"{k}={v}"]
        for k, path in files.items():
            cmd += ["-F", f"{k}=@{path}"]
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=1900).stdout
        return json.loads(out or "{}")
    body = urllib.parse.urlencode(data or {}).encode()
    with urllib.request.urlopen(url, data=body, timeout=60) as r:
        return json.loads(r.read().decode())


def tg_download(file_id, dst, tries=3):
    """Голос из Telegram: с таймаутом и повторами (раньше без таймаута — сборка могла зависнуть на скачивании)."""
    import time
    for attempt in range(tries):
        try:
            info = tg_api("getFile", {"file_id": file_id})
            path = info["result"]["file_path"]
            with urllib.request.urlopen(f"https://api.telegram.org/file/bot{TOKEN}/{path}", timeout=120) as r, \
                    open(dst, "wb") as f:
                while True:
                    chunk = r.read(1 << 16)
                    if not chunk:
                        break
                    f.write(chunk)
            return
        except Exception:
            if attempt == tries - 1:
                raise
            time.sleep(5 * (attempt + 1))


def tg_message(chat_id, text):
    if TOKEN and chat_id:
        try:
            tg_api("sendMessage", {"chat_id": chat_id, "text": text})
        except Exception:
            pass


# ---------- Звук ----------
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from factory import look as _look  # noqa: E402
_L = _look.load()
TEMPO = float(os.environ.get("VOICE_TEMPO", _L["voice_tempo"]))   # ускорение речи без изменения тембра


def voice_filter(tempo):
    return ",".join([
        "highpass=f=80",                                   # убрать гул
        "afftdn=nf=-25",                                   # шумоподавление
        "silenceremove=start_periods=1:start_threshold=-45dB",
        "areverse,silenceremove=start_periods=1:start_threshold=-45dB,areverse",  # обрезать паузы
        "equalizer=f=250:t=q:w=1:g=-2",                    # меньше «бубнения»
        "equalizer=f=3500:t=q:w=1.2:g=3",                  # больше разборчивости
        "deesser",                                         # мягче «с» и «ш»
        "acompressor=threshold=-20dB:ratio=3:attack=10:release=150:makeup=2",  # ровная громкость
        f"atempo={tempo:.3f}",                             # бодрее темп
        "loudnorm=I=-16:TP=-1.5",                          # стандарт громкости YouTube
    ])


def clean_audio(src, dst, tempo=TEMPO):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", src, "-af", voice_filter(tempo),
                    "-ar", "44100", "-ac", "1", dst], check=True)


def has_audio(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index",
                          "-of", "csv=p=0", path], capture_output=True, text=True).stdout
    return bool(out.strip())


def add_music(video, out, music, volume=None):
    """Тихая музыка под голосом; при речи музыка автоматически приглушается."""
    volume = _L["music_volume"] if volume is None else volume
    d = duration(video)
    fade = f"volume={volume},afade=t=in:d=1,afade=t=out:st={max(0, d - 2):.2f}:d=2"
    if has_audio(video):
        fc = (f"[0:a]apad=whole_dur={d:.2f},asplit=2[v1][v2];"      # звук короче видео — дополняем тишиной
              f"[1:a]{fade}[m];"
              f"[m][v1]sidechaincompress=threshold=0.03:ratio=6:attack=30:release=400[md];"
              f"[v2][md]amix=inputs=2:duration=first:normalize=0[a]")
    else:                      # в ролике нет звука совсем — только музыка
        fc = f"[1:a]{fade},atrim=0:{d:.2f}[a]"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", video, "-stream_loop", "-1", "-i", music,
                    "-filter_complex", fc, "-map", "0:v", "-map", "[a]", "-c:v", "copy",
                    "-c:a", "aac", "-b:a", "160k", "-shortest", out], check=True)


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MUSIC_EXT = (".mp3", ".m4a", ".ogg", ".oga", ".wav", ".aac", ".flac", ".opus")


def music_files():
    """Своя музыка канала (assets/music) + музыка, которую Гала прислала боту (data/music)."""
    import glob
    data = os.environ.get("DATA_DIR") or os.path.join(ROOT, "data")
    out = []
    for d in (os.path.join(ROOT, "assets", "music"), os.path.join(data, "music")):
        out += sorted(f for f in glob.glob(os.path.join(d, "*")) if f.lower().endswith(MUSIC_EXT))
    return out


def pick_music(job):
    import random
    files = music_files()
    want = str(job.get("music") or "auto").strip().lower()
    if want in ("none", "нет", "off") or not files or _L["music_volume"] <= 0:
        return None
    if want not in ("auto", ""):
        for f in files:
            if os.path.splitext(os.path.basename(f))[0].lower() == want:
                return f
        for f in files:
            if want in os.path.basename(f).lower():
                return f
    own = [f for f in files if os.sep + "assets" + os.sep in f] or files
    return random.Random(job.get("title", "")).choice(own)


def duration(path):
    out = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                   "-of", "csv=p=0", path]).decode().strip()
    return float(out)


def prepare(job):
    os.makedirs(f"{BUILD}/audio", exist_ok=True)
    for i, sc in enumerate(job["scenes"]):
        raw = None
        if sc.get("audio_file_id"):
            raw = f"{BUILD}/audio/raw{i}.oga"
            tg_download(sc["audio_file_id"], raw)
        elif sc.get("audio_path"):
            raw = sc["audio_path"]
        if raw:
            dst = f"{BUILD}/audio/s{i}.mp3"
            clean_audio(raw, dst, float(job.get("tempo", TEMPO)))
            sc["audio"] = dst
            sc["dur"] = round(duration(dst) + 0.2, 2)
        else:
            # без голоса: длительность по длине текста (для тестов)
            sc["dur"] = sc.get("dur") or round(1.2 + 0.075 * len(sc.get("sub", "")), 2)
        # рот Зерека: по громкости записанного голоса, а в превью — по слогам текста
        try:
            from factory import talk
            sc["mouth"] = (talk.envelope_from_audio(sc["audio"]) if sc.get("audio")
                           else talk.envelope_from_text(sc.get("sub", ""), float(sc["dur"])))
        except Exception as e:
            print("mouth:", e)
    path = f"{BUILD}/job.json"
    json.dump(job, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return path


# ---------- Рендер ----------
SIZES = {"draft": (540, 960), "final": (1080, 1920), "test": (270, 480)}    # test — мини-сборка автотестов
# превью — 15 кадров/с (аудит 08, шаг 6: собирается ≈ вдвое быстрее; тайминг тот же), финал — 30.
# PREVIEW_FPS=30 в .env — вернуть превью 30 кадров/с.
FRAME_RATE = {"test": 15, "draft": int(os.environ.get("PREVIEW_FPS", "15") or 15)}


def render(job_path, quality):
    from manim import config, tempconfig
    w, h = SIZES.get(quality, SIZES["final"])
    os.environ["JOB_FILE"] = job_path
    opts = {"pixel_width": w, "pixel_height": h, "frame_width": 9, "frame_height": 16,
            "frame_rate": FRAME_RATE.get(quality, 30), "media_dir": f"{BUILD}/media", "output_file": "short",
            "disable_caching": True, "verbosity": "WARNING", "progress_bar": "none"}
    with tempconfig(opts):
        from factory.scenes import Short
        sc = Short()
        sc.render()
        return str(sc.renderer.file_writer.movie_file_path)


# ---------- Кэш сцен (аудит 08, шаг 7) ----------
# Каждая сцена со своим переходом — отдельный клип; клип с тем же ключом (сцена, голос, вид, код завода, качество)
# берётся из кэша. Правка одной сцены из 6 → собирается 1 клип вместо всего ролика. Включается /кэш в боте
# (job["scene_cache"]); любой сбой — обычная сборка целиком.
def _file_sig(path):
    import hashlib
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def _code_sig():
    """Отпечаток кода завода и общего вида: поменялся — старые клипы не годятся."""
    import glob
    import hashlib
    h = hashlib.sha1()
    for f in sorted(glob.glob(os.path.join(ROOT, "factory", "*.py"))):
        h.update(open(f, "rb").read())
    h.update(json.dumps(_L, sort_keys=True, ensure_ascii=False).encode())
    try:
        import manim
        h.update(str(manim.__version__).encode())
    except Exception:
        pass
    return h.hexdigest()[:16]


def _vdur(path, fps):
    """Длина видео клипа ровно по числу кадров: при склейке время каждого клипа задаётся явно —
    иначе на стыках копятся доли кадра, и к концу ролика картинка отстаёт от голоса."""
    out = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_packets",
                                   "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", path]).decode().strip()
    return int(out.split(",")[0]) / float(fps)


def render_cached(job_path, quality, cache_dir):
    """Сборка по сценам с кэшем → (путь к видео, сколько сцен собрано заново, всего сцен)."""
    import hashlib
    import shutil
    from factory.scenes import pick_transition
    job = json.load(open(job_path, encoding="utf-8"))
    scenes, n = job["scenes"], len(job["scenes"])
    w, h = SIZES.get(quality, SIZES["final"])
    fps = FRAME_RATE.get(quality, 30)
    code = _code_sig()
    os.makedirs(cache_dir, exist_ok=True)
    media = {str(k): v for k, v in (job.get("media_files") or {}).items()}
    msig = {}
    for k, v in media.items():
        pth = v.get("path") if isinstance(v, dict) else v
        try:
            msig[k] = [os.path.getsize(pth), int(os.path.getmtime(pth))]
        except (OSError, TypeError):
            msig[k] = None
    clips, made, warns, t0 = [], 0, [], 0.0
    for i, sc in enumerate(scenes):
        kind = "end" if i == n - 1 else pick_transition(scenes, i)
        keysrc = {k: v for k, v in sc.items() if k not in ("audio", "audio_file_id", "audio_path")}
        keysrc.update(_audio=_file_sig(sc["audio"]) if sc.get("audio") else "", _i=i, _kind=kind,
                      _q=[quality, w, h, fps], _code=code, _media=msig)
        key = hashlib.sha1(json.dumps(keysrc, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()[:24]
        clip, meta = os.path.join(cache_dir, key + ".mp4"), os.path.join(cache_dir, key + ".json")
        if not (os.path.exists(clip) and os.path.exists(meta)):
            sub = {k: v for k, v in job.items() if k != "scenes"}
            sub.update(scenes=[sc], _single=True, _index=i, _kind=kind, _last=i == n - 1, _t0=round(t0, 3))
            sub_path = os.path.join(BUILD, f"scene_{i}.json")
            json.dump(sub, open(sub_path, "w", encoding="utf-8"), ensure_ascii=False)
            from factory import scenes as SC
            del SC.WARNINGS[:]
            mp4 = _render_one(sub_path, quality, f"scene_{i}")
            tmp = clip + ".part.mp4"
            shutil.copy(mp4, tmp)
            os.replace(tmp, clip)
            json.dump({"warnings": list(SC.WARNINGS), "dur": _vdur(clip, fps)}, open(meta, "w", encoding="utf-8"),
                      ensure_ascii=False)
            made += 1
        info = json.load(open(meta, encoding="utf-8"))
        os.utime(clip)                                       # кэш чистится по давности использования
        clips.append((clip, float(info.get("dur") or _vdur(clip, fps))))
        warns += info.get("warnings") or []
        t0 += clips[-1][1]
    # склейка: видео — без перекодирования; звук каждой сцены — ровно по длине её видео, потом одной дорожкой
    lst_v, lst_a = os.path.join(BUILD, "clips.txt"), os.path.join(BUILD, "audio.txt")
    with open(lst_v, "w") as fv, open(lst_a, "w") as fa:
        for j, (clip, d) in enumerate(clips):
            wav = os.path.join(BUILD, f"a{j}.wav")
            if has_audio(clip):
                subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", clip, "-vn", "-af",
                                f"apad=whole_dur={d:.3f},atrim=0:{d:.3f}", "-ar", "44100", "-ac", "2", wav], check=True)
            else:
                subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                                "anullsrc=r=44100:cl=stereo", "-t", f"{d:.3f}", wav], check=True)
            fv.write(f"file '{os.path.abspath(clip)}'\nduration {d:.6f}\n")
            fa.write(f"file '{os.path.abspath(wav)}'\n")
    vid, aud, out = (os.path.join(BUILD, x) for x in ("joined_v.mp4", "joined_a.wav", "short.mp4"))
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", lst_v, "-an",
                    "-c", "copy", vid], check=True)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", lst_a, "-c", "copy",
                    aud], check=True)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", vid, "-i", aud, "-map", "0:v", "-map", "1:a",
                    "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", out], check=True)
    starts, acc = [], 0.0
    for _, d in clips:
        starts.append(round(acc, 2))
        acc += d
    json.dump(warns, open(os.path.join(BUILD, "warnings.json"), "w", encoding="utf-8"), ensure_ascii=False)
    json.dump({"starts": starts, "end": round(acc - 0.3, 2), "cached": n - made},
              open(os.path.join(BUILD, "timing.json"), "w", encoding="utf-8"))
    return out, made, n


def _render_one(job_path, quality, name):
    """Одна сцена (кэш сцен): свой файл и своя папка Manim."""
    from manim import tempconfig
    w, h = SIZES.get(quality, SIZES["final"])
    os.environ["JOB_FILE"] = job_path
    opts = {"pixel_width": w, "pixel_height": h, "frame_width": 9, "frame_height": 16,
            "frame_rate": FRAME_RATE.get(quality, 30), "media_dir": f"{BUILD}/media/{name}", "output_file": name,
            "disable_caching": True, "verbosity": "WARNING", "progress_bar": "none"}
    with tempconfig(opts):
        from factory.scenes import Short
        sc = Short()
        sc.render()
        return str(sc.renderer.file_writer.movie_file_path)


def clean_cache(cache_dir, days=10):
    """Клипы, которыми не пользовались N дней, — удалить. → сколько файлов удалено."""
    import time
    n = 0
    for f in os.listdir(cache_dir) if os.path.isdir(cache_dir) else []:
        p = os.path.join(cache_dir, f)
        if os.path.isfile(p) and os.path.getmtime(p) < time.time() - days * 86400:
            os.remove(p)
            n += 1
    return n


def main():
    job_file = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("JOB_PATH", "jobs/example.json")
    if os.environ.get("JOB_JSON", "").strip() not in ("", "null", "{}"):
        job = json.loads(os.environ["JOB_JSON"])
    else:
        job = json.load(open(job_file, encoding="utf-8"))
    chat = job.get("chat_id") or os.environ.get("CHAT_ID", "")
    quality = job.get("quality") or os.environ.get("QUALITY") or "draft"
    try:
        if not job.get("quiet"):
            tg_message(chat, f"🎬 Собираю «{job.get('title', 'видео')}» ({'черновик' if quality == 'draft' else 'финал'})…")
        path = prepare(job)
        video = None
        if job.get("scene_cache"):
            try:
                video, made, n = render_cached(path, quality, job.get("cache_dir") or os.path.join(BUILD, "cache"))
                print(f"SCENE_CACHE: собрано заново {made} из {n} сцен")
            except Exception:
                traceback.print_exc()
                print("SCENE_CACHE: не вышло — собираю целиком")
                video = None
        if not video:
            video = render(path, quality)
        music = pick_music(job)
        if music:
            mixed = os.path.join(BUILD, "short_music.mp4")
            add_music(video, mixed, music)
            video = mixed
        if os.environ.get("VIDEO_OUT"):
            import shutil
            shutil.copy(video, os.environ["VIDEO_OUT"])
        size_mb = os.path.getsize(video) / 1e6
        print(f"OK: {video} ({size_mb:.1f} MB)")
        if TOKEN and chat:
            cap = job.get("caption") or f"✅ {job.get('title', '')}\n{'Черновик 540p' if quality == 'draft' else 'Финал 1080p'}"
            data = {"chat_id": chat, "caption": cap, "supports_streaming": "true"}
            if job.get("reply_markup"):
                data["reply_markup"] = json.dumps(job["reply_markup"])
            res = tg_api("sendVideo", data, files={"video": video})
            if res.get("ok"):
                print(f"TG_MSG_ID={res['result']['message_id']}")   # бот запомнит, чтобы принимать правки ответом
            else:
                tg_message(chat, f"⚠️ Видео собрано, но Telegram не принял: {res.get('description')}")
    except Exception as e:
        traceback.print_exc()
        tg_message(chat, f"❌ Ошибка сборки: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
