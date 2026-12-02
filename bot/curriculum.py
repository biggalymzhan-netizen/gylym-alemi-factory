"""Школьная программа как источник тем (шаг 8 плана 07, раздел 6): кнопка «📚 Бағдарлама».

assets/curriculum/*.json — по файлу на класс и предмет: key, grade, subject, sections[{n, title, lessons[{n, title,
star?, note?}]}]. Новое оглавление — Гала присылает фото в чат Claude, он делает JSON и кладёт в архив обновления.
Учебник — компас, не сценарий: из книги берём только тему урока, вопрос и объяснение — свои, «из жизни».

Связь ролика с уроком — в kv: lesson:<key>-<№> → [ролики], lesson_of_<ролик> → {key, n, label, title}
(нужно для счётчика и для сборника по уроку, шаг 11).
"""
import glob
import json
import logging
import os
import re

from . import config as C, db

DIR = os.path.join(C.ROOT, "assets", "curriculum")
KEY_RE = re.compile(r"[a-z0-9-]{1,30}")
log = logging.getLogger(__name__)


def check(book):
    """Что не так с файлом программы (пусто — всё в порядке)."""
    probs = []
    if not KEY_RE.fullmatch(str(book.get("key", ""))):
        probs.append(f"key «{book.get('key')}»: только латиница, цифры и дефис, до 30 знаков")
    if not isinstance(book.get("grade"), int) or not str(book.get("subject", "")).strip():
        probs.append("нет grade (число) или subject")
    seen = set()
    for s in book.get("sections") or []:
        if not isinstance(s.get("n"), int) or not str(s.get("title", "")).strip():
            probs.append(f"раздел без номера или названия: {str(s)[:60]}")
        for ls in s.get("lessons") or []:
            n = ls.get("n")
            if not isinstance(n, int) or not str(ls.get("title", "")).strip():
                probs.append(f"урок без номера или названия: {str(ls)[:60]}")
            elif n in seen:
                probs.append(f"урок {n} повторяется")
            seen.add(n)
    if not seen:
        probs.append("нет уроков")
    return probs


def books():
    """Все программы: {key: book}, по классу и предмету. Сломанный файл пропускаем (причина — в журнал)."""
    out = {}
    for path in sorted(glob.glob(os.path.join(DIR, "*.json"))):
        try:
            b = json.load(open(path, encoding="utf-8"))
        except (OSError, ValueError) as e:
            log.warning("программа %s не читается: %s", os.path.basename(path), e)
            continue
        probs = check(b) if isinstance(b, dict) else ["не объект"]
        if probs:
            log.warning("программа %s: %s", os.path.basename(path), "; ".join(probs[:3]))
            continue
        out[b["key"]] = b
    return dict(sorted(out.items(), key=lambda kv: (kv[1]["grade"], kv[1]["subject"])))


def book(key):
    return books().get(key)


def name(b):
    return f"{b['grade']}-сынып · {b['subject']}"


def short(title):
    """«Жанды табиғат · Өсімдіктер» → «Өсімдіктер» (для кнопок)."""
    return str(title).split("·")[-1].strip()


def section(b, sn):
    return next((s for s in b["sections"] if s["n"] == sn), None)


def lesson(key, n):
    """(книга, раздел, урок) или (None, None, None)."""
    b = book(key)
    if b:
        for s in b["sections"]:
            for ls in s["lessons"]:
                if ls["n"] == n:
                    return b, s, ls
    return None, None, None


def label(key, n):
    """Метка серии: «4-сынып · Жаратылыстану · 19-сабақ»."""
    b, _, _ = lesson(key, n)
    return f"{name(b)} · {n}-сабақ" if b else ""


def videos(key, n):
    """Ролики урока (без отменённых)."""
    out = []
    for pid in db.kv_get(f"lesson:{key}-{n}", []) or []:
        p = db.get(pid)
        if p and p["stage"] != "cancelled":
            out.append(p)
    return out


def count(key, n):
    return len(videos(key, n))


def add_video(key, n, pid):
    """Ролик сделан по уроку: в список урока и «урок» в kv ролика."""
    b, _, ls = lesson(key, n)
    if not b:
        return
    lst = db.kv_get(f"lesson:{key}-{n}", []) or []
    if pid not in lst:
        lst.append(pid)
        db.kv_set(f"lesson:{key}-{n}", lst)
    db.kv_set(f"lesson_of_{pid}", {"key": key, "n": n, "label": label(key, n), "title": ls["title"]})


def of(pid):
    """Урок ролика или None."""
    return db.kv_get(f"lesson_of_{pid}")


# ---------------- 3 неожиданных вопроса по уроку (Claude) ----------------
Q_SYSTEM = """Ты помогаешь автору детского научного YouTube-канала «Ғылым әлемі» (казахский язык, дети 8–12 лет,
Shorts 30–50 секунд) выбирать темы по школьной программе Казахстана. Учебник — компас, а не сценарий:
книга отвечает «что это», ролик — «почему так в жизни».
По теме урока предложи 3 разных НЕОЖИДАННЫХ вопроса, которые ребёнок задал бы сам, глядя на жизнь вокруг:
Астана и Казахстан, зима и мороз, степь, киіз үй, дача, кухня, спорт (дзюдо), школа, транспорт.
- kk: вопрос на казахском, «Неге…?» или «Қалай…?», до 10 слов, без терминов из учебника;
- ответ — проверенная наука школьного уровня ИМЕННО по теме урока, его можно показать анимацией или опытом
  за минуту дома; не «что такое …» и не пересказ учебника; три вопроса — про разные стороны темы;
- ru: перевод вопроса на русский; idea: одна строка по-русски — что покажем и в чём «вау».
Примеры: урок «Дыбысты бәсеңдетуге бола ма?» → «Неге қар жауғанда дала тым тыныш?»;
«Архимед заңы» → «Неге алып кеме батпайды, ал тиын батады?»; «Көлеңке» → «Неге түсте көлеңке қысқа, ал кешке ұзын?»."""

Q_SCHEMA = {"type": "object", "properties": {"questions": {"type": "array", "items": {
    "type": "object", "properties": {"kk": {"type": "string"}, "ru": {"type": "string"}, "idea": {"type": "string"}},
    "required": ["kk", "ru", "idea"]}}}, "required": ["questions"]}


def questions(key, n, avoid=()):
    """3 вопроса [{kk, ru, idea}] по уроку. avoid — уже сделанные и уже предложенные (не повторять)."""
    from . import agent
    b, s, ls = lesson(key, n)
    if not b:
        raise ValueError(f"нет урока {n}")
    req = (f"{name(b)}, раздел «{s['title']}», {n}-сабақ: «{ls['title']}».\n"
           + "".join(f"Соседний урок: «{x['title']}»\n" for x in s["lessons"] if abs(x["n"] - n) == 1)
           + ("Эти вопросы уже были — не повторяй и не предлагай похожие:\n" + "\n".join(f"- {a}" for a in avoid)
              if avoid else ""))
    ans = agent.call_claude_json([{"role": "user", "content": req}], system=Q_SYSTEM, max_tokens=6000,
                                 schema=Q_SCHEMA, what="вопросы по уроку", model=agent.HAIKU)   # шаг 6: Haiku
    out = []
    for q in (ans.get("questions") if isinstance(ans, dict) else None) or []:
        if isinstance(q, dict) and str(q.get("kk", "")).strip():
            out.append({"kk": str(q["kk"]).strip(), "ru": str(q.get("ru", "")).strip(),
                        "idea": str(q.get("idea", "")).strip()})
    if not out:
        raise ValueError("Claude не предложил вопросов")
    return out[:3]
