"""Публикация в YouTube (полуавтомат): бот готовит пакет — видео, название, описание, теги и дату,
Гала ставит ролик в приложении YouTube на запланированное время. Один ролик в день, в 18:00 по Астане.

Когда Google одобрит заявку на аудит API, сюда добавится автозагрузка (видео сразу встанет в расписание).
"""
import datetime
import html
import zoneinfo

from . import config as C, db

PUB_HOUR = 18
DAYS = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]
MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября",
          "ноября", "декабря"]


def tz():
    return zoneinfo.ZoneInfo(C.TIMEZONE)


def now():
    return datetime.datetime.now(tz())


def slots():
    """Занятые дни: {'2026-12-10': pid}."""
    return db.kv_get("slots", {}) or {}


def human(d):
    return f"{DAYS[d.weekday()]}, {d.day} {MONTHS[d.month - 1]}"


def start_day():
    """С какого дня ставить: не раньше /расписание с ДД.ММ и не раньше завтра (сегодня — если ещё до 15:00)."""
    n = now()
    first = n.date() if n.hour < 15 else n.date() + datetime.timedelta(days=1)
    s = db.kv_get("slots_from")
    if s:
        try:
            first = max(first, datetime.date.fromisoformat(s))
        except ValueError:
            pass
    return first


def free_days(k=7, after=None):
    taken = slots()
    d = after or start_day()
    out = []
    while len(out) < k:
        if d.isoformat() not in taken:
            out.append(d)
        d += datetime.timedelta(days=1)
    return out


def take(day, pid):
    s = slots()
    for k in [k for k, v in s.items() if v == pid]:      # ролик переносят — освобождаем старый день
        s.pop(k)
    s[day.isoformat()] = pid
    db.kv_set("slots", s)


def day_of(pid):
    for k, v in slots().items():
        if v == pid:
            return datetime.date.fromisoformat(k)
    return None


def day_ahead(pid):
    """День ролика в расписании, если его 18:00 ещё впереди. Прошедший день пакету не годится (бывает, когда
    «📤 Публикация» нажата под старым видео ещё раз) — тогда пакет предложит ближайший свободный."""
    d = day_of(pid)
    if d and datetime.datetime.combine(d, datetime.time(PUB_HOUR), tz()) > now():
        return d
    return None


def package(p, day):
    """Текст пакета (HTML: значения в <code> копируются одним нажатием)."""
    s = p["script"] or {}
    title = s.get("youtube_title") or s.get("title", "")
    comp = db.kv_get(f"comp_{p['id']}")               # сборник 16:9 — не Shorts
    if comp:
        title = title.replace("#shorts", "").replace("#Shorts", "").strip()
    elif "#shorts" not in title.lower():
        title = (title + " #shorts").strip()
    desc, playlist = with_labels(p)
    tags = ", ".join(s.get("tags", []))
    e = html.escape
    return (f"📤 <b>#{p['id']} «{e(s.get('title', ''))}» → YouTube</b>\n"
            f"🗓 Дата: <b>{human(day)}, {PUB_HOUR}:00</b> (Астана)\n\n"
            + ("1️⃣ Видео — по ссылке «⬇️ Полное качество» (сообщение о готовом сборнике) → скачать на телефон.\n"
               if comp else "1️⃣ Видео — в сообщении выше: ⋯ → «Сохранить в галерею».\n")
            + "2️⃣ YouTube → ➕ → «Загрузить видео» → выбери ролик.\n"
            f"3️⃣ Название (нажми — скопируется):\n<code>{e(title)}</code>\n\n"
            f"4️⃣ Описание:\n<code>{e(desc)}</code>\n\n"
            "5️⃣ Аудитория → «Да, это видео для детей».\n"
            + (f"📚 Плейлист → «{e(playlist)}» (нет такого — «Создать плейлист» с этим названием).\n" if playlist else "")
            + f"6️⃣ Видимость → «Запланировать» → {day.day} {MONTHS[day.month - 1]}, {PUB_HOUR}:00 → «Загрузить».\n\n"
            + (f"Теги (по желанию, в YouTube Studio):\n<code>{e(tags)}</code>\n\n" if tags else "")
            + ("🔗 После публикации: YouTube Studio → каждый Shorts урока → «Связанное видео» → этот выпуск "
               "(зритель Shorts перейдёт на сборник).\n\n" if comp else "")
            + "Поставила — нажми «✅ Запланировала».")


