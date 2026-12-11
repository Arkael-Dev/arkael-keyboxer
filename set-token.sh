#!/bin/bash
# Isi token bot Telegram secara manual.
# Jalankan di sesi SSH interaktif (bukan lewat ssh "..." satu baris):
#   ssh -p 8023 root@45.198.11.155
#   cd /opt/keyboxer && bash set-token.sh
# Tempel token dari @BotFather saat diminta, lalu Enter.
set -e
cd "$(dirname "$0")"
if [ ! -f .env ]; then
  cp .env.example .env
fi
echo ""
read -p "Token bot Telegram (dari @BotFather): " TOKEN
if [ -z "$TOKEN" ]; then
  echo "Token kosong, dibatalkan."
  exit 1
fi
sed -i "s|^TELEGRAM_BOT_TOKEN=.*|TELEGRAM_BOT_TOKEN=$TOKEN|" .env
systemctl restart keyboxer
sleep 3
systemctl is-active keyboxer
