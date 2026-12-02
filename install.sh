#!/usr/bin/env bash
# Установка бота «Ғылым әлемі» на чистый сервер Ubuntu 24.04.
# Запуск (под root):
#   curl -fsSL https://raw.githubusercontent.com/biggalymzhan-netizen/gylym-alemi-factory/main/install.sh | bash
# Только обновить службу (бот запускается через сторожа bot/guard.py), ничего не переустанавливая:
#   bash /opt/gylym/install.sh --service
set -euo pipefail

REPO="${REPO:-https://github.com/biggalymzhan-netizen/gylym-alemi-factory.git}"
DIR="${DIR:-/opt/gylym}"
USER_NAME="gylym"
say() { echo -e "\n\033[1;36m▶ $*\033[0m"; }

[ "$(id -u)" = "0" ] || { echo "Запусти под root"; exit 1; }

write_service() {
# Бот запускается через сторожа: 3 неудачных старта новой версии подряд → сторож сам вернёт прежнюю.
cat > /etc/systemd/system/gylym-bot.service <<EOF
[Unit]
Description=Gylym Alemi Telegram bot
After=network-online.target
Wants=network-online.target
StartLimitIntervalSec=0

[Service]
User=$USER_NAME
WorkingDirectory=$DIR
ExecStart=$DIR/.venv/bin/python -m bot.guard
Restart=always
RestartSec=10
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
EOF

cat > /usr/local/bin/gylym-update <<EOF
#!/usr/bin/env bash
# Обновить бота после изменений на GitHub (не запустится 3 раза подряд — сторож вернёт прежнюю версию)
set -e
sudo -u $USER_NAME git -C $DIR pull
sudo -u $USER_NAME $DIR/.venv/bin/pip install -q -r $DIR/requirements-bot.txt
systemctl restart gylym-bot
echo "✓ Обновлено и перезапущено"
EOF
chmod +x /usr/local/bin/gylym-update
}

if [ "${1:-}" = "--service" ]; then
  [ -f "$DIR/bot/guard.py" ] || { echo "Нет $DIR/bot/guard.py — сначала примени обновление со сторожем."; exit 1; }
  write_service
  systemctl daemon-reload
  systemctl restart gylym-bot
  sleep 8
  systemctl --no-pager --lines=5 status gylym-bot || true
  echo -e "\n\033[1;32m✓ Служба обновлена: бот запускается через сторожа. В Telegram придёт «🟢 Бот запущен».\033[0m"
  exit 0
fi

[ -z "${NO_TTY:-}" ] && exec < /dev/tty   # чтобы вопросы работали даже при запуске через curl | bash

say "0/7 Проверка сети…"
# На некоторых VPS IPv6 подвисает — предпочитаем IPv4
grep -q '^precedence ::ffff:0:0/96' /etc/gai.conf 2>/dev/null || echo 'precedence ::ffff:0:0/96 100' >> /etc/gai.conf
echo 'Acquire::ForceIPv4 "true";' > /etc/apt/apt.conf.d/99ipv4
# «Большие пакеты зависают» (так было на Hoster.kz): если файл ~300 КБ не качается за 20 с — MTU 1400 навсегда
IFACE="$(ip route show default | awk '{print $5; exit}')"
TEST_URL="https://raw.githubusercontent.com/biggalymzhan-netizen/gylym-alemi-factory/main/assets/fonts/Nunito.ttf"
if [ -n "$IFACE" ] && ! curl -4 -fsS --max-time 20 -o /dev/null "$TEST_URL"; then
  echo "  Сеть подвисает на больших пакетах — ставлю MTU 1400 для $IFACE"
  ip link set dev "$IFACE" mtu 1400
  printf '[Unit]\nAfter=network-online.target\nWants=network-online.target\nBefore=gylym-bot.service\n[Service]\nType=oneshot\nExecStart=/usr/sbin/ip link set dev %s mtu 1400\n[Install]\nWantedBy=multi-user.target\n' "$IFACE" \
    > /etc/systemd/system/mtu1400.service
  systemctl enable mtu1400 > /dev/null 2>&1 || true
fi

say "1/7 Системные пакеты (3–5 минут)…"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq git python3-venv python3-dev build-essential pkg-config \
  ffmpeg libcairo2-dev libpango1.0-dev fontconfig > /dev/null

say "2/7 Файл подкачки (страховка памяти при сборке видео)…"
if ! swapon --show | grep -q swap; then
  fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile > /dev/null && swapon /swapfile
  grep -q '/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

