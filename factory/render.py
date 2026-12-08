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