def with_labels(p):
    """Описание для YouTube + метка урока («4-сынып · Жаратылыстану · 19-сабақ») и подписи авторов кадров из
    фотобанков (лицензия CC BY требует указать автора). → (описание, название плейлиста или "")."""
    s = p.get("script") or {}
    desc = str(s.get("description", "")).strip()
    playlist = ""
    comp = db.kv_get(f"comp_{p['id']}")
    if comp:                                            # сборник: метка урока, таймкоды, плейлист предмета
        if comp.get("label") and comp["label"] not in desc:
            desc = f"📚 {comp['label']}\n" + desc
        if comp.get("timecodes"):
            desc += "\n\n" + comp["timecodes"]
        try:
            from . import curriculum
            b = curriculum.book(comp["key"])
            playlist = f"{b['subject']} · {b['grade']}-сынып" if b else ""
        except Exception:
            pass
    try:
        from . import curriculum
        les = None if comp else curriculum.of(p["id"])
        if les and les.get("label"):
            if les["label"] not in desc:
                desc = f"📚 {les['label']}\n" + desc
            b, _, _ = curriculum.lesson(les["key"], les["n"])
            playlist = f"{b['subject']} · {b['grade']}-сынып" if b else ""
    except Exception:
        pass
    try:
        from . import media
        credits = []
        for i in media.ids_in_script(s):
            c = media.credit(media.get(i))
            if c and c not in credits:
                credits.append(c)
        if credits:
            desc += "\n\nКадрлар / кадры: " + "; ".join(credits)
    except Exception:
        pass
    return desc, playlist


def schedule_text():
    """Что уже стоит в расписании и ближайшие свободные дни."""
    today = now().date()
    rows = []
    for k, pid in slots().items():
        d = datetime.date.fromisoformat(k)
        if d >= today:
            p = db.get(pid)
            name = ((p["script"] or {}).get("title") or p["topic"]) if p else "?"
            rows.append((d, f"✅ {human(d)} — #{pid} «{name}»"))
    rows.sort()
    s = db.kv_get("slots_from")
    head = f"🗓 Публикации — по ролику в день, {PUB_HOUR}:00 (Астана)"
    if s:
        head += f"\nНовые ставлю начиная с {human(datetime.date.fromisoformat(s))} (/расписание сброс — с ближайшего)"
    return (head + "\n\nЗапланировано:\n" + ("\n".join(r for _, r in rows) or "пока ничего") +
            "\n\nБлижайшие свободные дни:\n" + "\n".join(f"▫️ {human(d)}" for d in free_days(7)))


AUDIT_GUIDE = """📮 Автопубликация через YouTube API — как подать заявку

Пока Google не проверит наш проект, загруженные через API ролики становятся «Приватными» и их нельзя открыть — поэтому сейчас полуавтомат: бот готовит всё, ты ставишь в приложении.

Заявка (лучше с компьютера, 15 минут):
1. Открой форму: support.google.com/youtube/contact/yt_api_form
2. «I am completing a Compliance Audit or requesting additional API quota».
3. Имя, организация (можно «Ғылым әлемі», физлицо), сайт — ссылка на канал.
4. Project Number — из Google Cloud (Главная проекта → Project number, только цифры).
5. API Client: «Internal use only» (только для своего канала).
6. Как используем: «Upload our own educational Shorts for children to our own channel, scheduled publishing, made-for-kids flag set. No access to other users' data.»
7. Отправить. Ответ приходит на почту — бывает через несколько недель; могут попросить скриншоты или видео работы бота.

Когда одобрят — скажи мне: включу автозагрузку, и ролики будут сами вставать в расписание на 18:00."""


SHOOT_MEMO = """📸 Памятка: как снимать для «Ғылым әлемі»

• Держи телефон ВЕРТИКАЛЬНО. Горизонтальное тоже пригодится — станет «открыткой».
• Видео 5–15 секунд, плавно. Первые и последние 2 секунды — без движения.
• Качество 1080p, 30 кадров/с (4K не нужно: тяжёлое, бот не скачает больше 20 МБ).
• Снимай крупно предмет и общий план места — два кадра лучше одного.
• Свет из-за спины, не против солнца. Протри объектив 🙂
• Лица посторонних крупно — лучше не надо (детский канал). Надписи и вывески — можно.
• Звук не нужен: в ролике будет твой голос и музыка.
• Увидела интересное — сразу снимай и шли боту. Можно с подписью: «Фудзи из поезда», «почему снег синий?».
• Фото лучше слать ФАЙЛОМ (скрепка → Файл): так не теряется качество. Видео — как обычно.
• Пачка из 3–6 кадров одного места → кнопка «🎬 Ролик из этих кадров»."""
