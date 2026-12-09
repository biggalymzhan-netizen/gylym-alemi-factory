"""Автотесты бота и завода: python -m bot.tests  (в боте — /тест; перед каждым «Применить» — сами).

Всё на КОПИИ кода и базы во временной папке, без ключей и без сети: Claude, Telegram, Google-таблица,
Gemini и YouTube — заглушки (bot/tests/fake.py), деньги не тратятся, в чат ничего не уходит.
Запущенный не в копии (с сервера, из /тест) — сам делает копию кода и базы и запускается в ней.

 1 компиляция и импорт            6 мини-сборка 270×480 (jobs/test_all.json)
 2 запуск и миграции на копии базы 7 контролёр на этом ролике
 3 все команды и кнопки «a|…»       8 медиатека: JPEG, HEIC, видео
 4 сценарист на записанных ответах  9 пакет публикации: HTML, дата впереди
 5 правки: текст фраз и голос        10 ключи не уходят в чат и журнал
                                    11 запись по одному ролику: фразы → видео → правки → следующий
                                    12 📚 Бағдарлама: урок → 3 вопроса → сценарий, счётчик урока
                                    13 автокадры: заказ сценариста → Pixabay/Wikimedia → кадр, лицензии, подписи
                                    14 сбои: превью впереди, предел сборки, отправка финала, перезапуск
                                    15 поиск роликов  16 экономия API  17 копии и порядок  18 сборник по уроку 16:9

Три группы идут параллельно (на 2 ядрах ≈ 2–3 минуты): render (6–7), main (3–5, 8–11, своя чистая база
с готовыми роликами), real (2, копия настоящей базы). Код выхода 0 — всё прошло.
Только стандартная библиотека: отчёт получится, даже если код бота сломан.
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TESTS = {1: "компиляция и импорт", 2: "запуск на копии базы", 3: "команды и кнопки", 4: "сценарист",
         5: "правки", 6: "мини-сборка 270×480", 7: "контролёр", 8: "медиатека", 9: "пакет публикации",
         10: "ключи скрыты", 11: "запись по одному ролику", 12: "📚 Бағдарлама",
         13: "автокадры из фотобанков", 14: "сбои сборки и перезапуск",
         15: "поиск роликов", 16: "экономия API", 17: "копии и порядок", 18: "сборник по уроку",
         19: "правки без потерь (аудит 08)", 20: "автопилот и контролёр (аудит 08)",
         21: "кэш сцен", 22: "постоянная концовка"}
GROUPS = (("render", (6, 7, 21), 600), ("main", (3, 4, 5, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 22), 480), ("real", (2,), 300))
SECRET_HINTS = ("TOKEN", "SECRET", "PASSWORD", "PASSWD", "API_KEY", "APIKEY", "ACCESS_KEY", "PRIVATE_KEY")
PROBE_TOKEN = "123456789:PROBE-not-a-real-token-000000000000"
COMPILE = ("import compileall,sys; ok=compileall.compile_dir('bot',quiet=1) and "
           "compileall.compile_dir('factory',quiet=1); sys.exit(0 if ok else 1)")
IMPORT = "import factory.scenes, factory.render, bot.service, bot.main"
HEAD = "Автотесты:"
DETAILS = "--- подробности ---"


def minutes(sec):
    sec = int(round(sec))
    return f"{sec // 60} мин {sec % 60} с" if sec >= 60 else f"{sec} с"


# ---------------- копия кода и базы ----------------
def sandbox_env(tmp, data):
    """Окружение без настоящих ключей (как у пробы обновления)."""
    env = {k: v for k, v in os.environ.items() if not any(h in k.upper() for h in SECRET_HINTS)}
    env.pop("GYLYM_GUARDED", None)
    env.update(DATA_DIR=data, LOOK_FILE=os.path.join(data, "look.json"), PYTHONDONTWRITEBYTECODE="1",
               TELEGRAM_BOT_TOKEN=PROBE_TOKEN, TELEGRAM_CHAT_ID="777000", ANTHROPIC_API_KEY="",
               GEMINI_API_KEY="", YOUTUBE_API_KEY="", GITHUB_TOKEN="",
               GOOGLE_CREDENTIALS=os.path.join(tmp, "no-google.json"),
               GIT_CEILING_DIRECTORIES=os.path.dirname(tmp), GYLYM_TEST_SANDBOX="1")
    return env


def copy_data(dst):
    """Копия базы (sqlite backup — целая, даже если бот в неё пишет) и настроек вида."""
    os.makedirs(dst, exist_ok=True)
    src_dir = os.environ.get("DATA_DIR") or os.path.join(ROOT, "data")
    db = os.path.join(src_dir, "bot.db")
    if os.path.exists(db):
        src, out = sqlite3.connect(db, timeout=30), sqlite3.connect(os.path.join(dst, "bot.db"))
        try:
            src.backup(out)
        finally:
            out.close()
            src.close()
    look = os.environ.get("LOOK_FILE") or os.path.join(src_dir, "look.json")
    if os.path.exists(look):
        shutil.copy(look, os.path.join(dst, "look.json"))


def in_copy(argv):
    """Не в песочнице: копия кода и базы → те же тесты там → копия удаляется."""
    tmp = tempfile.mkdtemp(prefix="gylym-test-")
    try:
        for d in ("bot", "factory", "jobs", "assets"):
            if os.path.isdir(os.path.join(ROOT, d)):
                shutil.copytree(os.path.join(ROOT, d), os.path.join(tmp, d),
                                ignore=shutil.ignore_patterns("__pycache__"))
        data = os.path.join(tmp, "data")
        copy_data(data)
        r = subprocess.run([sys.executable, "-m", "bot.tests", *argv], cwd=tmp, env=sandbox_env(tmp, data))
        return r.returncode
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------- запуск ----------------
def _compile_import(env):
    for code, what in ((COMPILE, "не компилируется"), (IMPORT, "не импортируется")):
        try:
            r = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=240)
        except subprocess.TimeoutExpired:
            return {"ok": False, "why": f"код {what}: дольше 4 минут"}
        if r.returncode != 0:
            tail = [x for x in ((r.stdout or "") + "\n" + (r.stderr or "")).strip().splitlines() if x.strip()]
            where = [x.strip() for x in tail if "Error compiling" in x or x.strip().startswith('File "')][-1:]
            return {"ok": False, "why": f"код {what}: " + " | ".join(where + tail[-1:])[:500],
                    "crash": "\n".join(tail[-40:])}
    return {"ok": True, "note": "bot и factory"}


def _group(name, ns, timeout, env, results, logs):
    t0, p = time.time(), None
    try:
        p = subprocess.Popen([sys.executable, "-m", "bot.tests.worker", name], env=env, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True)
        try:
            out, err = p.communicate(timeout=timeout)
            late = False
        except subprocess.TimeoutExpired:
            p.kill()
            out, err = p.communicate()
            late = True
    except Exception as e:
        out, err, late = "", f"{type(e).__name__}: {e}", False
    got = {}
    for line in (out or "").splitlines():
        if line.startswith("@@ "):
            try:
                r = json.loads(line[3:])
                got[r["n"]] = r
            except (ValueError, KeyError):
                pass
    tail = [x for x in (err or "").strip().splitlines() if x.strip()]
    for n in ns:
        if n not in got:
            why = (f"не уложился в {minutes(timeout)}" if late else
                   "не дошёл до конца: " + (tail[-1][:300] if tail else "без объяснения"))
            got[n] = {"n": n, "ok": False, "why": why}
        results[n] = got[n]
    logs[name] = (f"[группа {name}: {minutes(time.time() - t0)}, код {p.returncode if p else '?'}]\n"
                  + "\n".join(x for x in (out or "").splitlines() if not x.startswith("@@ "))[-6000:]
                  + "\n" + "\n".join(tail[-150:]))


def run_all():
    t0 = time.time()
    try:
        os.nice(10)                        # бот и настоящие сборки важнее тестов
    except (AttributeError, OSError):
        pass
    root = os.getcwd()
    base = dict(os.environ)
    results, logs = {}, {}
    if base.get("GYLYM_CHECKED") == "1":   # проверка обновления только что скомпилировала, импортировала и попробовала
        results[1] = {"ok": True, "note": "проверено выше"}
    else:
        results[1] = _compile_import(base)
    if not results[1]["ok"]:
        for n in TESTS:
            results.setdefault(n, {"ok": False, "why": "не запускался: код не собирается"})
        return report(results, logs, time.time() - t0)
    real = base.get("DATA_DIR") or os.path.join(root, "data")
    threads = []
    for name, ns, timeout in GROUPS:
        env = dict(base, PYTHONDONTWRITEBYTECODE="1")
        if name != "real":                     # своя чистая база для каждой группы
            data = os.path.join(root, "tests-data", name)
            os.makedirs(data, exist_ok=True)
            if name == "render" and os.path.exists(os.path.join(real, "look.json")):
                shutil.copy(os.path.join(real, "look.json"), os.path.join(data, "look.json"))   # вид как у Галы
            env.update(DATA_DIR=data, LOOK_FILE=os.path.join(data, "look.json"))
        th = threading.Thread(target=_group, args=(name, ns, timeout, env, results, logs), daemon=True)
        th.start()
        threads.append(th)
    for th in threads:
        th.join()
    return report(results, logs, time.time() - t0)


def report(results, logs, secs):
    ok = [n for n in TESTS if results.get(n, {}).get("ok")]
    lines = [f"{HEAD} {len(ok)} из {len(TESTS)} за {minutes(secs)}"]
    for n, name in TESTS.items():
        r = results.get(n, {"ok": False, "why": "не запускался"})
        if r.get("ok"):
            lines.append(f"✅ {n} {name}" + (f" — {r['note']}" if r.get("note") else ""))
        else:
            lines.append(f"❌ тест {n} «{name}»: {r.get('why') or 'не прошёл'}")
    lines.append("АВТОТЕСТЫ ПРОЙДЕНЫ" if len(ok) == len(TESTS) else "АВТОТЕСТЫ НЕ ПРОЙДЕНЫ")
    print("\n".join(lines), flush=True)
    bad = [n for n in TESTS if n not in ok]
    if bad:
        print("\n" + DETAILS)
        for n in bad:
            r = results.get(n, {})
            print(f"\n## тест {n} «{TESTS[n]}»")
            for p in r.get("all") or [r.get("why", "")]:
                print("• " + str(p))
            if r.get("crash"):
                print(r["crash"])
        for name, text in logs.items():
            if any(n in bad for g, ns, _ in GROUPS if g == name for n in ns):
                print(f"\n## вывод группы {name}\n{text}")
    sys.stdout.flush()
    return 0 if not bad else 1


def main(argv=()):
    if os.environ.get("GYLYM_TEST_SANDBOX") != "1":
        return in_copy(list(argv))
    return run_all()
