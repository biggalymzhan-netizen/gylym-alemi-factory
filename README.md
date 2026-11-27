# Ғылым әлемі: бот и завод Shorts 🐆

## Сервер (основной режим)
Бот и сборка видео работают на одном сервере (Ubuntu 24.04).

Установка — под root на сервере:
```
curl -fsSL https://raw.githubusercontent.com/biggalymzhan-netizen/gylym-alemi-factory/main/install.sh | bash
```
- Обновить после изменений на GitHub: `gylym-update`
- Журнал бота: `journalctl -u gylym-bot -f`
- Перезапуск: `systemctl restart gylym-bot`
- Ключи: `/opt/gylym/.env`, доступ к таблице: `/opt/gylym/google.json` (в репозиторий НЕ попадают)

Команды в Telegram: `/help`, `/план 30`, `/пакет 7`, `/запись`, `/очередь`, `/shorts Тема`.

---
## Завод на GitHub Actions (запасной вариант)

Автоматическая сборка вертикальных видео для канала «Ғылым әлемі».
Задание (сценарий + голос) → анимация в стиле канала → готовое видео приходит в Telegram.

## Как это работает

1. Бот (Google Apps Script) отправляет сюда задание: сцены, текст, ID голосовых из Telegram.
2. GitHub Actions скачивает голос, чистит его (шум, паузы, громкость) и собирает анимацию в Manim.
3. Готовое видео приходит в чат с ботом. Черновик 540p собирается быстро, финал 1080p идёт на YouTube.

## Настройка (один раз)

**Settings → Secrets and variables → Actions → New repository secret**
- Name: `TELEGRAM_BOT_TOKEN`
- Secret: токен бота от @BotFather

## Ручной запуск (проверка)

**Actions → «Сборка Shorts» → Run workflow**: укажи свой Chat ID и качество. Через несколько минут видео придёт в Telegram.

## Формат задания

```json
{
  "title": "Аспан неге көк?",
  "chat_id": "123456789",
  "quality": "draft",
  "scenes": [
    {"template": "hook", "sub": "Текст субтитра", "audio_file_id": "ID голосового из Telegram",
     "params": {"title": "Аспан неге көк?"}}
  ]
}
```

Если `audio_file_id` нет, длительность сцены считается по длине текста (удобно для тестов).

## Шаблоны сцен

| Шаблон | Что показывает | params |
|---|---|---|
| `hook` | Зерек думает + вопрос-заголовок | `title`, `emotion` |
| `show` | 1–3 объекта с подписями | `objects`, `labels`, `title` |
| `compare` | два объекта «vs» | `left{obj,label}`, `right{obj,label}`, `title` |
| `process` | цепочка из 2–3 шагов со стрелками | `steps[{obj,label}]` |
| `fact` | «Ойпырмай!» + карточка с фактом | `exclaim`, `text`, `emotion` |
| `outro` | Зерек, Ұшқын, «Жазыл!» | `text` |
| `sky_scatter` | спецсцена: рассеяние света в атмосфере | — |

Эмоции Зерека: `happy`, `surprised`, `thinking`, `aha`, `laugh`.

## Библиотека объектов

`sun, earth, moon, cloud, drop, snowflake, atom, lightning, plant, star, magnet, wave_long, wave_short, thermometer, eye, light_ray, rainbow, ice, fire, question`

Новые объекты добавляются в `factory/objects.py`.

## Структура

```
factory/style.py    — палитра, фон, свечение, субтитры
factory/objects.py  — библиотека объектов
factory/scenes.py   — шаблоны сцен и главная сцена
factory/render.py   — сборка: голос → видео → Telegram
assets/             — Зерек, Ұшқын, шрифт Nunito (OFL)
jobs/example.json   — пример: «Аспан неге көк?»
```


_Проверка обновления из Telegram — 28.11.2026._
