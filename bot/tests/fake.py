"""Заглушки автотестов: без сети, без трат и без следов вне песочницы.

- Сеть выключена целиком (сокеты). Telegram, Claude, Google-таблица, Gemini и YouTube отвечают из памяти:
  requests и python-telegram-bot подменены, всё отправленное записывается (net.tg, net.claude).
- Claude отвечает записанными ответами (answers.json): по очереди из net.queue или «по смыслу» запроса.
- Удалять, переносить и записывать файлы можно только во временной папке (там копия проекта и базы):
  в копии базы пути к кадрам и видео указывают на настоящие файлы сервера — их тесты трогать не должны.
"""
import builtins
import copy
import html.parser
import itertools
import json
import os
import re
import shutil
import socket
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ANSWERS = json.load(open(os.path.join(HERE, "answers.json"), encoding="utf-8"))
MEDIA = os.path.join(HERE, "samples")      # не «media»: папки с таким именем .gitignore не пускает в git


# ---------------- песочница ----------------
def guard_files(*roots):
    """Удалить/перенести/записать файл вне песочницы → PermissionError (тест это увидит как ошибку)."""
    allowed = [os.path.realpath(r) for r in (tempfile.gettempdir(), *roots) if r] + ["/dev"]

    def inside(p):
        try:
            rp = os.path.realpath(os.fsdecode(os.fspath(p)))
        except TypeError:
            return True                                  # номер открытого файла и т.п.
        return any(rp == a or rp.startswith(a + os.sep) for a in allowed)

    def wrap(fn, what, n=1):
        def g(*a, **k):
            if k.get("dir_fd") is None and k.get("src_dir_fd") is None:     # rmtree внутри работает по dir_fd
                for p in a[:n]:
                    if isinstance(p, (str, bytes, os.PathLike)) and not inside(p):
                        raise PermissionError(f"тест: {what} вне песочницы запрещено: {p}")
            return fn(*a, **k)
        return g
    os.remove = wrap(os.remove, "удалять")
    os.unlink = wrap(os.unlink, "удалять")
    os.rmdir = wrap(os.rmdir, "удалять")
    shutil.rmtree = wrap(shutil.rmtree, "удалять")
    shutil.move = wrap(shutil.move, "переносить", 2)
    os.replace = wrap(os.replace, "переносить", 2)
    os.rename = wrap(os.rename, "переносить", 2)
    real_open = builtins.open

    def open_(file, mode="r", *a, **k):
        if isinstance(file, (str, bytes, os.PathLike)) and any(c in mode for c in "wax+") and not inside(file):
            raise PermissionError(f"тест: писать вне песочницы запрещено: {file}")
        return real_open(file, mode, *a, **k)
    builtins.open = open_


def no_network():
    def off(*a, **k):
        raise OSError("тест: сеть выключена")
    socket.create_connection = off
    socket.getaddrinfo = off
    socket.socket.connect = off


# ---------------- Google-таблица (трекер) ----------------
class Cell:
    def __init__(self, value):
        self.value = value


class FakeSheet:
    """Вместо gspread-листа: строки в памяти (столбцы как в трекере: №, тема, дата, статус, оценка, …)."""

    def __init__(self):
        self.rows = [["№", "Тема", "Дата", "Статус", "Оценка", "Источники", "", "", "", "Заметки"]]
        for i, (t, s) in enumerate([("Неге аспан көк?", "Идея"), ("Қар неге ақ?", "Идея"),
                                    ("Неге теңіз тұзды?", "Идея"), ("Құстар неге ұшады?", "Идея"),
                                    ("Неге мұз жүзеді?", "Сценарий"), ("Ай неге өзгереді?", "Опубликовано")], 1):
            self.rows.append([str(i), t, "2026-11-20", s, "", "", "", "", "", ""])
        self.lock = threading.Lock()

    def _row(self, r):
        while len(self.rows) < r:
            self.rows.append([""] * 10)
        row = self.rows[r - 1]
        while len(row) < 10:
            row.append("")
        return row

    def col_values(self, col):
        with self.lock:
            return [r[col - 1] if len(r) >= col else "" for r in self.rows]

    def update(self, range_name=None, values=None, **kw):
        r = int("".join(ch for ch in range_name.split(":")[0] if ch.isdigit()))
        with self.lock:
            row = self._row(r)
            for i, v in enumerate(values[0]):
                row[i] = str(v)

    def update_cell(self, r, c, value):
        with self.lock:
            self._row(r)[c - 1] = str(value)

    def cell(self, r, c):
        with self.lock:
            return Cell(self._row(r)[c - 1])

    def get_all_values(self):
        with self.lock:
            return [list(r) for r in self.rows]


