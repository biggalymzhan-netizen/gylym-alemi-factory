"""Сторож обновлений: неудачное обновление не должно «убить» бота.

1. Проба (python -m bot.guard probe) — её запускает selfupdate.check в КОПИИ проекта перед «Применить»:
   новая версия на копии базы создаёт Service (без потоков), регистрирует все обработчики и отвечает на
   безопасные команды и кнопки через поддельный Telegram. Ключей и сети в пробе нет.
2. Запуск через сторожа (служба: python -m bot.guard). Сторож считает запуски каждой версии. Новая версия
   3 раза подряд упала, не дойдя до работы → сам возвращает последнюю рабочую (новым коммитом, он уходит
   и на GitHub) и пишет об этом в Telegram. Пока служба ещё запускает bot.main напрямую, то же делает сам
   bot.main первой строкой.
3. Список прежних версий для /откат и возврат версии: откат — новый коммит со старыми файлами, поэтому
   второй /откат ведёт ещё на шаг назад, а не возвращает сломанную версию.
Только стандартная библиотека: сторож должен работать, даже если остальной код сломан.
"""
import base64
import json
import os
import re
import subprocess
import sys
import threading
import time
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAX_FAILS = 3            # столько неудачных запусков подряд — и новая версия откатывается
OK_AFTER = 60            # проработал столько секунд — версия рабочая (если bot.main не сказал раньше)
MARK = "rollback-to:"    # в описании коммита-отката: к какой версии вернулись
KEEP = ("bot/guard.py", "bot/logbuf.py")   # при откате на версию без сторожа — сторож остаётся
REPO = os.environ.get("GITHUB_REPO", "biggalymzhan-netizen/gylym-alemi-factory")

_lock = threading.RLock()
_booted = False
_started = False


def _data():
    return os.environ.get("DATA_DIR") or os.path.join(ROOT, "data")


def _state_path():
    return os.path.join(_data(), "guard.json")


