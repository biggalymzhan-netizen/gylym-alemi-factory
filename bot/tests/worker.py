"""Исполнитель группы автотестов: python -m bot.tests.worker main|render|real  (запускает runner.py).

Итог каждого теста — строка «@@ {json}» в stdout: n, ok, why (что не так), note (что проверено), sec.
Остальной вывод (журнал бота, завод) — просто текст, runner кладёт его в подробности.
"""
import asyncio
import json
import os
import sys
import time
import traceback

from .runner import TESTS


class T:
    def __init__(self, n):
        self.n, self.problems, self.notes = n, [], []

    def bad(self, text):
        self.problems.append(str(text))

    def need(self, cond, text):
        if not cond:
            self.bad(text)
        return bool(cond)

    def note(self, text):
        self.notes.append(str(text))


def _mask(s):
    try:
        from bot import logbuf
        return logbuf.mask(s)
    except Exception:
        return s


def emit(t, sec, crash=""):
    out = {"n": t.n, "ok": not t.problems, "why": _mask("; ".join(t.problems[:3]))[:600],
           "all": [_mask(p)[:300] for p in t.problems[:25]], "note": _mask("; ".join(t.notes))[:300],
           "sec": round(sec, 1), "crash": _mask(crash)[-3000:]}
    sys.stdout.flush()
    print("@@ " + json.dumps(out, ensure_ascii=False), flush=True)


def run(n, fn, *args):
    t, t0, crash = T(n), time.time(), ""
    try:
        r = fn(t, *args)
        if asyncio.iscoroutine(r):
            asyncio.run(r)
    except Exception:
        crash = traceback.format_exc()
        t.bad("тест упал: " + crash.strip().splitlines()[-1][:300])
    emit(t, time.time() - t0, crash)


def fail_all(ns, why):
    for n in ns:
        t = T(n)
        t.bad(why)
        emit(t, 0)


def main(group):
    os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    if group == "render":
        from . import build
        build.run_group(run, fail_all)
        return 0
    try:
        from . import cases
        env = cases.Env()
    except Exception:
        tb = traceback.format_exc()
        print(tb, file=sys.stderr)
        fail_all((2,) if group == "real" else (3, 4, 5, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 22),
                 "бот не запускается на заглушках: " + tb.strip().splitlines()[-1][:300])
        return 1
    if group == "real":
        run(2, cases.t2_real, env)
        return 0
    for n, fn in ((3, cases.t3_handlers), (4, cases.t4_script), (5, cases.t5_revise), (8, cases.t8_media),
                  (9, cases.t9_publish), (10, cases.t10_secrets), (11, cases.t11_one_by_one),
                  (12, cases.t12_program), (13, cases.t13_stock), (14, cases.t14_resilience),
                  (15, cases.t15_research), (16, cases.t16_economy), (17, cases.t17_backups),
                  (18, cases.t18_compilation), (19, cases.t19_audit_fixes), (20, cases.t20_autopilot), (22, cases.t22_outro)):
        k = len(env.catch.records)
        run(n, fn, env)
        env.catch.records[k:] = []          # предупреждения одного теста не мешают следующему
    return 0


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in ("main", "render", "real"):
        print("группы: main, render, real; названия тестов:", TESTS)
        sys.exit(2)
    sys.exit(main(sys.argv[1]))
