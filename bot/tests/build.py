"""Автотесты 6–7: мини-сборка 270×480 (jobs/test_all.json) и контролёр на этом ролике.

6 — все шаблоны, все действия конструктора, фото и видео, голос и музыка → mp4 есть, длина сходится,
    нет «запасной сцены» и других непонятых заводом мест, есть звук.
7 — контролёр: технические проверки без ИИ, раскадровка для Claude и его разбор (записанный ответ).
"""
import json
import re
import os
import subprocess
import sys
import tempfile
import time

from . import fake

JOB = os.path.join("jobs", "test_all.json")
RENDER_TIMEOUT = 300
# длительность переходов — как в factory/scenes.py (tr_*), делится на transition_speed из /вид
TRANS_SEC = {"slide": 0.35, "zoom": 0.4, "flash": 0.33, "spark": 0.7, "fade": 0.45, "cut": 0.0}


def _probe(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height,duration:"
                        "format=duration", "-of", "json", path], capture_output=True, text=True, timeout=60)
    return json.loads(r.stdout or "{}")


def _essence(out, err):
    """Из вывода завода — то, что объясняет сбой: трассировки ошибок и последние строки (без предупреждений Manim)."""
    blocks, cur, rest = [], None, []
    for x in ((out or "") + "\n" + (err or "")).splitlines():
        if x.startswith("Traceback (most recent call last)"):
            cur = [x]
        elif cur is not None:
            cur.append(x)
            if x and not x[0].isspace():                 # строка самой ошибки — конец трассировки
                blocks.append("\n".join(cur[-14:]))
                cur = None
        elif x.strip() and "WARNING" not in x and not x.startswith(" " * 20):
            rest.append(x)
    return "\n\n".join(blocks[-3:] + ["\n".join(rest[-8:])])