def _env_file():
    """Ключи из .env (сторож не зависит от python-dotenv). Уже заданные переменные не трогаем."""
    try:
        with open(os.path.join(ROOT, ".env"), encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                if k.startswith("export "):
                    k = k[7:].strip()
                v = v.strip().strip('"').strip("'")
                if k and k not in os.environ:
                    os.environ[k] = v
    except OSError:
        pass


def _mask(text):
    try:
        from . import logbuf
        return logbuf.mask(text)
    except Exception:
        s = str(text or "")
        for k in ("TELEGRAM_BOT_TOKEN", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "YOUTUBE_API_KEY", "GITHUB_TOKEN"):
            v = os.environ.get(k)
            if v and len(v) >= 6:
                s = s.replace(v, "***")
        return s


def _log_error(level, src, msg, exc_info=None):
    try:
        from . import logbuf
        logbuf.add_error(level, src, msg, exc_info)
    except Exception:
        pass


def _say(text):
    print("guard: " + _mask(text), file=sys.stderr, flush=True)


# ---------------- git ----------------
def git(*args, cwd=None, check=True, timeout=120, env=None):
    e = dict(os.environ, TZ=os.environ.get("TZ_LOCAL", "Asia/Almaty"), **(env or {}))
    r = subprocess.run(["git", "-c", "user.name=Gylym bot", "-c", "user.email=bot@gylym.local", *args],
                       cwd=cwd or ROOT, capture_output=True, text=True, timeout=timeout, env=e)
    if check and r.returncode != 0:
        raise RuntimeError(_mask((r.stderr or r.stdout).strip()[-400:]) or f"git {args[0]}: ошибка")
    return r.stdout.strip()


def head():
    """(коммит, дерево файлов) текущей версии; (None, None), если git недоступен."""
    try:
        sha, tree = git("rev-parse", "HEAD", "HEAD^{tree}").split()
        return sha, tree
    except Exception:
        return None, None


def _name(subject):
    for p in ("Обновление из Telegram: ", "Обновление с GitHub: "):
        if subject.startswith(p):
            return subject[len(p):]
    return subject


def log_entries(n=80, rev="HEAD"):
    """Версии по порядку (новые первыми): sha, tree, date, name, to (для отката — к какой версии)."""
    out = git("log", "--first-parent", f"-n{n}", "--format=%H%x1f%T%x1f%cd%x1f%s%x1f%b%x1e",
              "--date=format-local:%d.%m %H:%M", rev)
    items = []
    for rec in out.split("\x1e"):
        rec = rec.strip("\n")
        if not rec.strip():
            continue
        sha, tree, date, subj, body = (rec.split("\x1f") + [""] * 5)[:5]
        m = re.search(MARK + r"\s*([0-9a-f]{7,40})", body)
        items.append({"sha": sha.strip(), "tree": tree.strip(), "date": date, "name": _name(subj.strip()),
                      "to": m.group(1) if m else None})
    return items


def versions(n=8):
    """Прежние версии для /откат, новые первыми, без текущей. Версии, отменённые откатом, пропускаются."""
    try:
        items = log_entries(80)
    except Exception:
        return []
    if not items:
        return []
    seen, skip, out = {items[0]["tree"]}, None, []
    for it in items:
        if skip:
            if it["sha"] != skip:
                continue                     # эту версию отменил откат
            skip = None
        if it["to"]:                         # откат: состояние = версия-цель, всё между ними — отменено
            tgt = next((x for x in items if x["sha"].startswith(it["to"])), None)
            skip = tgt["sha"] if tgt else None
            continue
        if it["tree"] in seen:
            continue
        seen.add(it["tree"])
        out.append(it)
        if len(out) >= n:
            break
    return out


def describe(rev):
    """Одна версия по коммиту (для /откат по номеру, которого нет в коротком списке)."""
    items = log_entries(1, rev)
    return items[0] if items else None


def restore(target, subject):
    """Вернуть файлы версии target НОВЫМ коммитом (история не переписывается, GitHub получает тот же коммит).
    Файлы сторожа остаются, если в той версии их ещё не было. Возвращает sha нового коммита или None."""
    full = git("rev-parse", "--verify", target + "^{commit}")
    prev = git("rev-parse", "HEAD")
    git("read-tree", "-u", "--reset", full)            # индекс и файлы = как в той версии (data/, .env не трогает)
    for path in KEEP:
        in_target = subprocess.run(["git", "cat-file", "-e", f"{full}:{path}"], cwd=ROOT,
                                   capture_output=True).returncode == 0
        in_prev = subprocess.run(["git", "cat-file", "-e", f"{prev}:{path}"], cwd=ROOT,
                                 capture_output=True).returncode == 0
        if not in_target and in_prev:
            git("checkout", prev, "--", path)
    if subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=ROOT).returncode == 0:
        return None                                    # эта версия уже стоит
    git("commit", "-q", "-m", subject, "-m", f"{MARK} {full}")
    return git("rev-parse", "HEAD")


def requirements_changed(a, b):
    try:
        return bool(git("diff", "--name-only", a, b, "--", "requirements-bot.txt"))
    except Exception:
        return False


def pip_install(req=None, timeout=900):
    """(ок, хвост вывода). Сбой pip больше не пропускается молча."""
    req = req or os.path.join(ROOT, "requirements-bot.txt")
    try:
        r = subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--disable-pip-version-check", "-r", req],
                           cwd=ROOT, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, f"pip не уложился в {timeout // 60} мин"
    return r.returncode == 0, _mask((r.stderr or r.stdout or "").strip()[-600:])


def push():
    """HEAD → GitHub. Токен не в командной строке (её видно в списке процессов), а в переменных окружения git."""
    token = os.environ.get("GITHUB_TOKEN", "")
    if not token:
        return "⚠️ GITHUB_TOKEN нет в .env — изменения сохранены только на сервере (на GitHub не отправлены)."
    url = os.environ.get("GITHUB_PUSH_URL") or f"https://github.com/{REPO}.git"
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_CONFIG_COUNT="1",
               GIT_CONFIG_KEY_0="http.https://github.com/.extraheader",
               GIT_CONFIG_VALUE_0=f"AUTHORIZATION: basic {basic}")
    try:
        r = subprocess.run(["git", "push", "-q", url, "HEAD:main"], cwd=ROOT, capture_output=True, text=True,
                           timeout=120, env=env)
    except subprocess.TimeoutExpired:
        return "⚠️ На GitHub не отправилось: нет ответа 2 минуты."
    if r.returncode == 0:
        return "☁️ Отправлено на GitHub."
    return "⚠️ На GitHub не отправилось: " + _mask((r.stderr or r.stdout).strip()[-300:])