# ---------------- ответы Claude ----------------
def msg(content, stop="end_turn"):
    return {"id": "msg_test", "type": "message", "role": "assistant", "model": "test", "content": content,
            "stop_reason": stop, "usage": {"input_tokens": 100, "output_tokens": 50}}


def tool(obj):
    return msg([{"type": "tool_use", "id": "toolu_test", "name": "answer", "input": obj}], "tool_use")


def text(t, stop="end_turn"):
    return msg([{"type": "text", "text": t}], stop)


def answer(obj, stop="end_turn"):
    """Ответ в формате structured outputs (output_config.format): JSON текстом. У сценария params — строкой,
    как требует SCRIPT_SCHEMA (конструктор целиком в схему API не влезает)."""
    o = copy.deepcopy(obj)
    if isinstance(o, dict) and isinstance(o.get("scenes"), list):
        o.setdefault("look_request", "")
        o.setdefault("stock", [])
        for sc in o["scenes"]:
            if isinstance(sc, dict) and isinstance(sc.get("params"), dict):
                sc["params"] = json.dumps(sc["params"], ensure_ascii=False)
    return text(json.dumps(o, ensure_ascii=False), stop)


def api_error(status, message):
    """Ответ API с ошибкой (перегрузка, лимит…): заглушка вернёт его с этим HTTP-кодом."""
    return {"_status": status, "type": "error", "error": {"type": "overloaded_error", "message": message}}


def _last_script(payload):
    """Последний сценарий в переписке (для правок: агент возвращает его с изменённой анимацией)."""
    for m in reversed(payload.get("messages") or []):
        if m.get("role") == "assistant" and isinstance(m.get("content"), str):
            try:
                s = json.loads(m["content"])
                if isinstance(s, dict) and s.get("scenes"):
                    return s
            except ValueError:
                pass
    return None


def schema_problems(schema):
    """Что настоящий API не принял бы в output_config.format (лимиты structured outputs)."""
    probs, optional, unions = [], 0, 0

    def walk(x, path):
        nonlocal optional, unions
        if isinstance(x, dict):
            if "anyOf" in x or isinstance(x.get("type"), list):
                unions += 1
            if x.get("type") == "object":
                if x.get("additionalProperties") is not False:
                    probs.append(f"{path or 'корень'}: нет additionalProperties: false")
                props = x.get("properties") or {}
                optional += len([k for k in props if k not in (x.get("required") or [])])
                for k in x.get("required") or []:
                    if k not in props:
                        probs.append(f"{path}: required «{k}» нет в properties")
            for k, v in x.items():
                walk(v, f"{path}.{k}" if path else k)
        elif isinstance(x, list):
            for v in x:
                walk(v, path)
    walk(schema, "")
    if (schema or {}).get("type") != "object":
        probs.append("корень схемы — не объект")
    if optional > 24:
        probs.append(f"необязательных полей {optional} > 24")
    if unions > 16:
        probs.append(f"полей с несколькими типами {unions} > 16")
    return probs


def _script_in(text):
    """Сценарий из сообщения «Текущий сценарий (JSON): {…}» (правка анимации сценами)."""
    m = re.search(r"Текущий сценарий \(JSON\):\n(\{.*?\})\n\n", text, re.S)
    try:
        return json.loads(m.group(1)) if m else None
    except ValueError:
        return None


