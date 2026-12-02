"""Обновление бота прямо из Telegram (с телефона, без компьютера).

Как это работает:
  1. Claude присылает архив обновления (zip) → Гала пересылает его боту.
  2. Бот проверяет архив на копии кода: файлы только из разрешённых папок; если менялся список библиотек —
     ставит их и проверяет, что pip справился; код компилируется и импортируется; и ПРОБА ЗАПУСКА — новая версия
     на копии базы создаёт сервис и все обработчики и отвечает на безопасные команды и кнопки через поддельный
     Telegram (bot/guard.py, без ключей и сети); и АВТОТЕСТЫ (bot/tests, 2–3 минуты): сценарист на записанных
     ответах, правки, все команды и кнопки, мини-сборка со всеми шаблонами, медиатека, публикация, ключи.
     Не прошло — «не применено», бот работает как раньше.
  3. По кнопке «Применить»: проверка ещё раз, копирует файлы, сохраняет версию в git (и отправляет на GitHub,
     если в .env есть GITHUB_TOKEN; токен не попадает в командную строку) и перезапускается.
     Сторож (bot/guard.py) следит за запуском: 3 неудачных старта подряд → сам возвращает прежнюю версию.
  /откат — список прежних версий (кнопкой выбрать нужную), /обновить — забрать свежий код с GitHub,
  /версия — что сейчас стоит, /тест — автотесты текущей версии на копии.
"""
import hashlib
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import zipfile

from . import config as C, guard, logbuf

ALLOWED_DIRS = ("bot/", "factory/", "jobs/", "assets/")
ALLOWED_FILES = ("requirements.txt", "requirements-bot.txt", "install.sh", "README.md")
SKIP_PARTS = ("__pycache__", ".git", ".venv", "data/", ".env", "google.json")
SECRET_HINTS = ("TOKEN", "SECRET", "PASSWORD", "PASSWD", "API_KEY", "APIKEY", "ACCESS_KEY", "PRIVATE_KEY")
PROBE_TOKEN = "123456789:PROBE-not-a-real-token-000000000000"
PROBE_CHAT = "777000"
last_probe = ""          # итог последней пробы — для сообщения «✅ Проверка пройдена»
last_tests = ""          # итог последних автотестов — туда же
TESTS_TIMEOUT = 540      # автотесты с мини-сборкой: обычно 2–3 минуты
_tested = set()          # (архив, версия), уже прошедшие автотесты: «Применить» их не повторяет


def _git(*args, check=True):
    return guard.git(*args, cwd=C.ROOT, check=check)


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


def _probe_env(tmp):
    """Окружение для проверки: без настоящих ключей (проба не может ни потратить деньги, ни написать в чат)."""
    env = {k: v for k, v in os.environ.items() if not any(h in k.upper() for h in SECRET_HINTS)}
    env.pop("GYLYM_GUARDED", None)
    env.update(DATA_DIR=os.path.join(tmp, "data"), PYTHONDONTWRITEBYTECODE="1",
               TELEGRAM_BOT_TOKEN=PROBE_TOKEN, TELEGRAM_CHAT_ID=PROBE_CHAT, ANTHROPIC_API_KEY="",
               GEMINI_API_KEY="", YOUTUBE_API_KEY="", GITHUB_TOKEN="",
               GOOGLE_CREDENTIALS=os.path.join(tmp, "no-google.json"),
               LOOK_FILE=os.path.join(tmp, "data", "look.json"),
               GIT_CEILING_DIRECTORIES=os.path.dirname(tmp))
    return env


def _copy_data(dst):
    """Копия базы (через sqlite backup — целая, даже если бот сейчас в неё пишет) и настроек вида."""
    os.makedirs(dst, exist_ok=True)
    if os.path.exists(C.DB_PATH):
        src, out = sqlite3.connect(C.DB_PATH, timeout=30), sqlite3.connect(os.path.join(dst, "bot.db"))
        try:
            src.backup(out)
        finally:
            out.close()
            src.close()
    look = os.environ.get("LOOK_FILE") or os.path.join(C.DATA, "look.json")
    if os.path.exists(look):
        shutil.copy(look, os.path.join(dst, "look.json"))


