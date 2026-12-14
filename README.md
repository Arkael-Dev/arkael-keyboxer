# Arkael Keyboxer

Telegram bot for downloading Strong keyboxes for Play Integrity.

Lisensi: GPL-3.0 (lihat `LICENSE`).

Free, no payment. English for users, Indonesian for the Dev.

## Features

- **Download Keybox** — RKP (Strong, recommended) or HW (Hardware OEM) profiles, sent as `.xml` files. Also `/keybox [rkp|hw]` or `/keybox <id>`. **Limit: 3 downloads per user per day** (private + groups combined, reset 00:00 WIB; Dev unlimited, configurable with `MAX_DL_PER_DAY`).
- **Check Keybox** — send your `keybox.xml` (menu or `/check`) and the bot checks it against Google's latest revocation data: 🟢 STRONG, 🟡 DEVICE, or 🔴 REVOKED. A valid keybox is added to the hub (same as uploading on the site); a revoked one is rejected.
- **Status** — hub status: 🟢 Strong, 🟡 Device, 🔴 Revoked, total, last check. Also `/status`.
- **List** — available keyboxes with status, tap to download. Also `/list`.
- **Auto PIF** — `/pif` (or menu) auto-finds a usable Pixel model from Google's active Beta builds (newest first, Canary skipped) and sends `pif.prop` + `pif.json`. Send a `pif.prop` / `pif.json` file (or paste its contents) to decode it and get both formats back.
- **AI answers** — any question about keyboxes / Play Integrity is answered by Arkael AI (keybox topics only). Private chat + group tags/replies.
- **Groups** — add the bot to a group: `/keybox` and `/status` work there; the bot answers when tagged or replied to. Disable privacy mode in @BotFather (`/setprivacy` → Disable) so it sees group messages without a tag.
- **Dev (Indonesian)** — welcome, menu, and `/stats` in Indonesian; `/users` lists bot users (private & groups).
- **Command menu** — the bot registers its `/` command list on startup (English by default, Indonesian in the Dev's private chat).
- **Auto-delete** — every bot message deletes itself after 5 minutes (configurable with `AUTO_DELETE_MINUTES`, `0` = off), so chats don't fill up. Editing a menu restarts its 5-minute timer.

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

`install.sh` asks for nothing — it finishes on its own. Enter the bot token
manually afterwards, in an interactive SSH session:

```bash
ssh -p 8023 root@45.198.11.155
cd /opt/keyboxer && bash set-token.sh
```

Paste the token from @BotFather when asked, then Enter. Or pass the token
directly to the installer: `bash install.sh <TOKEN>`.

Update:

```bash
cd /opt/keyboxer && git pull && systemctl restart keyboxer && systemctl is-active keyboxer
```

## Configuration

| Variable | Description | Default |
| --- | --- | --- |
| `TELEGRAM_BOT_TOKEN` | Bot token from @BotFather | (required) |
| `ADMIN_ID` | Dev Telegram user ID | `8575335581` |
| `MAX_DL_PER_DAY` | Download limit per user per day (private + groups) | `3` |
| `AUTO_DELETE_MINUTES` | Bot messages delete themselves after this many minutes (`0` = off) | `5` |
| `KEYBOX_API_URL` | Keybox Hub API base URL | `https://keybox.hzzmonet.io.vn` |
| `KEYBOX_API_KEY` | Keybox Hub API token (optional) | (empty) |
| `ARKAEL_AI_URL` | Arkael AI endpoint (OpenAI-compatible) | `https://arkaelcliper.us.ci/v1/chat/completions` |
| `ARKAEL_AI_MODEL` | Arkael AI model for answers | `arkael-ai` |
| `ARKAEL_API_KEY` | Arkael AI key (optional, empty = free) | (empty) |

## Notes

- HW keyboxes are only available when the hub has one; otherwise the bot says so and suggests RKP.
- The hub rate-limits downloads; if it is busy the bot asks the user to retry shortly.
- Revoked keyboxes are removed by the hub automatically (checked every hour).