def t6_render(t, S):
    root = os.getcwd()
    job = json.load(open(JOB, encoding="utf-8"))
    for f in job.get("media_files", {}).values():
        f["path"] = os.path.join(root, f["path"])
    for sc in job["scenes"]:
        if sc.get("audio_path"):
            sc["audio_path"] = os.path.join(root, sc["audio_path"])
    work = tempfile.mkdtemp(prefix="t6-", dir=os.environ.get("DATA_DIR") or None)
    job_path, out, build = os.path.join(work, "job.json"), os.path.join(work, "test.mp4"), os.path.join(work, "b")
    json.dump(job, open(job_path, "w", encoding="utf-8"), ensure_ascii=False)
    env = dict(os.environ, VIDEO_OUT=out, BUILD_DIR=build, TELEGRAM_BOT_TOKEN="", PYTHONDONTWRITEBYTECODE="1")
    t0 = time.time()
    try:
        r = subprocess.run([sys.executable, "-m", "factory.render", job_path], cwd=root, env=env,
                           capture_output=True, text=True, timeout=RENDER_TIMEOUT)
    except subprocess.TimeoutExpired:
        t.bad(f"сборка не уложилась в {RENDER_TIMEOUT // 60} мин")
        return
    secs = time.time() - t0
    print(_essence(r.stdout, r.stderr), file=sys.stderr)          # для «/лог тест»: ошибки завода, без шума
    if r.returncode != 0 or not os.path.exists(out):
        from bot import logbuf
        t.bad("сборка упала: " + logbuf.reason(r.stderr or r.stdout))
        return
    try:
        warnings = json.load(open(os.path.join(build, "warnings.json"), encoding="utf-8"))
    except (OSError, ValueError):
        warnings = ["нет warnings.json"]
    for w in warnings:                      # «…показана запасная сцена» и всё, что завод не понял
        t.bad(w if "запасная сцена" in w else "завод не понял: " + w)
    if "Traceback" in (r.stderr or "") and not warnings:
        t.bad("в выводе завода ошибка: " + [x for x in r.stderr.strip().splitlines() if x.strip()][-1][:300])
    info = _probe(out)
    v = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), {})
    a = next((s for s in info.get("streams", []) if s.get("codec_type") == "audio"), None)
    dur = float((info.get("format") or {}).get("duration") or 0)
    t.need((v.get("width"), v.get("height")) == (270, 480), f"размер {v.get('width')}×{v.get('height')}")
    # длина: сцены по своему времени + переходы + 0,8 с финала; сцена не может быть короче своей фразы
    done = json.load(open(os.path.join(build, "job.json"), encoding="utf-8"))
    scenes = done["scenes"]
    total = sum(float(sc["dur"]) for sc in scenes)
    from factory import look
    from factory.scenes import pick_transition
    speed = max(0.3, float(look.load().get("transition_speed", 1.0)))
    trans = sum(TRANS_SEC.get(pick_transition(scenes, i), 0.35) for i in range(len(scenes) - 1)) / speed
    expect = total + trans + 0.8
    t.need(total - 0.3 <= dur <= expect + max(2.5, 0.05 * expect),
           f"длина {dur:.1f} с, а должна быть ≈{expect:.1f} с (сцены {total:.1f} + переходы {trans:.1f})")
    try:                                    # настоящие границы сцен для контролёра (аудит 08, шаг 4)
        timing = json.load(open(os.path.join(build, "timing.json"), encoding="utf-8"))
        st = timing.get("starts") or []
        t.need(len(st) == len(scenes) and st[0] == 0 and all(b > a for a, b in zip(st, st[1:]))
               and timing.get("end", 0) <= dur + 0.5,
               f"timing.json не сходится: {st[:4]}…, конец {timing.get('end')}, видео {dur:.1f}")
        done["_starts"] = st
    except (OSError, ValueError):
        t.bad("завод не записал timing.json (границы сцен)")
    voiced = [i + 1 for i, sc in enumerate(scenes) if sc.get("audio")]
    t.need(len(voiced) == sum(1 for sc in job["scenes"] if sc.get("audio_path")), "голос не подготовлен")
    if t.need(a is not None, "в ролике нет звука"):
        ad = float(a.get("duration") or dur)
        t.need(abs(ad - dur) < 0.6, f"звук {ad:.1f} с, видео {dur:.1f} с — звук обрезан или длиннее")
        from bot import review
        mean, peak = review.loudness(out)
        t.need(peak is not None and peak > -25, f"звук почти тихий (пик {peak} дБ)")
    S.update(video=out, job=done, warnings=warnings, script={
        "title": job.get("title", ""), "scenes": [{"template": sc.get("template"), "voice": sc.get("sub", ""),
                                                   "params": sc.get("params", {})} for sc in job["scenes"]]})
    t.note(f"{dur:.0f} с видео, {len(scenes)} сцен, голос в сценах {voiced}, сборка {secs:.0f} с")


def t7_review(t, S, net):
    if not S.get("video"):
        t.bad("нет ролика — мини-сборка не прошла")
        return
    from bot import review
    tech = review.tech_checks(S["video"], S["job"])
    t.need(not any("пустое" in x for _, x in tech), "контролёр не прочитал ролик")
    res = review.review(S["video"], S["script"], S["job"], use_ai=False, warnings=S["warnings"])
    t.need(isinstance(res, dict) and res.get("verdict") in ("ok", "fix"), f"разбор без вердикта: {res}")
    for i in res.get("issues", []):
        t.need(isinstance(i, dict) and i.get("problem"), f"замечание без текста: {i}")
    text = review.format_review(1, res, "preview")
    t.need(text.startswith("🔍 Контролёр"), "отчёт контролёра не сложился")
    k = len(net.claude)
    res2 = review.review(S["video"], S["script"], S["job"], use_ai=True, warnings=S["warnings"])
    t.need(len(net.claude) == k + 1, f"запросов к Claude {len(net.claude) - k} вместо 1")
    if len(net.claude) > k:
        img = next((c for c in net.claude[k]["messages"][0]["content"] if c.get("type") == "image"), None)
        t.need(img and len(img["source"]["data"]) > 2000, "раскадровка для Claude не собралась")
    t.need(not res2.get("ai_failed"), f"разбор Claude не принят: {res2.get('ai_failed')}")
    t.need(any(i.get("scene") == 2 and i.get("level") == "важно" for i in res2.get("issues", [])),
           "замечание Claude потерялось")
    t.need(review.fix_request(res2).startswith("Исправь по замечаниям"), "правка по замечаниям не сложилась")
    t.note(f"технических замечаний {len(tech)}, с Claude — {len(res2.get('issues', []))}")