def notify(text):
    """Сообщение в Telegram без python-telegram-bot и requests (сторож работает и при сломанном коде)."""
    import urllib.parse
    import urllib.request
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN", ""), os.environ.get("TELEGRAM_CHAT_ID", "")
    if not token or not chat:
        return False
    data = urllib.parse.urlencode({"chat_id": chat, "text": _mask(text)[:4000]}).encode()
    try:
        with urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage", data=data, timeout=20) as r:
            return bool(json.loads(r.read().decode()).get("ok"))
    except Exception as e:
        _say(f"сообщение не ушло: {e}")
        return False


# ---------------- состояние сторожа (data/guard.json) ----------------
def _load():
    try:
        with open(_state_path(), encoding="utf-8") as f:
            s = json.load(f)
    except (OSError, ValueError):
        s = {}
    s.setdefault("good", [])
    s.setdefault("tries", {"tree": "", "n": 0})
    return s


def _save(s):
    os.makedirs(_data(), exist_ok=True)
    tmp = _state_path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(s, f, ensure_ascii=False, indent=1)
    os.replace(tmp, _state_path())


def _add_good(s, sha, tree, name):
    """Запомнить рабочую версию (последние 20). Уже известная — оставляет прежнее имя (после отката — имя версии)."""
    old = next((g for g in s["good"] if g.get("tree") == tree), None)
    entry = dict(old or {"tree": tree, "sha": sha, "name": name}, t=round(time.time()))
    s["good"] = [g for g in s["good"] if g.get("tree") != tree][-19:] + [entry]


def _subject(rev="HEAD", raw=False):
    try:
        s = git("log", "-1", "--format=%s", rev)
        return s if raw else _name(s)
    except Exception:
        return rev[:7]


def remember_good():
    """Текущая версия работает (например, она сейчас принимает обновление) — запомнить как рабочую."""
    sha, tree = head()
    if tree:
        with _lock:
            s = _load()
            _add_good(s, sha, tree, _subject())
            _save(s)


def record_crash(tp, val, tb):
    """Бот упал: причину — для /лог, для сообщения после перезапуска и для автооткатa."""
    exc = "".join(traceback.format_exception_only(tp, val)).strip().splitlines()[-1]
    where = ""
    for fr in traceback.extract_tb(tb):
        f = fr.filename.replace("\\", "/")
        if "/bot/" in f or "/factory/" in f:
            where = f"{os.path.basename(f)}:{fr.lineno} {fr.name}"
    msg = _mask(exc + (f" [{where}]" if where else ""))[:400]
    with _lock:
        s = _load()
        s["crash"] = {"t": round(time.time()), "msg": msg}
        _save(s)
    _log_error("CRITICAL", "бот", "Бот упал", (tp, val, tb))
    try:
        os.makedirs(os.path.join(_data(), "logs"), exist_ok=True)
        with open(os.path.join(_data(), "logs", "crash.txt"), "w", encoding="utf-8") as f:
            f.write(_mask("".join(traceback.format_exception(tp, val, tb)))[-20000:])
    except OSError:
        pass


def _crash_hook():
    prev = sys.excepthook

    def hook(tp, val, tb):
        if not issubclass(tp, KeyboardInterrupt):
            try:
                record_crash(tp, val, tb)
            except Exception:
                pass
        prev(tp, val, tb)
    sys.excepthook = hook


def _reexec():
    """Запустить процесс заново (с тем же способом запуска) — уже с возвращёнными файлами."""
    argv = list(getattr(sys, "orig_argv", None) or [sys.executable, "-m", "bot.guard"])
    sys.stdout.flush()
    sys.stderr.flush()
    os.execv(sys.executable, [sys.executable] + argv[1:])


