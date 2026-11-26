"""Сборщик видео: задание -> звук -> анимация -> видео в Telegram.

Запуск:  python -m factory.render jobs/example.json
Переменные окружения:
  TELEGRAM_BOT_TOKEN — токен бота (секрет GitHub)
  QUALITY            — draft (540x960, быстро) или final (1080x1920)
"""
import json
import os
import subprocess
import sys
import traceback
import urllib.request
import urllib.parse

BUILD = "build"
TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")


# ---------- Telegram ----------
def tg_api(method, data=None, files=None):
    url = f"https://api.telegram.org/bot{TOKEN}/{method}"
    if files:
        cmd = ["curl", "-s", "-X", "POST", url]
        for k, v in (data or {}).items():
            cmd += ["--form-string", f"{k}={v}"]
        for k, path in files.items():
            cmd += ["-F", f"{k}=@{path}"]
        out = subprocess.run(cmd, capture_output=True, text=True).stdout
        return json.loads(out or "{}")
    body = urllib.parse.urlencode(data or {}).encode()
    with urllib.request.urlopen(url, data=body, timeout=60) as r:
        return json.loads(r.read().decode())


def tg_download(file_id, dst):
    info = tg_api("getFile", {"file_id": file_id})
    path = info["result"]["file_path"]
    urllib.request.urlretrieve(f"https://api.telegram.org/file/bot{TOKEN}/{path}", dst)


def tg_message(chat_id, text):
    if TOKEN and chat_id:
        try:
            tg_api("sendMessage", {"chat_id": chat_id, "text": text})
        except Exception:
            pass


# ---------- Звук ----------
AF = ("highpass=f=80,afftdn=nf=-25,"
      "silenceremove=start_periods=1:start_threshold=-45dB,areverse,"
      "silenceremove=start_periods=1:start_threshold=-45dB,areverse,"
      "loudnorm=I=-16:TP=-1.5")


def clean_audio(src, dst):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", src, "-af", AF,
                    "-ar", "44100", "-ac", "1", dst], check=True)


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
            clean_audio(raw, dst)
            sc["audio"] = dst
            sc["dur"] = round(duration(dst) + 0.2, 2)
        else:
            # без голоса: длительность по длине текста (для тестов)
            sc["dur"] = sc.get("dur") or round(1.2 + 0.075 * len(sc.get("sub", "")), 2)
    path = f"{BUILD}/job.json"
    json.dump(job, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return path


# ---------- Рендер ----------
def render(job_path, quality):
    from manim import config, tempconfig
    w, h = (540, 960) if quality == "draft" else (1080, 1920)
    os.environ["JOB_FILE"] = job_path
    opts = {"pixel_width": w, "pixel_height": h, "frame_width": 9, "frame_height": 16,
            "frame_rate": 30, "media_dir": f"{BUILD}/media", "output_file": "short",
            "disable_caching": False, "verbosity": "WARNING", "progress_bar": "none"}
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
        tg_message(chat, f"🎬 Собираю «{job.get('title', 'видео')}» ({'черновик' if quality == 'draft' else 'финал'})…")
        path = prepare(job)
        video = render(path, quality)
        size_mb = os.path.getsize(video) / 1e6
        print(f"OK: {video} ({size_mb:.1f} MB)")
        if TOKEN and chat:
            cap = f"✅ {job.get('title', '')}\n{'Черновик 540p' if quality == 'draft' else 'Финал 1080p'}"
            data = {"chat_id": chat, "caption": cap, "supports_streaming": "true"}
            if job.get("reply_markup"):
                data["reply_markup"] = json.dumps(job["reply_markup"])
            res = tg_api("sendVideo", data, files={"video": video})
            if not res.get("ok"):
                tg_message(chat, f"⚠️ Видео собрано, но Telegram не принял: {res.get('description')}")
    except Exception as e:
        traceback.print_exc()
        tg_message(chat, f"❌ Ошибка сборки: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