def t21_scene_cache(t, S):
    """Кэш сцен (аудит 08, шаг 7): 5 сцен по клипам → правка одной → собирается 1 клип; звук и видео одной длины."""
    root = os.getcwd()
    job = json.load(open(JOB, encoding="utf-8"))
    for f in job.get("media_files", {}).values():
        f["path"] = os.path.join(root, f["path"])
    for sc in job["scenes"]:
        if sc.get("audio_path"):
            sc["audio_path"] = os.path.join(root, sc["audio_path"])
    voiced = next((i for i, sc in enumerate(job["scenes"]) if sc.get("audio_path")), 0)
    pick = sorted({0, 1, 2, voiced, len(job["scenes"]) - 1})
    job["scenes"] = [job["scenes"][i] for i in pick]
    work = tempfile.mkdtemp(prefix="t21-", dir=os.environ.get("DATA_DIR") or None)
    job.update(scene_cache=True, cache_dir=os.path.join(work, "cache"))

    def build(tag, j):
        jp, out, b = os.path.join(work, tag + ".json"), os.path.join(work, tag + ".mp4"), os.path.join(work, "b_" + tag)
        json.dump(j, open(jp, "w", encoding="utf-8"), ensure_ascii=False)
        env = dict(os.environ, VIDEO_OUT=out, BUILD_DIR=b, TELEGRAM_BOT_TOKEN="", PYTHONDONTWRITEBYTECODE="1")
        r = subprocess.run([sys.executable, "-m", "factory.render", jp], cwd=root, env=env, capture_output=True,
                           text=True, timeout=RENDER_TIMEOUT)
        made = re.search(r"SCENE_CACHE: собрано заново (\d+) из (\d+)", r.stdout or "")
        if r.returncode != 0 or not os.path.exists(out):
            t.bad(f"{tag}: сборка упала: " + _essence(r.stdout, r.stderr)[-300:])
            return None, None, None
        info = _probe(out)
        d = {s_.get("codec_type"): float(s_.get("duration") or 0) for s_ in info.get("streams", [])}
        timing = json.load(open(os.path.join(b, "timing.json"), encoding="utf-8"))
        return (int(made.group(1)) if made else None), d, timing

    t0 = time.time()
    made1, d1, tm1 = build("c1", job)
    if d1 is None:
        return
    t.need(made1 == len(pick), f"первая сборка с кэшем: собрано {made1} из {len(pick)} (или кэш не включился)")
    t.need(abs(d1.get("video", 0) - d1.get("audio", 0)) < 0.25, f"звук {d1.get('audio')} и видео {d1.get('video')} разной длины")
    t.need(len(tm1.get("starts", [])) == len(pick), "timing.json по кэшу не сходится")
    j2 = json.loads(json.dumps(job))
    j2["scenes"][1].setdefault("params", {})["emotion"] = "laugh"
    t1 = time.time()
    made2, d2, tm2 = build("c2", j2)
    if d2 is None:
        return
    t.need(made2 == 1, f"после правки одной сцены собрано {made2} сцен вместо 1")
    t.need(abs(d2.get("video", 0) - d1.get("video", 0)) < 0.2 and tm2.get("starts") == tm1.get("starts"),
           "после правки длина или границы сцен сдвинулись")
    t.note(f"{len(pick)} сцен: с кэшем {t1 - t0:.0f} с, правка одной сцены — {time.time() - t1:.0f} с")


def run_group(run, fail_all):
    net = fake.Net()
    fake.install(net)
    fake.guard_files(os.getcwd(), os.environ.get("DATA_DIR"))
    S = {}
    run(6, t6_render, S)
    run(7, t7_review, S, net)
    run(21, t21_scene_cache, S)
