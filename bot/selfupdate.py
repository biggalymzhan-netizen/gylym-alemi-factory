"""Обновление бота прямо из Telegram (с телефона, без компьютера).

Как это работает:
  1. Claude присылает архив обновления (zip) → Гала пересылает его боту.
  2. Бот проверяет архив на копии кода (файлы только из разрешённых папок, код компилируется и импортируется).
  3. По кнопке «Применить»: копирует файлы, сохраняет версию в git (и отправляет на GitHub, если в .env есть
     GITHUB_TOKEN), и перезапускается. systemd поднимает его снова через ~10 секунд.
  /откат — вернуть предыдущую версию, /обновить — забрать свежий код с GitHub, /версия — что сейчас стоит.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile

from . import config as C

ALLOWED_DIRS = ("bot/", "factory/", "jobs/", "assets/")
ALLOWED_FILES = ("requirements.txt", "requirements-bot.txt", "install.sh", "README.md")
SKIP_PARTS = ("__pycache__", ".git", ".venv", "data/", ".env", "google.json")
REPO = os.environ.get("GITHUB_REPO", "biggalymzhan-netizen/gylym-alemi-factory")
TOKEN = os.environ.get("GITHUB_TOKEN", "")


def _git(*args, check=True):
    r = subprocess.run(["git", "-c", "user.name=Gylym bot", "-c", "user.email=bot@gylym.local", *args],
                       cwd=C.ROOT, capture_output=True, text=True, timeout=120,
                       env=dict(os.environ, TZ=os.environ.get("TZ_LOCAL", "Asia/Almaty")))
    if check and r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[-400:])
    return r.stdout.strip()


def _push_url():
    return f"https://x-access-token:{TOKEN}@github.com/{REPO}.git"


def version():
    try:
        return _git("log", "-1", "--format=%h · %cd · %s", "--date=format-local:%d.%m %H:%M")
    except Exception as e:
        return f"неизвестно ({e})"


def _members(z):
    """Список (имя_в_архиве, путь_в_проекте). Папка-обёртка в архиве (например gylym-update/) снимается."""
    names = [n for n in z.namelist() if not n.endswith("/")]
    if not names:
        raise ValueError("Архив пустой.")
    tops = {n.split("/")[0] for n in names}
    prefix = ""
    if len(tops) == 1 and all("/" in n for n in names):
        top = tops.pop()
        if top + "/" not in ALLOWED_DIRS:          # архив упакован в общую папку — снимаем её
            prefix = top + "/"
    out, bad = [], []
    for n in names:
        rel = n[len(prefix):] if prefix and n.startswith(prefix) else n
        if any(p in rel for p in SKIP_PARTS):
            continue
        if rel.startswith("/") or ".." in rel.split("/"):
            bad.append(rel)
        elif rel.startswith(ALLOWED_DIRS) or rel in ALLOWED_FILES:
            out.append((n, rel))
        else:
            bad.append(rel)
    if bad:
        raise ValueError("В архиве есть файлы вне разрешённых папок: " + ", ".join(bad[:5]))
    if not out:
        raise ValueError("В архиве нет файлов бота или завода.")
    return out


def check(zip_path):
    """Проверить архив на копии проекта. Возвращает список файлов. Ошибка — исключение с понятным текстом."""
    with zipfile.ZipFile(zip_path) as z:
        files = _members(z)
        tmp = tempfile.mkdtemp(prefix="gylym-check-")
        try:
            for d in ("bot", "factory", "jobs", "assets"):
                if os.path.isdir(os.path.join(C.ROOT, d)):
                    shutil.copytree(os.path.join(C.ROOT, d), os.path.join(tmp, d),
                                    ignore=shutil.ignore_patterns("__pycache__"))
            for n, rel in files:
                dst = os.path.join(tmp, rel)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                with z.open(n) as src, open(dst, "wb") as f:
                    shutil.copyfileobj(src, f)
            env = dict(os.environ, DATA_DIR=os.path.join(tmp, "data"), PYTHONDONTWRITEBYTECODE="1")
            r = subprocess.run([sys.executable, "-c",
                                "import compileall,sys; ok=compileall.compile_dir('bot',quiet=1) and "
                                "compileall.compile_dir('factory',quiet=1); sys.exit(0 if ok else 1)"],
                               cwd=tmp, env=env, capture_output=True, text=True, timeout=120)
            if r.returncode != 0:
                raise ValueError("Код не компилируется:\n" + (r.stdout + r.stderr)[-500:])
            r = subprocess.run([sys.executable, "-c", "import factory.scenes, factory.render, bot.service, bot.main"],
                               cwd=tmp, env=env, capture_output=True, text=True, timeout=180)
            if r.returncode != 0:
                raise ValueError("Код не запускается:\n" + r.stderr[-500:])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    return [rel for _, rel in files]


def _sync_github():
    """Перед изменением — подтянуть свежий код с GitHub (если там что-то загружали вручную)."""
    try:
        _git("pull", "--ff-only", "-q")
    except Exception:
        pass


def _push():
    if not TOKEN:
        return "⚠️ GITHUB_TOKEN нет в .env — изменения сохранены только на сервере (на GitHub не отправлены)."
    try:
        subprocess.run(["git", "push", "-q", _push_url(), "HEAD:main"], cwd=C.ROOT, capture_output=True,
                       text=True, timeout=120, check=True)
        return "☁️ Отправлено на GitHub."
    except subprocess.CalledProcessError as e:
        err = (e.stderr or "").replace(TOKEN, "***")[-300:]
        return f"⚠️ На GitHub не отправилось: {err}"


def _pip_if_needed(changed):
    if any(f.startswith("requirements") for f in changed):
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-r",
                        os.path.join(C.ROOT, "requirements-bot.txt")], cwd=C.ROOT, timeout=900)


def apply(zip_path, note=""):
    files = check(zip_path)
    _sync_github()
    with zipfile.ZipFile(zip_path) as z:
        for n, rel in _members(z):
            dst = os.path.join(C.ROOT, rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            with z.open(n) as src, open(dst, "wb") as f:
                shutil.copyfileobj(src, f)
    _git("add", "--", *files)
    if subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=C.ROOT).returncode == 0:
        return files, "Изменений нет — эти файлы уже стоят.", False
    short = ", ".join(os.path.basename(f) for f in files[:6]) + ("…" if len(files) > 6 else "")
    _git("commit", "-q", "-m", f"Обновление из Telegram: {note or short}")
    _pip_if_needed(files)
    return files, _push(), True


def rollback():
    _sync_github()
    last = _git("log", "-1", "--format=%s")
    _git("revert", "--no-edit", "HEAD")
    changed = _git("diff", "--name-only", "HEAD~1", "HEAD").splitlines()
    _pip_if_needed(changed)
    return last, _push()


def pull():
    before = _git("rev-parse", "HEAD")
    _git("pull", "--ff-only", "-q")
    after = _git("rev-parse", "HEAD")
    if before == after:
        return None
    changed = _git("diff", "--name-only", before, after).splitlines()
    _pip_if_needed(changed)
    return changed


def restart_later(delay=2.0):
    """Выйти из процесса — systemd (Restart=always) запустит бота заново с новым кодом."""
    import threading
    threading.Timer(delay, lambda: os._exit(0)).start()
