#!/bin/bash
# Install Arkael Keyboxer di VPS (Debian/Ubuntu, root).
# Jalankan sekali: bash install.sh
set -e
cd /opt 2>/dev/null || cd /
apt-get update -y
apt-get install -y python3 python3-venv git curl
if [ ! -d /opt/keyboxer/.git ]; then
  git clone https://github.com/Arkael-Dev/arkael-keyboxer /opt/keyboxer
fi
cd /opt/keyboxer
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt
if [ ! -f .env ]; then
  cp .env.example .env
  echo ""
  read -p "Token bot Telegram (dari @BotFather): " TOKEN
  read -p "ID Telegram Dev [8575335581]: " ADMIN
  ADMIN=${ADMIN:-8575335581}
  read -p "API Keybox Hub [https://keybox.hzzmonet.io.vn]: " API
  API=${API:-https://keybox.hzzmonet.io.vn}
  sed -i "s|^TELEGRAM_BOT_TOKEN=.*|TELEGRAM_BOT_TOKEN=$TOKEN|" .env
  sed -i "s|^ADMIN_ID=.*|ADMIN_ID=$ADMIN|" .env
  sed -i "s|^KEYBOX_API_URL=.*|KEYBOX_API_URL=$API|" .env
fi
cp keyboxer.service /etc/systemd/system/keyboxer.service
systemctl daemon-reload
systemctl enable keyboxer
systemctl restart keyboxer
sleep 3
systemctl is-active keyboxer