def auto_answer(payload):
    """Ответ «по смыслу» запроса — для команд, где важен не сам ответ, а что бот с ним справляется."""
    system = str(payload.get("system") or "")
    last = (payload.get("messages") or [{}])[-1].get("content")
    last = last if isinstance(last, str) else ""
    if "Верни ТОЛЬКО изменённые сцены" in last and payload.get("output_config"):   # правка анимации сценами
        s = _script_in(last)
        if s:
            sc = copy.deepcopy(s["scenes"][0])
            sc.setdefault("params", {})["emotion"] = "surprised"
            sc["params"] = json.dumps(sc["params"], ensure_ascii=False)
            return answer({"changed": [dict(sc, n=1)], "missing": [], "look_request": "", "stock": [],
                           "note": "Тест: удивление Зерека в сцене 1"})
    if "сценарист детского научного" in system and "СБОРНИК урока" in last:     # сборник: ровно K связок
        k = int(re.search(r"РОВНО (\d+) сцен", last).group(1))
        base = ANSWERS["script"]["scenes"]
        scenes = [dict(copy.deepcopy(base[i % (len(base) - 1)]), voice=f"Тест: фраза сборника {i + 1}.")
                  for i in range(k - 1)] + [copy.deepcopy(base[-1])]
        return answer(dict(copy.deepcopy(ANSWERS["script"]), title="Тест: сборник урока",
                           youtube_title="Дыбыс туралы бәрі", scenes=scenes))
    if "сценарист детского научного" in system:
        s = _last_script(payload)
        if s is None or "Правка" not in last:
            return answer(ANSWERS["script"])
        s = copy.deepcopy(s)
        for sc in s["scenes"]:                         # правка анимации: картинка другая, текст фраз тот же
            if sc.get("template") == "hook":
                sc.setdefault("params", {})["emotion"] = "surprised"
        return answer(s)
    if "фоторедактор" in system:
        return answer(ANSWERS["vision"])
    if "режиссёр детского научного" in system:
        return answer(ANSWERS["review"])
    if "контент-план" in system:
        return answer({"topics": ANSWERS["plan"]})
    if "общий вид роликов" in system:
        return answer({"changes": [{"key": k, "value": str(v)} for k, v in ANSWERS["look"]["changes"].items()],
                       "comment": ANSWERS["look"]["comment"]})
    if "реальные кадры к сценарию" in system:
        return answer({"shots": ANSWERS["shots"]})
    if "выбирать темы по школьной программе" in system:     # 📚 Бағдарлама: 3 вопроса по уроку
        return answer(ANSWERS["lesson_q_more"] if "уже были" in last else ANSWERS["lesson_q"])
    if "отбираешь референсы на YouTube" in system:          # поиск роликов: каратэ и не-детское — мимо
        found = re.findall(r"^(\d+)\. «([^»]*)»", last, re.M)
        keep = [int(n) for n, title in found if not re.search(r"karate|prank|horror", title, re.I)]
        return answer({"keep": keep, "visual": ["Опыт с фонариком и игрушкой на столе"] if keep else []})
    if "подбираешь реальные кадры из бесплатных фотобанков" in system:   # автокадры: берём первый кандидат
        refs = re.findall(r"Заказ ([a-z0-9_-]+)", json.dumps(payload.get("messages"), ensure_ascii=False))
        return answer({"picks": [{"ref": r, "pick": 1, "why": "Тест: честно показывает"} for r in refs]})
    if "помощник детского научного канала" in system:        # запасной путь поиска роликов (Haiku)
        props = (((payload.get("output_config") or {}).get("format") or {}).get("schema") or {}).get("properties", {})
        return answer({"score": 4, "reason": "Тест: понятный вопрос ребёнка"} if "score" in props else {"text": "test"})
    return text("{}")


# ---------------- YouTube: похожие ролики (id → название, канал, просмотры) ----------------
YT = {"yt1": ("Why are shadows short at noon? Science for kids", "SciKids", 350000),
      "yt2": ("Shadow experiment with a flashlight", "Home Lab", 120000),
      "yt3": ("Karate kids training — best kicks", "Judo & Karate Club", 900000),
      "yt4": ("How shadows work | science", "Learn Bright", 48000)}