say "3/7 Пользователь и код…"
id "$USER_NAME" &>/dev/null || useradd -m -s /bin/bash "$USER_NAME"
if [ -d "$DIR/.git" ]; then
  sudo -u "$USER_NAME" git -C "$DIR" pull -q
else
  git clone -q "$REPO" "$DIR"
  chown -R "$USER_NAME:$USER_NAME" "$DIR"
fi

say "4/7 Python-окружение (5–10 минут, это нормально)…"
sudo -u "$USER_NAME" python3 -m venv "$DIR/.venv"
sudo -u "$USER_NAME" "$DIR/.venv/bin/pip" install -q --upgrade pip
# точные версии прежнего сервера (бот пишет их каждую ночь и кладёт на GitHub при обновлении) — если есть
if [ -f "$DIR/bot/requirements-lock.txt" ]; then
  sudo -u "$USER_NAME" "$DIR/.venv/bin/pip" install -q -r "$DIR/bot/requirements-lock.txt" \
    || echo "  ⚠ Точные версии не встали — ставлю обычные"
fi
sudo -u "$USER_NAME" "$DIR/.venv/bin/pip" install -q -r "$DIR/requirements-bot.txt"

say "5/7 Шрифты…"
mkdir -p /usr/local/share/fonts/gylym
cp "$DIR"/assets/fonts/*.ttf /usr/local/share/fonts/gylym/
fc-cache -f > /dev/null

say "6/7 Ключи…"
ENV="$DIR/.env"
if [ ! -f "$ENV" ]; then
  echo "Вставь значения (Ctrl+Shift+V или правый клик) и нажми Enter."
  echo "Секретные ключи при вставке НЕ видны на экране — так и должно быть."
  read -rsp "  Токен Telegram-бота: " TG; echo
  read -rp  "  Chat ID (число): " CHAT
  read -rsp "  Ключ Anthropic (sk-ant-...): " ANT; echo
  read -rsp "  Ключ Gemini (Enter — пропустить): " GEM; echo
  read -rsp "  Ключ YouTube API (Enter — пропустить): " YT; echo
  echo "  Проверка длины (сами ключи не показываю): Telegram ${#TG} (норма ~46), Chat ID ${#CHAT}, Anthropic ${#ANT} (~100–110), Gemini ${#GEM}, YouTube ${#YT} (~39)"
  echo "  Если число в 2–3 раза больше нормы — ключ вставился несколько раз: исправь потом в  nano $DIR/.env"
  cat > "$ENV" <<EOF
TELEGRAM_BOT_TOKEN=$TG
TELEGRAM_CHAT_ID=$CHAT
ANTHROPIC_API_KEY=$ANT
GEMINI_API_KEY=$GEM
YOUTUBE_API_KEY=$YT
EOF
  chown "$USER_NAME:$USER_NAME" "$ENV"; chmod 600 "$ENV"
else
  echo "  .env уже есть — оставляю как есть."
fi

GJ="$DIR/google.json"
if [ ! -f "$GJ" ]; then
  echo
  echo "Теперь доступ к Google Таблице."
  echo "Открой скачанный JSON-файл сервисного аккаунта в Блокноте, выдели всё (Ctrl+A), скопируй,"
  echo "вставь сюда, нажми Enter, затем Ctrl+D. (На экране ключ не появится — так и задумано.)"
  stty -echo 2>/dev/null || true
  cat > "$GJ"
  stty echo 2>/dev/null || true
  chown "$USER_NAME:$USER_NAME" "$GJ"; chmod 600 "$GJ"
  python3 -c "import json;d=json.load(open('$GJ'));print('  ✓ Сервисный аккаунт:', d['client_email'])" \
    || { echo "  ✗ Это не похоже на JSON-ключ. Удали файл: rm $GJ и запусти установку ещё раз."; exit 1; }
fi

say "7/7 Автозапуск…"
write_service

echo
read -rp "Ты выключила триггеры в старом боте (Apps Script)? [y/n] " OK
OK="${OK//[[:space:]]/}"; OK="${OK,,}"
case "$OK" in y|yes|д|да|l) OK=y ;; esac
systemctl daemon-reload
systemctl enable gylym-bot > /dev/null
if [ "$OK" = "y" ]; then
  systemctl restart gylym-bot
  sleep 5
  systemctl --no-pager --lines=5 status gylym-bot || true
  echo -e "\n\033[1;32m✓ Готово! Бот должен написать в Telegram «🟢 Бот запущен на сервере».\033[0m"
else
  echo "Выключи триггеры и запусти бота командой:  systemctl start gylym-bot"
fi
echo "Журнал бота:  journalctl -u gylym-bot -f  (или /лог в Telegram)      Обновление:  gylym-update"