def _step(args, tmp, env, timeout, fail, report=False):
    """report=True — у шага свой отчёт в stdout (проба): показываем его, а не журнал."""
    try:
        r = subprocess.run([sys.executable, *args], cwd=tmp, env=env, capture_output=True, text=True,
                           timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ValueError(f"{fail}: не уложилось в {max(1, timeout // 60)} мин.") from None
    if r.returncode != 0:
        out = (r.stdout or "").strip() if report and (r.stdout or "").strip() else \
            ((r.stdout or "") + "\n" + (r.stderr or "")).strip()
        raise ValueError(f"{fail}:\n" + logbuf.mask(out)[-900:])
    return r.stdout or ""


def _same(a, b):
    try:
        return open(a, "rb").read() == open(b, "rb").read()
    except OSError:
        return False


COMPILE = ("import compileall,sys; ok=compileall.compile_dir('bot',quiet=1) and "
           "compileall.compile_dir('factory',quiet=1); sys.exit(0 if ok else 1)")


def _key(zip_path):
    try:
        with open(zip_path, "rb") as f:
            digest = hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return None
    return digest, guard.head()[0]


def _run_tests(cwd, env):
    """python -m bot.tests → (прошли ли, полный отчёт). Отчёт сохраняется для /лог тест."""
    t0 = time.time()
    try:
        r = subprocess.run([sys.executable, "-m", "bot.tests"], cwd=cwd, env=env, capture_output=True, text=True,
                           timeout=TESTS_TIMEOUT)
        out, ok = (r.stdout or "") + ("\n--- stderr ---\n" + r.stderr[-20000:] if (r.stderr or "").strip() else ""), \
            r.returncode == 0
    except subprocess.TimeoutExpired as e:
        dec = (e.stdout.decode("utf-8", "replace") if isinstance(e.stdout, bytes) else e.stdout) or ""
        out, ok = dec + f"\nАвтотесты не уложились в {TESTS_TIMEOUT // 60} мин ({time.time() - t0:.0f} с).", False
    logbuf.save_tests(out)
    return ok, out


def tests_summary(out):
    """Короткий итог для чата: строка «Автотесты: …» и непрошедшие тесты (без подробностей)."""
    head = out.split("--- подробности ---")[0].split("--- stderr ---")[0]
    lines = [x for x in head.strip().splitlines() if x.strip()]
    top = next((x for x in lines if x.startswith("Автотесты:")), "")
    bad = [x[:400] for x in lines if x.startswith("❌")]
    if not top:                                     # отчёта нет совсем — что-то упало раньше
        return logbuf.mask("Автотесты не дали отчёта: " + " | ".join(lines[-3:]))[:900]
    return logbuf.mask("\n".join([top] + bad[:6]))


def _tests(tmp, env):
    """Автотесты (bot/tests) на той же копии. Возвращает строку итога; не прошли — ValueError с причинами."""
    if not os.path.exists(os.path.join(tmp, "bot", "tests", "__main__.py")):
        return ""
    ok, out = _run_tests(tmp, dict(env, GYLYM_TEST_SANDBOX="1", GYLYM_CHECKED="1"))
    if not ok:
        raise ValueError(tests_summary(out) + "\nПодробно: /лог тест")
    return tests_summary(out)


def run_tests():
    """/тест: автотесты текущей версии на копии кода и базы (бот работает дальше). → (прошли ли, итог)."""
    ok, out = _run_tests(C.ROOT, dict(os.environ))
    head = out.split("--- подробности ---")[0].split("--- stderr ---")[0].strip()
    return ok, logbuf.mask(head[-3000:] if head else tests_summary(out))


def check(zip_path, tests=True):
    """Проверить архив на копии проекта. Возвращает список файлов. Ошибка — исключение с понятным текстом.
    tests=False — без автотестов (их уже прошёл этот же архив на этой же версии)."""
    global last_probe, last_tests
    key = _key(zip_path)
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
            env = _probe_env(tmp)
            req = os.path.join(tmp, "requirements-bot.txt")
            if os.path.exists(req) and not _same(req, os.path.join(C.ROOT, "requirements-bot.txt")):
                ok, tail = guard.pip_install(req)        # новые библиотеки нужны уже для пробы
                if not ok:
                    raise ValueError("Библиотеки не установились (pip):\n" + tail)
            _step(["-c", COMPILE], tmp, env, 120, "Код не компилируется")
            _step(["-c", "import factory.scenes, factory.render, bot.service, bot.main"], tmp, env, 180,
                  "Код не запускается")
            _copy_data(os.path.join(tmp, "data"))
            out = _step(["-m", "bot.guard", "probe"], tmp, env, 300,
                        "Проба запуска не прошла (новая версия на копии базы)", report=True)
            last_probe = next((x for x in out.splitlines() if x.startswith("Проба:")), "")
            last_tests = ""
            if tests:
                last_tests = _tests(tmp, env)
                if key:
                    _tested.add(key)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    return [rel for _, rel in files]


def _sync_github():
    """Перед изменением — подтянуть свежий код с GitHub (если там что-то загружали вручную)."""
    try:
        _git("pull", "--ff-only", "-q")
    except Exception:
        pass


def tested(zip_path):
    """Этот архив на этой версии уже прошёл автотесты (при получении) — повторять при «Применить» не нужно."""
    return _key(zip_path) in _tested


def apply(zip_path, note=""):
    files = check(zip_path, tests=not tested(zip_path))
    _sync_github()
    guard.remember_good()                 # текущая версия работает (она принимает обновление) — для автоотката
    with zipfile.ZipFile(zip_path) as z:
        for n, rel in _members(z):
            dst = os.path.join(C.ROOT, rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            with z.open(n) as src, open(dst, "wb") as f:
                shutil.copyfileobj(src, f)
    lock = os.path.join(C.DATA, "requirements-lock.txt")     # точные версии библиотек сервера (шаг 7) — на GitHub
    if os.path.exists(lock):
        shutil.copy(lock, os.path.join(C.ROOT, "bot", "requirements-lock.txt"))
        files = list(files) + (["bot/requirements-lock.txt"] if "bot/requirements-lock.txt" not in files else [])
    _git("add", "--", *files)
    if subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=C.ROOT).returncode == 0:
        return files, "Изменений нет — эти файлы уже стоят.", False
    short = ", ".join(os.path.basename(f) for f in files[:6]) + ("…" if len(files) > 6 else "")
    _git("commit", "-q", "-m", f"Обновление из Telegram: {note or short}")
    return files, guard.push(), True


def versions(n=8):
    return guard.versions(n)


def rollback(target=None):
    """Вернуть прежнюю версию (target — начало номера коммита из /откат; None — предыдущую).
    Возвращает (версия, текст про GitHub, изменилось ли что-то)."""
    _sync_github()
    cands = guard.versions(8)
    if target:
        v = next((x for x in cands if x["sha"].startswith(target)), None) or guard.describe(target)
    else:
        v = cands[0] if cands else None
    if not v:
        raise RuntimeError("прежней версии нет.")
    before = guard.head()[0]
    new = guard.restore(v["sha"], f"↩️ Откат: вернула версию «{v['name']}» ({v['date']})")
    if not new:
        return v, "", False
    note = ""
    if guard.requirements_changed(before, new):
        ok, tail = guard.pip_install()
        note = "" if ok else f"\n⚠️ Библиотеки не поставились: {tail}"
    return v, guard.push() + note, True


def pull():
    """Забрать код с GitHub. Возвращает (список изменённых файлов или None, предупреждение)."""
    before = _git("rev-parse", "HEAD")
    guard.remember_good()
    _git("pull", "--ff-only", "-q")
    after = _git("rev-parse", "HEAD")
    if before == after:
        return None, ""
    changed = _git("diff", "--name-only", before, after).splitlines()
    note = ""
    if any(f.startswith("requirements") for f in changed):
        ok, tail = guard.pip_install()
        note = "" if ok else f"⚠️ Библиотеки не поставились: {tail}"
    return changed, note


def restart_later(delay=2.0):
    """Выйти из процесса — systemd (Restart=always) запустит бота заново с новым кодом."""
    import threading
    threading.Timer(delay, lambda: os._exit(0)).start()
