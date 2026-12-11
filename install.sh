#!/bin/bash
# Install Arkael Keyboxer di VPS (Debian/Ubuntu, root).
# Token bisa diisi langsung sebagai argumen: bash install.sh <TOKEN>
# atau nanti manual: bash set-token.sh
# Tanpa token, install tetap jalan sampai selesai tanpa bertanya.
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
fi
if [ -n "$1" ]; then
  sed -i "s|^TELEGRAM_BOT_TOKEN=.*|TELEGRAM_BOT_TOKEN=$1|" .env
fi
cp keyboxer.service /etc/systemd/system/keyboxer.service
systemctl daemon-reload
systemctl enable keyboxer
TOKEN=$(grep "^TELEGRAM_BOT_TOKEN=" .env | cut -d= -f2-)
if [ -n "$TOKEN" ]; then
  systemctl restart keyboxer
  sleep 3
  systemctl is-active keyboxer
else
  echo ""
  echo "Token bot belum diisi. Masukkan manual:"
  echo "  cd /opt/keyboxer && bash set-token.sh"
  echo "Lalu cek: systemctl is-active keyboxer"
fi