def _auto_rollback(target, bad_sha, fails, reason):
    bad = _subject(bad_sha)
    try:
        new = restore(target["sha"], f"↩️ Автооткат: «{bad}» не запускалась — вернула «{target.get('name', '')}»")
    except Exception as e:
        notify(f"⚠️ Новая версия «{bad}» {fails} раза подряд падает при запуске, а автооткат не получился: {e}\n"
               "Нужен вход на сервер: journalctl -u gylym-bot -n 30 --no-pager")
        return False
    if not new:
        notify(f"⚠️ Новая версия «{bad}» {fails} раза подряд падает при запуске, а прежние файлы уже стоят — "
               f"откатывать нечего.\nПричина: {reason or '—'}\nНужен вход на сервер: "
               "journalctl -u gylym-bot -n 30 --no-pager")
        return False
    sha, tree = head()
    with _lock:
        s = _load()
        _add_good(s, sha, tree, target.get("name", ""))      # прежняя версия работала — снова её не откатывать
        s["tries"] = {"tree": tree, "n": 0}
        _save(s)
    note = ""
    if requirements_changed(bad_sha, sha):
        ok, tail = pip_install()
        note = "" if ok else f"\n⚠️ Библиотеки не поставились: {tail}"
    _log_error("CRITICAL", "сторож", f"автооткат: «{bad}» не запускалась {fails} раза — вернула «{target.get('name')}»")
    notify(f"↩️ Автооткат: новая версия «{bad}» {fails} раза подряд падала при запуске — вернула прежнюю "
           f"«{target.get('name', '')}».\nПричина: {reason or 'см. /лог'}\n{push()}{note}\n"
           "Подробно: /лог. Исправленную версию можно прислать архивом, как обычно.")
    return True


def boot():
    """Учёт запуска — ДО загрузки остального кода бота. Если новая версия уже 3 раза подряд упала при запуске,
    возвращает последнюю рабочую и перезапускает процесс. Ошибки сторожа запуск не блокируют."""
    global _booted
    if _booted:
        return
    _booted = True
    try:
        _env_file()
        _crash_hook()
        sha, tree = head()
        if not tree:
            return
        with _lock:
            first = not os.path.exists(_state_path())
            s = _load()
            if first and _subject(raw=True).startswith(("Обновление из Telegram", "Обновление с GitHub")):
                try:                                     # первый запуск со сторожем: прежняя версия работала —
                    psha, ptree = git("rev-parse", "HEAD~1", "HEAD~1^{tree}").split()   # она и приняла обновление
                    _add_good(s, psha, ptree, _subject("HEAD~1"))
                except Exception:
                    pass
            tries = s["tries"] if s["tries"].get("tree") == tree else {"tree": tree, "n": 0}
            tries["n"] = int(tries.get("n", 0)) + 1
            s["tries"] = tries
            _save(s)
        fails = tries["n"] - 1                   # столько запусков этой версии подряд не дошли до работы
        reason = (s.get("crash") or {}).get("msg", "")
        proven = any(g.get("tree") == tree for g in s["good"])
        if fails >= MAX_FAILS and not proven:
            if s.get("no_rollback") != tree:
                target = next((g for g in reversed(s["good"]) if g.get("tree") != tree), None)
                if target and _auto_rollback(target, sha, fails, reason):
                    _say("автооткат выполнен, перезапуск")
                    _reexec()
                with _lock:                               # не вышло — больше не пытаться для этой версии
                    s2 = _load()
                    s2["no_rollback"] = tree
                    _save(s2)
                if not target:
                    notify(f"⚠️ Новая версия не запускается ({fails} раза подряд), а прежней рабочей сторож не знает."
                           f"\nПричина: {reason or '—'}\nНужен вход на сервер: journalctl -u gylym-bot -n 30 --no-pager")
            elif fails in (30, 300):
                notify(f"⚠️ Новая версия всё ещё не запускается ({fails} раз подряд), автооткат не получился.\n"
                       f"Причина: {reason or '—'}\nНужен вход на сервер: journalctl -u gylym-bot -n 30 --no-pager")
        elif fails in (MAX_FAILS, 30, 300):
            notify(f"⚠️ Бот не запускается: {fails} попытки подряд упали.\nПричина: {reason or '—'}\n"
                   "Версия проверенная, сам откатывать не стал. Нужен вход на сервер: "
                   "journalctl -u gylym-bot -n 30 --no-pager")
        t = threading.Timer(OK_AFTER, started)
        t.daemon = True
        t.start()
    except Exception as e:
        _say(f"сбой сторожа (бот запускается как обычно): {e}")


