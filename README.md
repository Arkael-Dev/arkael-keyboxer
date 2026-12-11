# Arkael Keyboxer

Telegram bot for downloading Strong keyboxes for Play Integrity.

Lisensi: GPL-3.0 (lihat `LICENSE`).

Free, no payment. English for users, Indonesian for the Dev.

## Features

- **Download Keybox** — RKP (Strong, recommended) or HW (Hardware OEM) profiles, sent as `.xml` files. Also `/keybox [rkp|hw]` or `/keybox <id>`.
- **Status** — hub status: 🟢 Strong, 🟡 Device, 🔴 Revoked, total, last check. Also `/status`.
- **List** — available keyboxes with status, tap to download. Also `/list`.
- **AI answers** — any question about keyboxes / Play Integrity is answered by Arkael AI (keybox topics only). Private chat + group tags/replies.
- **Groups** — add the bot to a group: `/keybox` and `/status` work there; the bot answers when tagged or replied to. Disable privacy mode in @BotFather (`/setprivacy` → Disable) so it sees group messages without a tag.
- **Dev (Indonesian)** — welcome, menu, and `/stats` in Indonesian; `/users` lists bot users (private & groups).

## Keybox Hub API

The bot uses the public Keybox Hub API (entered manually in `.env`):

| API | Use |
| --- | --- |
| `GET /api/status` | Status + keybox list |
| `GET /api/download?profile=rkp` | Download RKP keybox |
| `GET /api/download?profile=hw` | Download HW keybox |
| `GET /api/download?id=<id>` | Download one keybox by ID |

Source hub: https://keybox.hzzmonet.io.vn/ — upstream repo: https://github.com/hzzmonetvn/keyboxhub-web

## Install on a VPS

```bash
git clone https://github.com/Arkael-Dev/arkael-keyboxer /opt/keyboxer
cd /opt/keyboxer
bash install.sh
```

`install.sh` asks for the Telegram bot token (from @BotFather), the Dev Telegram ID, and the Keybox API URL. Then it enables the `keyboxer` systemd service.

Update:

```bash
cd /opt/keyboxer && git pull && systemctl restart keyboxer && systemctl is-active keyboxer
```

## Configuration

| Variable | Description | Default |
| --- | --- | --- |
| `TELEGRAM_BOT_TOKEN` | Bot token from @BotFather | (required) |
| `ADMIN_ID` | Dev Telegram user ID | `8575335581` |
| `KEYBOX_API_URL` | Keybox Hub API base URL | `https://keybox.hzzmonet.io.vn` |
| `KEYBOX_API_KEY` | Keybox Hub API token (optional) | (empty) |
| `ARKAEL_AI_URL` | Arkael AI endpoint (OpenAI-compatible) | `https://arkaelcliper.us.ci/v1/chat/completions` |
| `ARKAEL_AI_MODEL` | Arkael AI model for answers | `arkael-ai` |
| `ARKAEL_API_KEY` | Arkael AI key (optional, empty = free) | (empty) |

## Notes

- HW keyboxes are only available when the hub has one; otherwise the bot says so and suggests RKP.
- The hub rate-limits downloads; if it is busy the bot asks the user to retry shortly.
- Revoked keyboxes are removed by the hub automatically (checked every hour).
