#!/usr/bin/env bash
# Установка spb-digest-bot на Ubuntu/Debian VPS с systemd-таймером.
# Запуск:
#   TG_BOT_TOKEN="..." TG_CHAT_ID="-100..." GEMINI_API_KEY="..." bash install-vps.sh
set -euo pipefail

APP_DIR=/opt/spb-digest-bot
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

: "${TG_BOT_TOKEN:?Укажите TG_BOT_TOKEN (токен от @BotFather)}"
: "${TG_CHAT_ID:?Укажите TG_CHAT_ID (ID канала -100... или @username)}"
: "${GEMINI_API_KEY:?Укажите GEMINI_API_KEY (ключ из Google AI Studio)}"
GEMINI_MODELS="${GEMINI_MODELS:-gemini-3.5-flash-lite,gemini-4-hydrogen,gemini-3.1-flash-lite}"

mkdir -p "$APP_DIR"
install -m 755 "$SCRIPT_DIR/digest_bot.py" "$APP_DIR/digest_bot.py"

umask 077
cat > "$APP_DIR/.env" <<EOF
TG_BOT_TOKEN=$TG_BOT_TOKEN
TG_CHAT_ID=$TG_CHAT_ID
GEMINI_API_KEY=$GEMINI_API_KEY
GEMINI_MODELS=$GEMINI_MODELS
EOF
umask 022

install -m 644 "$SCRIPT_DIR/deploy/spb-digest.service" /etc/systemd/system/spb-digest.service
install -m 644 "$SCRIPT_DIR/deploy/spb-digest.timer" /etc/systemd/system/spb-digest.timer

systemctl daemon-reload
systemctl enable --now spb-digest.timer
systemctl list-timers --no-pager spb-digest.timer

echo "==> Готово! Пробный запуск без отправки:"
echo "    python3 $APP_DIR/digest_bot.py --dry-run"
echo "==> Внеочередная публикация прямо сейчас:"
echo "    systemctl start spb-digest.service"