def started():
    """Бот дошёл до работы: версия рабочая. Возвращает прошлое падение ({'msg': …}) или None —
    чтобы «🟢 Бот запущен» сказал, что перед этим бот упал."""
    global _started
    with _lock:
        if _started:
            return None
        _started = True
        sha, tree = head()
        if not tree:
            return None
        s = _load()
        s["tries"] = {"tree": tree, "n": 0}
        _add_good(s, sha, tree, _subject())
        crash = s.pop("crash", None)
        _save(s)
        return crash


def run():
    """Точка запуска службы: сторож, потом бот в этом же процессе."""
    boot()
    os.environ["GYLYM_GUARDED"] = "1"
    import runpy
    runpy.run_module("bot.main", run_name="__main__", alter_sys=True)


# ---------------- проба новой версии ----------------
def _exc_line():
    """Текущая ошибка одной строкой: «RuntimeError: … [service.py:44 __init__]» (место — в нашем коде)."""
    tp, val, tb = sys.exc_info()
    if tp is None:
        return ""
    line = "".join(traceback.format_exception_only(tp, val)).strip().splitlines()[-1]
    where = ""
    for fr in traceback.extract_tb(tb):
        f = fr.filename.replace("\\", "/")
        if "/bot/" in f or "/factory/" in f:
            where = f"{os.path.basename(f)}:{fr.lineno} {fr.name}"
    return line + (f" [{where}]" if where else "")


PROBE_COMMANDS = ("/help", "/версия", "/очередь", "/правила", "/вид", "/дорисовать", "/модель", "/автопилот 2",
                  "/кадры", "/музыка", "/расписание", "/ютуб", "/памятка", "/стоп", "/откат", "/лог", "/расходы",
                  "/лог сборка", "/лог тест", "/бағдарлама", "/ключ", "/сборник")
PROBE_BUTTONS = ("a|noapply|0", "a|later|0", "a|cur|", "a|cursec|4-zharatylystanu|5", "a|owntopic|0")