# ---------------- Telegram отклоняет — как настоящий ----------------
class TgHtml(html.parser.HTMLParser):
    """Разметка, которую принимает Telegram: только эти теги, всё закрыто, & и < экранированы."""
    OK = {"b", "strong", "i", "em", "u", "ins", "s", "strike", "del", "code", "pre", "a", "tg-spoiler", "blockquote",
          "span"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack, self.problems, self.code = [], [], []

    def handle_starttag(self, tag, attrs):
        if tag not in self.OK:
            self.problems.append(f"тег <{tag}>")
        self.stack.append(tag)
        if tag == "code":
            self.code.append("")

    def handle_endtag(self, tag):
        if not self.stack or self.stack[-1] != tag:
            self.problems.append(f"лишний </{tag}>")
        else:
            self.stack.pop()

    def handle_data(self, data):
        if self.stack and self.stack[-1] == "code" and self.code:
            self.code[-1] += data


def html_problems(text):
    """(что не так с HTML для Telegram, тексты внутри <code>)."""
    p = TgHtml()
    p.feed(text)
    p.close()
    probs = list(p.problems)
    if p.stack:
        probs.append(f"не закрыты {p.stack}")
    for m in re.finditer("&", text):
        if not re.match(r"&(lt|gt|amp|quot|#\d+|#x[0-9a-fA-F]+);", text[m.start():m.start() + 9]):
            probs.append("неэкранированный &")
            break
    return probs, p.code


def tg_refuses(method, body):
    """Почему настоящий Telegram не принял бы это сообщение (или '')."""
    text, cap = body.get("text"), body.get("caption")
    if method == "sendMessage":
        if not str(text or "").strip():
            return "Bad Request: message text is empty"
        if len(str(text)) > 4096:
            return "Bad Request: message is too long"
    if cap is not None and len(str(cap)) > 1024:
        return "Bad Request: message caption is too long"
    if body.get("parse_mode") == "HTML":
        probs, _ = html_problems(str(text or cap or ""))
        if probs:
            return "Bad Request: can't parse entities: " + probs[0]
    return ""


# ---------------- сеть ----------------
class Net:
    """Telegram, Claude, Gemini и YouTube в памяти. Всё отправленное — в tg / claude."""

    def __init__(self):
        self.tg = []            # {"m": метод, "body", "text", "id"} — всё, что бот отправил в Telegram
        self.claude = []        # тела запросов к Claude
        self.queue = []         # заготовленные ответы Claude (по порядку); пусто — auto_answer
        self.files = {}         # file_id → путь к файлу (getFile и скачивание)
        self.raise_on = {}      # file_id → текст ошибки сети при скачивании (с адресом, как у requests)
        self.reject = {}        # метод Telegram → описание отказа
        self.fail_next = {}     # метод Telegram → [(код, описание)] — отказать столько раз, потом как обычно
        self.sheet = FakeSheet()
        self.unknown = []       # запросы на неизвестные адреса
        self.stock = []         # запросы к фотобанкам (адрес, параметры)
        self.yt = []            # поисковые запросы к YouTube
        self.stock_down = False  # True — фотобанки «не отвечают»
        self.ids = itertools.count(5000)
        self.lock = threading.Lock()

    def add_file(self, file_id, path):
        self.files[file_id] = path
        return file_id

    def texts(self, start=0):
        return [x["text"] for x in self.sent(start)]

    # --- один запрос: (код, тело-json или байты) ---
    def handle(self, url, body):
        host = url.split("/")[2] if "//" in url else url
        if host == "api.telegram.org":
            return self._telegram(url, body)
        if host == "api.anthropic.com":
            fmt = (body.get("output_config") or {}).get("format")
            if fmt:                                   # как настоящий API: схема вне лимитов → 400
                probs = schema_problems(fmt.get("schema"))
                if probs:
                    with self.lock:
                        self.claude.append(body)
                    return 400, {"type": "error", "error": {"type": "invalid_request_error",
                                                            "message": "output_config.format.schema: " + "; ".join(probs)}}
            with self.lock:
                self.claude.append(body)
                ans = self.queue.pop(0) if self.queue else auto_answer(body)
            if isinstance(ans, Exception):
                raise ans
            ans = dict(ans)
            return ans.pop("_status", 200), ans
        if host in ("pixabay.com", "commons.wikimedia.org", "cdn.pixabay.com", "upload.wikimedia.org"):
            return self._stock(host, url, body)
        if host == "generativelanguage.googleapis.com":
            return 200, {"candidates": [{"content": {"parts": [{"text": "Тест: Оценка: 4"}]}}]}
        if host == "www.googleapis.com" and "/youtube/v3/search" in url:
            with self.lock:
                self.yt.append(dict(body or {}))
            return 200, {"items": [{"id": {"videoId": v}} for v in YT]}
        if host == "www.googleapis.com" and "/youtube/v3/videos" in url:
            ids = str((body or {}).get("id") or "").split(",")
            return 200, {"items": [{"id": v, "snippet": {"channelTitle": YT[v][1], "title": YT[v][0],
                                                          "description": "test"},
                                    "statistics": {"viewCount": str(YT[v][2])}, "status": {"madeForKids": True}}
                                   for v in ids if v in YT]}
        self.unknown.append(url)
        return None, f"тест: сеть выключена ({host})"

    # --- фотобанки (автокадры): Pixabay и Wikimedia Commons ---
    def _stock(self, host, url, body):
        with self.lock:
            self.stock.append((url, dict(body or {})))
        if self.stock_down:
            return None, f"тест: фотобанк недоступен ({host})"
        if host in ("cdn.pixabay.com", "upload.wikimedia.org"):
            name = "clip.mp4" if url.split("?")[0].endswith(".mp4") else "photo.jpg"
            with open(os.path.join(MEDIA, name), "rb") as f:
                return 200, f.read()
        q = str((body or {}).get("q") or (body or {}).get("gsrsearch") or "")
        if host == "pixabay.com":
            if not body.get("key"):
                return 400, {"error": "[ERROR 400] Invalid or missing API key"}
            if "nothing" in q:
                return 200, {"total": 0, "hits": []}
            if "/api/videos" in url:
                return 200, {"total": 2, "hits": [{
                    "id": 100 + i, "pageURL": f"https://pixabay.com/videos/test-{i}/", "tags": "test, video",
                    "duration": 8, "user": f"video_author_{i}", "videos": {
                        "medium": {"url": f"https://cdn.pixabay.com/video/test{i}.mp4", "width": 1280, "height": 720,
                                   "size": 66624, "thumbnail": f"https://cdn.pixabay.com/video/test{i}.jpg"},
                        "tiny": {"url": f"https://cdn.pixabay.com/video/tiny{i}.mp4", "width": 640, "height": 360,
                                 "size": 30000, "thumbnail": f"https://cdn.pixabay.com/video/tiny{i}.jpg"}}}
                    for i in (1, 2)]}
            return 200, {"total": 3, "hits": [{
                "id": 10 + i, "pageURL": f"https://pixabay.com/photos/test-{i}/", "tags": q,
                "previewURL": f"https://cdn.pixabay.com/photo/p{i}_150.jpg",
                "webformatURL": f"https://cdn.pixabay.com/photo/p{i}_640.jpg",
                "largeImageURL": f"https://cdn.pixabay.com/photo/p{i}_1280.jpg",
                "imageWidth": 1280, "imageHeight": 1920, "user": f"pixabay_author_{i}"}
                for i in range(1, min(20, int(body.get("per_page") or 3)) + 1)]}
        if "nothing" in q:
            return 200, {"batchcomplete": ""}
        pages = {}
        for i, (lic, artist) in enumerate((("CC BY-SA 4.0", "Share Alike"), ("CC BY 4.0", "<a href='x'>Ivan Petrov</a>"),
                                           ("CC BY-NC 2.0", "NonCommercial"), ("CC0", "Anon"),
                                           ("Public domain", "Old")), 1):
            pages[str(500 + i)] = {"pageid": 500 + i, "index": i, "title": f"File:Test {i}.jpg", "imageinfo": [{
                "url": f"https://upload.wikimedia.org/wikipedia/commons/a/ab/Test_{i}.jpg",
                "thumburl": f"https://upload.wikimedia.org/wikipedia/commons/thumb/a/ab/Test_{i}.jpg/1600px-Test_{i}.jpg",
                "thumbwidth": 1600, "thumbheight": 1067, "width": 3000, "height": 2000, "mime": "image/jpeg",
                "descriptionurl": f"https://commons.wikimedia.org/wiki/File:Test_{i}.jpg",
                "extmetadata": {"LicenseShortName": {"value": lic}, "Artist": {"value": artist},
                                "ObjectName": {"value": f"Test {i}"}}}]}
        return 200, {"batchcomplete": "", "query": {"pages": pages}}

    def _telegram(self, url, body):
        path = url.split("api.telegram.org/", 1)[1].split("?")[0]
        if path.startswith("file/"):
            fid = path.rsplit("/", 1)[-1]
            if fid in self.raise_on:
                return None, self.raise_on[fid]
            p = self.files.get(fid)
            if not p:
                return 404, {"ok": False, "description": "Not Found"}
            with open(p, "rb") as f:
                return 200, f.read()
        method = path.rstrip("/").rsplit("/", 1)[-1]
        body = body if isinstance(body, dict) else {}
        rec = {"m": method, "body": body, "text": str(body.get("text") or body.get("caption") or ""), "id": None}
        with self.lock:
            self.tg.append(rec)
        if self.fail_next.get(method):           # одноразовые сбои: (код, описание) по очереди
            code, desc = self.fail_next[method].pop(0)
            return code, {"ok": False, "error_code": code, "description": desc}
        if method in self.reject:
            return 400, {"ok": False, "description": self.reject[method]}
        why = tg_refuses(method, body)
        if why:
            return 400, {"ok": False, "description": why}
        if method == "getFile":
            fid = str(body.get("file_id", ""))
            if fid in self.raise_on:
                return None, self.raise_on[fid]
            if fid not in self.files:
                return 400, {"ok": False, "description": "Bad Request: invalid file_id"}
            return 200, {"ok": True, "result": {"file_id": fid, "file_unique_id": fid,
                                                "file_size": os.path.getsize(self.files[fid]),
                                                "file_path": f"files/{fid}"}}
        if method.startswith(("send", "copy")):
            rec["id"] = next(self.ids)
            return 200, {"ok": True, "result": {"message_id": rec["id"], "date": int(time.time()),
                                                "chat": {"id": int(body.get("chat_id") or 1), "type": "private"}}}
        return 200, {"ok": True, "result": True}

    def sent(self, start=0, visible=True):
        """Сообщения бота после отметки start (visible — без служебных answerCallbackQuery и т.п.)."""
        skip = ("answerCallbackQuery", "editMessageReplyMarkup", "setMyCommands", "deleteWebhook", "getFile")
        return [x for x in self.tg[start:] if not visible or x["m"] not in skip]

    def find(self, part, start=0):
        """Последнее сообщение бота, в тексте которого есть part (или None)."""
        for x in reversed(self.sent(start)):
            if part in x["text"]:
                return x
        return None


def install(net):
    """Подменить requests, python-telegram-bot и сокеты. Вызывать до импорта кода бота."""
    no_network()
    import requests

    def request(self, method, url, params=None, data=None, headers=None, cookies=None, files=None, auth=None,
                timeout=None, allow_redirects=True, proxies=None, hooks=None, stream=None, verify=None, cert=None,
                json=None):
        body = json if isinstance(json, dict) else data if isinstance(data, dict) else params or {}
        code, out = net.handle(str(url), body)
        if code is None:
            raise requests.ConnectionError(out)
        r = requests.Response()
        r.status_code, r.url, r.encoding = code, str(url), "utf-8"
        r._content = out if isinstance(out, bytes) else _dumps(out)
        r._content_consumed = True
        r.headers["Content-Type"] = "application/octet-stream" if isinstance(out, bytes) else "application/json"
        return r
    requests.Session.request = request

    try:
        from telegram.request import HTTPXRequest

        async def do_request(self, url, method, request_data=None, *a, **k):
            body = {}
            if request_data is not None:
                try:
                    body = dict(request_data.parameters)
                except Exception:
                    body = {}
            code, out = net.handle(str(url), body)
            if code is None:
                from telegram.error import NetworkError
                raise NetworkError(out)
            return code, out if isinstance(out, bytes) else _dumps(out)
        HTTPXRequest.do_request = do_request
    except ImportError:
        pass


def _dumps(obj):
    return json.dumps(obj, ensure_ascii=False).encode()