def probe():
    """Запускается в КОПИИ проекта с копией базы, без ключей. Код 0 — новая версия запускается и отвечает."""
    import asyncio
    import itertools
    import logging
    import socket

    t0 = time.time()
    problems, sent = [], []

    def no_net(*a, **k):
        raise OSError("проба: сеть выключена")
    socket.create_connection = no_net
    socket.getaddrinfo = no_net
    socket.socket.connect = no_net

    def finish(n_calls=0):
        print(f"Проба: {n_calls} команд и кнопок, ответов {len(sent)}, {time.time() - t0:.0f} с")
        for p in problems[:12]:
            print("✗ " + _mask(p)[:400])
        print("ПРОБА НЕ ПРОЙДЕНА" if problems or not n_calls else "ПРОБА ПРОЙДЕНА")
        sys.stdout.flush()
        os._exit(1 if problems or not n_calls else 0)

    try:
        import requests
        ids = itertools.count(5000)

        def fake_request(self, method, url, params=None, data=None, json=None, files=None, **kw):
            u = str(url)
            if "api.telegram.org" not in u:
                raise requests.ConnectionError("проба: сеть выключена")
            api = u.split("?")[0].rstrip("/").rsplit("/", 1)[-1]
            body = json if isinstance(json, dict) else data if isinstance(data, dict) else {}
            sent.append((api, str(body.get("text") or body.get("caption") or "")))
            if api == "getFile":
                res = {"ok": False, "description": "проба: файлов нет"}
            elif api.startswith(("send", "copy")):
                res = {"ok": True, "result": {"message_id": next(ids)}}
            else:
                res = {"ok": True, "result": True}
            r = requests.Response()
            r.status_code, r.url, r.encoding = 200, u, "utf-8"
            r._content = _json_dumps(res)
            r.headers["Content-Type"] = "application/json"
            return r
        requests.Session.request = fake_request

        from telegram.request import HTTPXRequest

        async def fake_do_request(self, url, method, request_data=None, *a, **k):
            return 200, b'{"ok": true, "result": true}'
        HTTPXRequest.do_request = fake_do_request
        from bot import main as M
    except Exception:
        problems.append("импорт: " + _exc_line())
        finish()

    class Catch(logging.Handler):
        def emit(self, rec):
            if rec.levelno >= logging.ERROR:
                extra = ""
                if rec.exc_info and rec.exc_info[0]:
                    extra = " — " + "".join(traceback.format_exception_only(*rec.exc_info[:2])).strip()[-200:]
                problems.append(f"в журнале ошибка ({rec.name}): {rec.getMessage()[:300]}{extra}")
    logging.getLogger().addHandler(Catch())

    real_start = threading.Thread.start
    threading.Thread.start = lambda self: None          # Service без своих потоков (сборка, медиатека)
    app = None
    try:
        app = M.build_app()
    except Exception:
        problems.append("запуск (Service и обработчики): " + _exc_line())
    finally:
        threading.Thread.start = real_start
    if app is None:
        finish()
    try:
        M.setup_menu()
    except Exception:
        problems.append("меню команд: " + _exc_line())
    n = 0
    try:
        n = asyncio.run(_probe_calls(M, app, problems, sent))
    except Exception:
        problems.append("обработчики: " + _exc_line())
    for _, text in sent:
        if text.startswith("⚠️ Ошибка"):
            problems.append("бот сообщил об ошибке: " + text[:300])
    finish(n)


def _json_dumps(obj):
    return json.dumps(obj, ensure_ascii=False).encode()


async def _probe_calls(M, app, problems, sent):
    import asyncio
    import types
    from telegram import Update

    chat = int(os.environ.get("TELEGRAM_CHAT_ID") or "777000")
    user = {"id": chat, "is_bot": False, "first_name": "Проба"}
    seq = iter(range(1, 100_000))

    def msg(**extra):
        return dict({"message_id": next(seq), "date": int(time.time()), "chat": {"id": chat, "type": "private"},
                     "from": user}, **extra)

    def upd(kind, payload):
        return Update.de_json({"update_id": next(seq), kind: payload}, app.bot)

    ctx = types.SimpleNamespace(bot=app.bot, application=app, bot_data={}, chat_data={}, user_data={})
    calls = [(c, M.on_text, upd("message", msg(text=c))) for c in PROBE_COMMANDS]
    calls.append(("голосовое вне записи", M.on_voice,
                  upd("message", msg(voice={"file_id": "probe", "file_unique_id": "probe", "duration": 3}))))
    calls += [(f"кнопка {d}", M.on_button,
               upd("callback_query", {"id": str(next(seq)), "from": user, "chat_instance": "probe", "data": d,
                                      "message": msg(text="…")})) for d in PROBE_BUTTONS]
    for name, fn, u in calls:
        before = len(sent)
        try:
            await asyncio.wait_for(fn(u, ctx), 30)
            end = time.time() + 60
            while getattr(M, "JOBS", None) and time.time() < end:       # дождаться фоновой части команды
                await asyncio.sleep(0.05)
            if getattr(M, "JOBS", None):
                problems.append(f"{name}: не закончилась за минуту")
            elif len(sent) == before:
                problems.append(f"{name}: бот ничего не ответил")
        except Exception:
            problems.append(f"{name}: {_exc_line()}")
    return len(calls)


def cli(args):
    if args[:1] == ["probe"]:
        probe()
        return 0
    run()
    return 0


if __name__ == "__main__":
    import bot.guard as _guard          # один и тот же модуль и для сторожа, и для bot.main
    sys.exit(_guard.cli(sys.argv[1:]))
