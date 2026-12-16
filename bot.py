#!/usr/bin/env python3
"""Arkael Keyboxer — Telegram bot for downloading Strong keyboxes.

Free bot: download Strong keyboxes (RKP / HW) from Keybox Hub,
check hub status (Strong / Revoked), and answer keybox questions
with Arkael AI. English for users, Indonesian for the Dev.
Groups supported (tag or reply to talk to the bot).
"""

import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
import contextlib
import contextvars
import io
import json
import logging
import os
import re
import secrets
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from telegram import (
    Bot,
    BotCommand,
    BotCommandScopeChat,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Update,
)
from telegram.constants import ChatAction
from telegram.error import BadRequest, Forbidden, RetryAfter
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

BASE_DIR = Path(__file__).resolve().parent
DATA_FILE = BASE_DIR / "data" / "usage.json"
WIB = timezone(timedelta(hours=7))

UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
try:
    ADMIN_ID = int(os.environ.get("ADMIN_ID", "8575335581"))
except ValueError:
    ADMIN_ID = 8575335581

# Keybox Hub API — entered manually in .env (KEYBOX_API_URL).
KEYBOX_API_URL = os.environ.get(
    "KEYBOX_API_URL", "https://keybox.hzzmonet.io.vn"
).strip().rstrip("/")
KEYBOX_API_KEY = os.environ.get("KEYBOX_API_KEY", "").strip()

# Arkael AI for keybox-only answers (OpenAI-compatible, free without a key).
ARKAEL_AI_URL = os.environ.get(
    "ARKAEL_AI_URL", "https://arkaelcliper.us.ci/v1/chat/completions"
).strip()
ARKAEL_AI_MODEL = os.environ.get("ARKAEL_AI_MODEL", "arkael-ai").strip()
ARKAEL_API_KEY = os.environ.get("ARKAEL_API_KEY", "").strip()
AI_MAX_TOKENS = int(os.environ.get("AI_MAX_TOKENS", "300"))
AI_TIMEOUT = int(os.environ.get("AI_TIMEOUT", "30"))

MAX_LIST = 8
MAX_DOWNLOADS_PER_DAY = int(os.environ.get("MAX_DL_PER_DAY", "3"))

# Bot TIDAK menghapus pesan (perintah Dev 15 Des 2026). Auto-delete dimatikan
# total, env lama di VPS diabaikan supaya pesan tidak hilang lagi.
AUTO_DELETE_MINUTES = 0
AUTO_DELETE_SECONDS = 0

# ---------------------------------------------------------------- hapus otomatis pesan bot
_DELETE_TASKS: dict[tuple[int, int], tuple[object, asyncio.Task]] = {}
_NO_AUTODELETE = contextvars.ContextVar("no_autodelete", default=False)


async def _delete_message_later(bot, chat_id, message_id, delay, token):
    try:
        await asyncio.sleep(delay)
        await bot.delete_message(chat_id=chat_id, message_id=message_id)
    except asyncio.CancelledError:
        raise
    except Exception:
        pass
    finally:
        cur = _DELETE_TASKS.get((chat_id, message_id))
        if cur is not None and cur[0] is token:
            _DELETE_TASKS.pop((chat_id, message_id), None)


def _schedule_delete(bot, chat_id, message_id, delay=AUTO_DELETE_SECONDS):
    """Jadwalkan hapus pesan bot (timer diperbarui tiap pesan diedit)."""
    if delay <= 0 or not chat_id or not message_id:
        return
    old = _DELETE_TASKS.pop((chat_id, message_id), None)
    if old is not None:
        old[1].cancel()
    token = object()
    task = asyncio.create_task(
        _delete_message_later(bot, chat_id, message_id, delay, token)
    )
    _DELETE_TASKS[(chat_id, message_id)] = (token, task)


@contextlib.contextmanager
def _keep_message():
    """Kirim pesan tanpa hapus otomatis (untuk pesan penting)."""
    token = _NO_AUTODELETE.set(True)
    try:
        yield
    finally:
        _NO_AUTODELETE.reset(token)


def _wrap_send(orig):
    async def wrapped(self, *args, **kwargs):
        msg = await orig(self, *args, **kwargs)
        if not _NO_AUTODELETE.get():
            chat_id = getattr(msg, "chat_id", None)
            message_id = getattr(msg, "message_id", None)
            if chat_id and message_id:
                _schedule_delete(self, chat_id, message_id)
        return msg
    wrapped._arkael_autodelete = True
    return wrapped


def _wrap_edit(orig):
    async def wrapped(self, *args, **kwargs):
        result = await orig(self, *args, **kwargs)
        if not _NO_AUTODELETE.get():
            if hasattr(result, "message_id"):
                _schedule_delete(self, result.chat_id, result.message_id)
            elif result is True:
                chat_id = kwargs.get("chat_id")
                message_id = kwargs.get("message_id")
                if chat_id and message_id:
                    _schedule_delete(self, chat_id, message_id)
        return result
    wrapped._arkael_autodelete = True
    return wrapped


def _install_autodelete(app) -> None:
    """Bungkus method kirim/edit di level class Bot agar pesannya terhapus otomatis.

    PTB melarang setattr di instance Bot (TelegramObject.__setattr__),
    jadi patch dilakukan di class telegram.Bot. Semua pesan bot (balasan,
    file, menu yang diedit) ikut jadwal hapus; tiap edit memperbarui
    timer 5 menit dari edit terakhir.
    """
    if AUTO_DELETE_SECONDS <= 0:
        return
    for name in ("send_message", "send_photo", "send_document", "send_video", "send_audio"):
        orig = getattr(Bot, name, None)
        if orig is not None and not getattr(orig, "_arkael_autodelete", False):
            setattr(Bot, name, _wrap_send(orig))
    for name in ("edit_message_text", "edit_message_caption"):
        orig = getattr(Bot, name, None)
        if orig is not None and not getattr(orig, "_arkael_autodelete", False):
            setattr(Bot, name, _wrap_edit(orig))


async def _error_handler(update, context) -> None:
    """Abaikan error karena pesan sudah terhapus otomatis (bukan bug)."""
    err = context.error
    if isinstance(err, BadRequest):
        text = str(err).lower()
        if ("not found" in text or "message to edit" in text
                or "message to delete" in text or "can't be deleted" in text):
            log.info("pesan sudah terhapus otomatis, abaikan: %s", err)
            return
    log.exception("Error di handler: %s", err)

HELP_TEXT_EN = (
    "Send /keybox to download a Strong keybox, or use the menu below.\n\n"
    "- /keybox [rkp|hw] — download a keybox (default: RKP Strong)\n"
    "- /check — check your keybox.xml (Strong / Revoked)\n"
    "- /status — check hub status (Strong / Revoked)\n"
    "- /list — list available keyboxes\n"
    "- /pif — auto-find a usable Pixel model, send pif.prop + pif.json\n"
    "- /module — download the suggested Arkael Integrity Fix module\n"
    "- Send pif.prop / pif.json — decode + convert it\n"
    "- /help — this help\n\n"
    "Recommended: use the Arkael Integrity Fix module, run its Action, "
    "no reboot needed. Change fingerprint anytime with /pif here, then "
    "import the file from the module WebUI.\n"
    "Free, no payment. Keyboxes are checked every hour; "
    "revoked ones are removed automatically."
)

HELP_TEXT_ID = (
    "Kirim /keybox untuk download keybox Strong, atau pakai menu di bawah.\n\n"
    "- /keybox [rkp|hw] — download keybox (default: RKP Strong)\n"
    "- /check — cek keybox.xml kamu (Strong / Revoked)\n"
    "- /status — cek status hub (Strong / Revoked)\n"
    "- /list — daftar keybox yang tersedia\n"
    "- /pif — cari otomatis model Pixel yang bisa dipakai, kirim pif.prop + pif.json\n"
    "- /module — download modul saran Arkael Integrity Fix\n"
    "- Kirim pif.prop / pif.json — decode + ubah formatnya\n"
    "- /help — bantuan ini\n\n"
    "Saran: pakai modul Arkael Integrity Fix, jalankan Aksi-nya, "
    "tidak usah reboot. Ganti fingerprint kapan saja pakai /pif di bot ini, "
    "lalu import file-nya dari WebUI modul.\n"
    "Gratis, tanpa bayar. Keybox dicek tiap jam; "
    "yang revoked dihapus otomatis."
)

DEV_HELP_EXTRA = (
    "\n\nPerintah Dev:\n"
    "/stats — status bot\n"
    "/users — daftar pengguna (privat & grup)\n"
    "/broadcast <teks> — siaran ke semua user privat (atau reply pesan "
    "yang mau disiarkan dengan /broadcast)"
)

logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=logging.INFO,
)
log = logging.getLogger("arkael-keyboxer")


# ---------------------------------------------------------------- data (statistik)
def _today() -> str:
    return datetime.now(WIB).strftime("%Y-%m-%d")


def _fresh_data() -> dict:
    return {
        "date": _today(),
        "downloads_today": 0,
        "downloads_all": 0,
        "pif_today": 0,
        "pif_all": 0,
        "pif_models": {},
        "dl_users": {},
        "profiles": {},
        "groups": {},
    }


def _load_data() -> dict:
    try:
        data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return _fresh_data()
    except Exception:
        return _fresh_data()
    base = _fresh_data()
    base.update(data)
    if base.get("date") != _today():
        base["date"] = _today()
        base["downloads_today"] = 0
        base["pif_today"] = 0
        base["dl_users"] = {}
    if not isinstance(base.get("dl_users"), dict):
        base["dl_users"] = {}
    if not isinstance(base.get("pif_models"), dict):
        base["pif_models"] = {}
    if not isinstance(base.get("profiles"), dict):
        base["profiles"] = {}
    if not isinstance(base.get("groups"), dict):
        base["groups"] = {}
    return base


def _save_data() -> None:
    DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
    DATA_FILE.write_text(json.dumps(_DATA), encoding="utf-8")


def _refresh_data() -> None:
    global _DATA
    if _DATA.get("date") != _today():
        _DATA = _load_data()


_DATA = _load_data()


def _is_dev(user_id: int) -> bool:
    return ADMIN_ID != 0 and user_id == ADMIN_ID


def _track_user(user, chat=None) -> None:
    if user is None:
        return
    _refresh_data()
    key = str(user.id)
    prof = _DATA["profiles"].get(key) or {}
    prof["name"] = (getattr(user, "first_name", "") or "")[:64]
    prof["username"] = (getattr(user, "username", "") or "")[:64]
    prof["last"] = _today()
    if chat is not None:
        if chat.type == "private":
            prof["private"] = True
        else:
            groups = prof.get("groups") or []
            if chat.id not in groups:
                groups.append(chat.id)
            prof["groups"] = groups
            title = (getattr(chat, "title", "") or "")[:64]
            if title:
                _DATA["groups"][str(chat.id)] = {"title": title, "last": _today()}
    _DATA["profiles"][key] = prof
    _save_data()


def _record_download(user_id: int) -> None:
    _refresh_data()
    _DATA["downloads_today"] += 1
    _DATA["downloads_all"] += 1
    dl = _DATA.get("dl_users") or {}
    dl[str(user_id)] = dl.get(str(user_id), 0) + 1
    _DATA["dl_users"] = dl
    _save_data()


def _record_pif_download(fields: dict) -> None:
    """Hitung file pif yang di-download dari bot (hari ini + total + per model)."""
    _refresh_data()
    _DATA["pif_today"] = _DATA.get("pif_today", 0) + 1
    _DATA["pif_all"] = _DATA.get("pif_all", 0) + 1
    models = _DATA.get("pif_models") or {}
    key = fields.get("MODEL") or fields.get("DEVICE") or "?"
    models[key] = models.get(key, 0) + 1
    _DATA["pif_models"] = models
    _save_data()


def _downloads_left(user_id: int) -> int:
    """Sisa download hari ini untuk user (Dev: unlimited)."""
    if _is_dev(user_id):
        return 10 ** 9
    _refresh_data()
    used = (_DATA.get("dl_users") or {}).get(str(user_id), 0)
    return max(0, MAX_DOWNLOADS_PER_DAY - used)


# ---------------------------------------------------------------- Keybox Hub API
def _api_request(path: str, method: str = "GET") -> tuple[int, bytes]:
    """GET/POST ke Keybox Hub. Kembalikan (kode HTTP, isi). 0 = gagal jaringan."""
    url = KEYBOX_API_URL + path
    headers = {"User-Agent": UA}
    if KEYBOX_API_KEY:
        headers["Authorization"] = f"Bearer {KEYBOX_API_KEY}"
    req = urllib.request.Request(url, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        try:
            return e.code, e.read()
        except Exception:
            return e.code, b""
    except Exception:
        log.exception("Keybox API gagal: %s", path)
        return 0, b""


def _api_status() -> dict | None:
    code, body = _api_request("/api/status")
    if code == 503:
        return {"_maintenance": True}
    if code != 200:
        return None
    try:
        data = json.loads(body.decode("utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _api_download(profile: str | None = None, kb_id: int | None = None) -> tuple[int, bytes]:
    if kb_id:
        path = f"/api/download?id={kb_id}"
    elif profile:
        path = f"/api/download?profile={profile}"
    else:
        path = "/api/download"
    return _api_request(path)


def _post_multipart(path: str, filename: str, data: bytes) -> tuple[int, bytes]:
    """POST multipart file ke Keybox Hub (cek keybox via /api/upload)."""
    boundary = "----arkaelkeyboxer" + secrets.token_hex(8)
    head = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="files"; filename="{filename}"\r\n'
        f"Content-Type: application/octet-stream\r\n\r\n"
    ).encode("utf-8")
    tail = f"\r\n--{boundary}--\r\n".encode("utf-8")
    headers = {
        "User-Agent": UA,
        "Content-Type": f"multipart/form-data; boundary={boundary}",
    }
    if KEYBOX_API_KEY:
        headers["Authorization"] = f"Bearer {KEYBOX_API_KEY}"
    req = urllib.request.Request(
        KEYBOX_API_URL + path, data=head + data + tail, headers=headers, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        try:
            return e.code, e.read()
        except Exception:
            return e.code, b""
    except Exception:
        log.exception("Keybox API gagal: %s", path)
        return 0, b""


def _api_check_keybox(filename: str, data: bytes) -> dict | None:
    """Cek keybox.xml ke hub. Kembalikan dict hasil (+ _http) atau None (gagal jaringan)."""
    code, body = _post_multipart("/api/upload", filename, data)
    if code == 0:
        return None
    try:
        result = json.loads(body.decode("utf-8"))
        result = result if isinstance(result, dict) else {}
    except Exception:
        result = {}
    result["_http"] = code
    return result


def _check_text(result: dict | None, dev: bool) -> str:
    if result is None:
        if dev:
            return "Keybox Hub — OFFLINE 🔴\n\nAPI tidak bisa dihubungi. Coba lagi nanti."
        return "Keybox Hub — OFFLINE 🔴\n\nThe API is unreachable. Please try again later."
    code = result.get("_http", 0)
    if code == 429:
        if dev:
            return "Hub sedang sibuk (rate limit). Coba lagi sebentar lagi."
        return "The hub is busy (rate limit). Please try again in a bit."
    if code == 503:
        if dev:
            return "Hub tidak bisa memverifikasi saat ini. Coba lagi nanti."
        return "The hub cannot verify right now. Please try again later."
    status = str(result.get("status") or "").lower()
    if not status:
        err = result.get("error") or result.get("message") or "unknown error"
        if dev:
            return f"Bukan file keybox yang valid: {err}"
        return f"Not a valid keybox file: {err}"
    emoji = _status_emoji(status)
    label = {"strong": "STRONG", "device": "DEVICE", "banned": "REVOKED"}.get(
        status, status.upper()
    )
    did = str(result.get("deviceId") or "?")
    algo = str(result.get("algorithm") or "?").upper()
    if dev:
        lines = [f"{emoji} {label}", f"Device ID: {did}", f"Algoritma: {algo}"]
        if status == "banned":
            lines.append("Keybox ini sudah dicabut (revoked) oleh Google.")
        elif result.get("skipped"):
            lines.append("Keybox ini sudah ada di hub.")
        elif result.get("isNew"):
            lines.append("Keybox valid dan sudah ditambahkan ke hub.")
        else:
            lines.append("Keybox valid.")
        return "\n".join(lines)
    lines = [f"{emoji} {label}", f"Device ID: {did}", f"Algorithm: {algo}"]
    if status == "banned":
        lines.append("This keybox was revoked by Google.")
    elif result.get("skipped"):
        lines.append("This keybox is already in the hub.")
    elif result.get("isNew"):
        lines.append("Valid keybox — it has been added to the hub.")
    else:
        lines.append("Valid keybox.")
    return "\n".join(lines)


# Pengguna yang menekan menu Cek Keybox (berlaku 10 menit).
_CHECK_ARMED: dict[tuple[int, int], float] = {}
CHECK_ARM_SECONDS = 600


def _arm_check(chat_id: int, user_id: int) -> None:
    _CHECK_ARMED[(chat_id, user_id)] = time.time()


def _check_armed(chat_id: int, user_id: int) -> bool:
    ts = _CHECK_ARMED.get((chat_id, user_id))
    if ts is None:
        return False
    if time.time() - ts > CHECK_ARM_SECONDS:
        _CHECK_ARMED.pop((chat_id, user_id), None)
        return False
    return True



# ---------------------------------------------------------------- PIF (pif.prop / pif.json)
# Model Pixel terbaru di atas. Bot mencari otomatis dari atas: model pertama
# yang punya build Beta aktif (bukan Canary) di Google = model yang bisa dipakai.
PIXEL_MODELS = [
    ("Pixel 11 Pro XL", "kodiak", 37),
    ("Pixel 11 Pro", "grizzly", 37),
    ("Pixel 11", "cubs", 37),
    ("Pixel 11 Pro Fold", "yogi", 37),
    ("Pixel 10 Pro XL", "mustang", 36),
    ("Pixel 10 Pro", "blazer", 36),
    ("Pixel 10", "frankel", 36),
    ("Pixel 10 Pro Fold", "rango", 36),
    ("Pixel 10a", "stallion", 36),
    ("Pixel 9 Pro XL", "komodo", 34),
    ("Pixel 9 Pro", "caiman", 34),
    ("Pixel 9", "tokay", 34),
    ("Pixel 9 Pro Fold", "comet", 34),
    ("Pixel 9a", "tegu", 35),
    ("Pixel 8 Pro", "husky", 34),
    ("Pixel 8", "shiba", 34),
    ("Pixel 8a", "akita", 34),
    ("Pixel 7 Pro", "cheetah", 33),
    ("Pixel 7", "panther", 33),
    ("Pixel 7a", "lynx", 33),
    ("Pixel Fold", "felix", 33),
    ("Pixel Tablet", "tangorpro", 33),
    ("Pixel 6 Pro", "raven", 31),
    ("Pixel 6", "oriole", 31),
    ("Pixel 6a", "bluejay", 32),
]
_MODEL_BY_DEVICE = {d: (n, d, sdk) for n, d, sdk in PIXEL_MODELS}
PIF_BUILD_FIELDS = [
    "MANUFACTURER", "MODEL", "FINGERPRINT", "BRAND", "PRODUCT", "DEVICE",
    "RELEASE", "ID", "INCREMENTAL", "TYPE", "TAGS", "SECURITY_PATCH",
    "DEVICE_INITIAL_SDK_INT",
]
# Advanced Settings persis contoh format yang terbukti dipakai user.
PIF_ADVANCED = [
    ("spoofSignature", "0"), ("spoofBuild", "1"), ("spoofProps", "1"),
    ("spoofProvider", "0"), ("spoofVendingSdk", "0"),
    ("spoofVendingFinger", "0"), ("verboseLogs", "3"),
]
_FINGERPRINT_RE = re.compile(
    r"^(?P<brand>[^/]+)/(?P<product>[^/]+)/(?P<device>[^:]+):"
    r"(?P<release>[^/]+)/(?P<id>[^/]+)/(?P<incremental>[^:]+):"
    r"(?P<type>[^/]+)/(?P<tags>.+)$"
)


def _pif_patch_of(build_id: str) -> str:
    """DP11.261109.008.A1 -> 2026-11-05 (patch Pixel selalu tanggal 05)."""
    m = re.search(r"\.(\d{2})(\d{2})\d{2}\.", build_id or "")
    return f"20{m.group(1)}-{m.group(2)}-05" if m else ""


def _pif_normalize(fields: dict) -> dict:
    """Lengkapi + validasi field PIF dari fingerprint/model. ValueError bila rusak."""
    f = {str(k).strip(): str(v).strip() for k, v in fields.items()
         if v is not None and str(v).strip() != ""}
    # true/false lama -> 1/0
    for k, _ in PIF_ADVANCED:
        if k in f:
            f[k] = {"true": "1", "false": "0"}.get(f[k].lower(), f[k])
    fp = f.get("FINGERPRINT") or f.get("ro.build.fingerprint", "")
    m = _FINGERPRINT_RE.match(fp)
    if not m:
        raise ValueError("FINGERPRINT tidak ketemu / formatnya rusak")
    f["FINGERPRINT"] = fp
    f.setdefault("BRAND", m.group("brand"))
    f.setdefault("PRODUCT", m.group("product"))
    f.setdefault("DEVICE", m.group("device"))
    f.setdefault("RELEASE", m.group("release"))
    f.setdefault("ID", m.group("id"))
    f.setdefault("INCREMENTAL", m.group("incremental"))
    f.setdefault("TYPE", m.group("type"))
    f.setdefault("TAGS", m.group("tags"))
    model = _MODEL_BY_DEVICE.get(f["DEVICE"])
    if model:
        f.setdefault("MODEL", model[0])
        f.setdefault("DEVICE_INITIAL_SDK_INT", str(model[2]))
    f.setdefault("MANUFACTURER", "Google")
    if not f.get("SECURITY_PATCH"):
        f["SECURITY_PATCH"] = _pif_patch_of(f["ID"])
    for k, v in PIF_ADVANCED:
        f.setdefault(k, v)
    missing = [k for k in PIF_BUILD_FIELDS if not f.get(k)]
    if missing:
        raise ValueError("field kurang: " + ", ".join(missing))
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", f["SECURITY_PATCH"]):
        raise ValueError("SECURITY_PATCH rusak: " + f["SECURITY_PATCH"])
    return f


def _decode_pif(text: str) -> tuple[str, dict]:
    """Decode isi pif.prop atau pif.json. Kembalikan (jenis, field lengkap)."""
    t = (text or "").strip().lstrip("\ufeff")
    if not t:
        raise ValueError("file kosong")
    if t.startswith("{"):
        try:
            data = json.loads(t)
        except Exception:
            raise ValueError("pif.json tidak valid (JSON rusak)")
        if not isinstance(data, dict):
            raise ValueError("pif.json tidak valid (bukan object)")
        fields = {}
        for k, v in data.items():
            if isinstance(v, bool):
                v = "1" if v else "0"
            fields[str(k)] = v
        return "pif.json", _pif_normalize(fields)
    fields = {}
    for line in t.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        fields[k.strip()] = v.strip()
    if not fields:
        raise ValueError("bukan pif.prop / pif.json")
    return "pif.prop", _pif_normalize(fields)


def _build_pif_prop(f: dict) -> str:
    """pif.prop format persis contoh user (Build Fields + System Properties + Advanced)."""
    lines = ["# Build Fields"]
    lines += [f"{k}={f[k]}" for k in PIF_BUILD_FIELDS]
    lines += [
        "", "# System Properties",
        f"ro.build.fingerprint={f['FINGERPRINT']}",
        f"ro.build.id={f['ID']}",
        f"ro.product.device={f['DEVICE']}",
        f"ro.product.name={f['PRODUCT']}",
        f"ro.build.version.security_patch={f['SECURITY_PATCH']}",
        "ro.board.first_api_level=32",
        f"ro.product.first_api_level={f['DEVICE_INITIAL_SDK_INT']}",
        "", "# Advanced Settings",
    ]
    lines += [f"{k}={f[k]}" for k, _ in PIF_ADVANCED]
    return "\n".join(lines) + "\n"


def _build_pif_json(f: dict) -> str:
    data = {k: f[k] for k in PIF_BUILD_FIELDS}
    data.update({k: f[k] for k, _ in PIF_ADVANCED})
    return json.dumps(data, indent=2) + "\n"


PROVEN_FILE = BASE_DIR / "data" / "proven.json"
_PROVEN_BUILTIN = {("kodiak", "DP11.261109.008.A1"),
                   ("cubs", "DP11.261109.008.A1"),
                   ("grizzly", "DP11.261109.008.A1")}


def _load_proven() -> set:
    """(device, build ID) yang sudah terbukti Strong, dari file + bawaan."""
    proven = set(_PROVEN_BUILTIN)
    try:
        data = json.loads(PROVEN_FILE.read_text())
        for item in data:
            proven.add((str(item[0]), str(item[1])))
    except Exception:
        pass
    return proven


def _mark_proven(fields: dict) -> None:
    """Simpan device+build ini sebagai terbukti Strong (Dev saja yang memanggil)."""
    proven = _load_proven()
    proven.add((fields["DEVICE"], fields["ID"]))
    PROVEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    PROVEN_FILE.write_text(json.dumps(sorted(proven)))


def _unmark_proven(device: str, build_id: str) -> None:
    proven = _load_proven()
    proven.discard((device, build_id))
    PROVEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    PROVEN_FILE.write_text(json.dumps(sorted(proven)))


def _pif_status(f: dict, dev: bool) -> str:
    """Status pakai/Strong. Yang terbukti di HP Dev jadi hijau; model lain
    Beta-nya aktif dari Google tapi Strong-nya belum terbukti (tetap butuh
    keybox Strong + tes di HP), jadi jangan diklaim Strong."""
    if (f.get("DEVICE"), f.get("ID")) in _load_proven():
        return ("🟢 Bisa dipakai — Terbukti Strong" if dev
                else "🟢 Usable — Proven Strong")
    return ("🟡 Bisa dipakai — Beta aktif, Strong BELUM terbukti" if dev
            else "🟡 Usable — Active Beta, Strong NOT proven yet")


def _pif_summary(f: dict, dev: bool, source: str) -> str:
    if dev:
        return (
            f"{source}\n\n"
            f"Model: {f['MODEL']} ({f['DEVICE']})\n"
            f"Fingerprint: {f['FINGERPRINT']}\n"
            f"Build: {f['ID']} / {f['INCREMENTAL']}\n"
            f"Android: {f['RELEASE']} | Patch: {f['SECURITY_PATCH']} | "
            f"SDK awal: {f['DEVICE_INITIAL_SDK_INT']}\n"
            f"Status: {_pif_status(f, dev)}"
        )
    return (
        f"{source}\n\n"
        f"Model: {f['MODEL']} ({f['DEVICE']})\n"
        f"Fingerprint: {f['FINGERPRINT']}\n"
        f"Build: {f['ID']} / {f['INCREMENTAL']}\n"
        f"Android: {f['RELEASE']} | Patch: {f['SECURITY_PATCH']} | "
        f"Initial SDK: {f['DEVICE_INITIAL_SDK_INT']}"
    )


def _http_get_text(url: str, referer: str | None = None) -> str:
    headers = {"User-Agent": UA}
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode("utf-8", "replace")


_BUILD_RE = re.compile(
    r'"buildId":\s*"(\d+)",\s*"releaseCandidateName":\s*"([^"]+)"'
    r'.*?"previewMetadata":\s*\{\s*"id":\s*"[^"]*",'
    r'\s*"releaseTrackName":\s*"([^"]*)",'
    r'\s*"releaseTrackVersionName":\s*"([^"]*)",'
    r'\s*"active":\s*(true|false),\s*"canary":\s*(true|false)',
    re.DOTALL,
)


def _pick_latest_beta(builds_json: str) -> dict | None:
    """Build Beta aktif bukan Canary dengan buildId terbesar."""
    best, best_id = None, -1
    for m in _BUILD_RE.finditer(builds_json or ""):
        if m.group(5) != "true" or m.group(6) == "true":
            continue
        bid = int(m.group(1))
        if bid <= best_id:
            continue
        rel = re.search(r"Android\s+(\d+)", m.group(3))
        patch = _pif_patch_of(m.group(2))
        if not rel or not patch:
            continue
        best_id = bid
        best = {"ID": m.group(2), "INCREMENTAL": m.group(1),
                "RELEASE": rel.group(1), "SECURITY_PATCH": patch,
                "TRACK": (m.group(3) + " " + m.group(4)).strip()}
    return best


def _flash_key() -> str:
    flash = _http_get_text("https://flash.android.com")
    km = re.search(r"<body data-client-config=[^;]*;([^&]+)&", flash)
    if not km:
        raise RuntimeError("kunci Flash Tool tidak ketemu di flash.android.com")
    return km.group(1)


def _pif_for_model(name: str, device: str, sdk: int, key: str):
    """(field PIF, track) untuk satu model, None bila tidak ada Beta aktif."""
    body = _http_get_text(
        "https://content-flashstation-pa.googleapis.com/v1/builds"
        f"?product={device}_beta&key={key}",
        referer="https://flash.android.com")
    build = _pick_latest_beta(body)
    if not build:
        return None
    product = device + "_beta"
    fields = _pif_normalize({
        "MANUFACTURER": "Google", "MODEL": name, "BRAND": "google",
        "PRODUCT": product, "DEVICE": device,
        "FINGERPRINT": (
            f"google/{product}/{device}:{build['RELEASE']}/"
            f"{build['ID']}/{build['INCREMENTAL']}:user/release-keys"),
        "RELEASE": build["RELEASE"], "ID": build["ID"],
        "INCREMENTAL": build["INCREMENTAL"], "TYPE": "user",
        "TAGS": "release-keys", "SECURITY_PATCH": build["SECURITY_PATCH"],
        "DEVICE_INITIAL_SDK_INT": str(sdk),
    })
    return fields, build["TRACK"]


def _find_usable_pif(preferred: str = "") -> tuple[dict, str]:
    """Cari otomatis model Pixel yang bisa dipakai dari Google.

    Tanpa pilihan: coba model terbaru ke bawah, yang pertama punya build
    Beta aktif dipakai. Dengan pilihan (device/nama): hanya model itu.
    Kembalikan (field PIF lengkap, nama track). RuntimeError bila gagal.
    """
    pref = (preferred or "").strip().lower()
    models = PIXEL_MODELS
    if pref:
        models = [m for m in PIXEL_MODELS
                  if pref == m[1] or pref in m[0].lower()]
        if not models:
            raise RuntimeError("model tidak dikenal: " + preferred)
    key = _flash_key()
    errors = []
    for name, device, sdk in models:
        try:
            got = _pif_for_model(name, device, sdk, key)
        except Exception as e:
            errors.append(f"{device}: {e}")
            continue
        if got:
            return got
        errors.append(f"{device}: tidak ada Beta aktif")
    raise RuntimeError("tidak ada model yang bisa dipakai (" + "; ".join(errors[:4]) + ")")


_PIF_CACHE: dict = {"ts": 0.0, "items": []}
PIF_CACHE_SECONDS = 3600


def _find_all_usable_pif() -> list:
    """Semua model yang bisa dipakai, dicari otomatis paralel dari Google.

    Hasil di-cache 1 jam supaya menu cepat. Urutan terbaru di atas.
    Kembalikan list (field PIF, track).
    """
    now = time.time()
    if _PIF_CACHE["items"] and now - _PIF_CACHE["ts"] < PIF_CACHE_SECONDS:
        return _PIF_CACHE["items"]
    key = _flash_key()

    def one(model):
        try:
            return _pif_for_model(model[0], model[1], model[2], key)
        except Exception:
            log.exception("Cek model %s gagal", model[1])
            return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        items = [r for r in pool.map(one, PIXEL_MODELS) if r]
    if not items:
        raise RuntimeError("tidak ada model yang bisa dipakai")
    _PIF_CACHE["ts"] = now
    _PIF_CACHE["items"] = items
    return items


async def _pif_list_payload(dev: bool):
    """Teks + tombol daftar semua model yang bisa dipakai."""
    items = await asyncio.to_thread(_find_all_usable_pif)
    lines = [f"{i}. {f['MODEL']} — {_pif_status(f, dev)}"
             for i, (f, _t) in enumerate(items, 1)]
    if dev:
        text = (f"{len(items)} model Pixel bisa dipakai (dicari otomatis "
                "dari Google):\n" + "\n".join(lines)
                + "\n\nPilih model di tombol bawah, atau Otomatis untuk yang terbaru:")
    else:
        text = (f"{len(items)} Pixel models are usable (auto-found from "
                "Google):\n" + "\n".join(lines)
                + "\n\nPick a model below, or Auto for the newest:")
    rows = [[InlineKeyboardButton(
        f"Otomatis: {items[0][0]['MODEL']}" if dev else f"Auto: {items[0][0]['MODEL']}",
        callback_data="pifpick:auto")]]
    row = []
    for fields, _track in items:
        row.append(InlineKeyboardButton(
            fields["MODEL"], callback_data=f"pifpick:{fields['DEVICE']}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    return text, InlineKeyboardMarkup(rows)


async def _send_pif_files(msg, fields: dict, dev: bool, source: str) -> None:
    _record_pif_download(fields)
    await msg.reply_text(_pif_summary(fields, dev, source))
    await msg.reply_document(
        document=io.BytesIO(_build_pif_prop(fields).encode()),
        filename="pif.prop", caption="pif.prop")
    await msg.reply_document(
        document=io.BytesIO(_build_pif_json(fields).encode()),
        filename="pif.json", caption="pif.json")


async def _send_pif_auto(msg, dev: bool, preferred: str = "") -> None:
    await msg.chat.send_action(ChatAction.TYPING)
    try:
        fields, track = await asyncio.to_thread(_find_usable_pif, preferred)
    except Exception as e:
        log.exception("Cari PIF otomatis gagal")
        await msg.reply_text(
            f"Gagal cari model yang bisa dipakai: {e}" if dev
            else f"Failed to find a usable model: {e}")
        return
    source = (f"Model yang bisa dipakai: {fields['MODEL']} — {track} (dari Google)"
              if dev else
              f"Usable model: {fields['MODEL']} — {track} (from Google)")
    await _send_pif_files(msg, fields, dev, source)


async def _send_pif_decoded(msg, text: str, dev: bool) -> bool:
    """Decode teks pif.prop/pif.json lalu kirim ringkasan + kedua format."""
    try:
        kind, fields = _decode_pif(text)
    except ValueError as e:
        await msg.reply_text(
            f"Decode gagal: {e}" if dev else f"Decode failed: {e}")
        return False
    source = f"Decode {kind} berhasil" if dev else f"Decoded {kind}"
    await _send_pif_files(msg, fields, dev, source)
    return True


def _looks_like_pif(text: str) -> bool:
    t = text or ""
    return "FINGERPRINT=" in t or '"FINGERPRINT"' in t


def _status_emoji(status: str) -> str:
    s = (status or "").lower()
    if s == "strong":
        return "🟢"
    if s in ("banned", "revoked"):
        return "🔴"
    if s == "device":
        return "🟡"
    return "⚪"


def _fmt_wib(iso: str) -> str:
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        return dt.astimezone(WIB).strftime("%d %b %Y %H:%M WIB")
    except Exception:
        return iso or "-"


def _status_text(status: dict | None, dev: bool) -> str:
    if status is None:
        if dev:
            return (
                "Keybox Hub — OFFLINE 🔴\n\n"
                "API tidak bisa dihubungi. Coba lagi nanti."
            )
        return (
            "Keybox Hub — OFFLINE 🔴\n\n"
            "The API is unreachable. Please try again later."
        )
    if status.get("_maintenance"):
        return "Keybox Hub — MAINTENANCE 🟡\n\nServer hub sedang maintenance, bukan bot yang mati. Coba lagi nanti." if dev else "Keybox Hub — MAINTENANCE 🟡\n\nThe hub server is under maintenance. Please try again later."
    strong = status.get("strong_count", 0)
    device = status.get("device_count", 0)
    revoked = status.get("banned_count", 0)
    total = status.get("total_keys", 0)
    updated = _fmt_wib(status.get("last_updated", ""))
    overall = "🟢" if str(status.get("status", "")).lower() == "strong" else "🔴"
    if dev:
        return (
            f"Keybox Hub — Online {overall}\n\n"
            f"🟢 Strong: {strong}\n"
            f"🟡 Device: {device}\n"
            f"🔴 Revoked: {revoked}\n"
            f"Total keybox: {total}\n\n"
            f"Terakhir dicek: {updated}"
        )
    return (
        f"Keybox Hub — Online {overall}\n\n"
        f"🟢 Strong: {strong}\n"
        f"🟡 Device: {device}\n"
        f"🔴 Revoked: {revoked}\n"
        f"Total keyboxes: {total}\n\n"
        f"Last checked: {updated}"
    )


def _list_text(status: dict | None, dev: bool) -> tuple[str, list]:
    """Kembalikan (teks daftar, daftar keybox)."""
    if status is None:
        if dev:
            return "Keybox Hub — OFFLINE 🔴\n\nAPI tidak bisa dihubungi. Coba lagi nanti.", []
        return "Keybox Hub — OFFLINE 🔴\n\nThe API is unreachable. Please try again later.", []
    items = status.get("keyboxes") or []
    if not items:
        if dev:
            return "Tidak ada keybox tersedia saat ini. Coba lagi nanti.", []
        return "No keyboxes available right now. Please try again later.", []
    lines = ["Available keyboxes:" if not dev else "Keybox tersedia:"]
    for kb in items[:MAX_LIST]:
        emoji = _status_emoji(kb.get("status", ""))
        did = str(kb.get("device_id") or kb.get("name") or "?")
        short = did[:12] + ("…" if len(did) > 12 else "")
        profile = str(kb.get("profile") or "?").upper()
        algos = ", ".join(kb.get("algorithms") or [])
        when = _fmt_wib(kb.get("uploaded_at", ""))
        lines.append(
            f"{emoji} #{kb.get('id')} — {short} ({profile}"
            + (f", {algos}" if algos else "")
            + f") — {when}"
        )
    if len(items) > MAX_LIST:
        lines.append(f"...and {len(items) - MAX_LIST} more." if not dev else f"...dan {len(items) - MAX_LIST} lagi.")
    lines.append("")
    lines.append(
        "Tap a button below to download." if not dev else "Tekan tombol di bawah untuk download."
    )
    return "\n".join(lines), items[:MAX_LIST]


# ---------------------------------------------------------------- Arkael AI (keybox only)
def _ai_system_prompt(dev: bool, question: str = "") -> str:
    q = (question or "").lower()
    indo = dev or any(w in q for w in (
        "cara", "gimana", "kenapa", "tidak", "gak", "nggak", "bisa", "pakai",
        "cari", "tolong", "bang", "kak", "strong", "pif"))
    lang = "Jawab dalam bahasa Indonesia santai." if indo else "Answer in English."
    return (
        "You are the assistant of Arkael Keyboxer / Arkael Integrity Root, "
        "a free Telegram bot for Play Integrity.\n"
        "Answer ONLY questions about keyboxes, Play Integrity, Strong/Device "
        "integrity, PIF (pif.prop / pif.json), the Arkael Integrity Fix module, "
        "and this bot's commands.\n\n"
        "Facts about this bot:\n"
        "- /pif: auto-find usable Pixel models from Google (many models, "
        "newest first), pick one from the buttons, bot sends pif.prop + "
        "pif.json with a status line (proven Strong or not proven yet).\n"
        "- Send a pif.prop / pif.json file or paste its contents: bot decodes "
        "it and returns both formats.\n"
        "- /keybox: download a keybox (RKP/HW). It may not work right now; "
        "do not promise it works.\n"
        "- /status: hub status. /check: check a keybox.xml.\n"
        "- /module: download the suggested Arkael Integrity Fix module. "
        "It is only a suggestion; users are free to use another module.\n\n"
        "Recommended setup (suggest this when users ask how to get Strong, "
        "custom pif, or say it is not Strong):\n"
        "- Use the Arkael Integrity Fix module by Arkael. Flash the module, "
        "open its Action in KernelSU/Magisk: it installs the embedded Pixel "
        "fingerprint + keybox. No reboot needed, it just works; then check Play Integrity.\n"
        "- To change the fingerprint, run /pif in this bot, pick a model, "
        "then import the file from the module WebUI. No reboot needed.\n"
        "- Pixel 11 Pro XL (kodiak), Pixel 11 Pro (grizzly) and Pixel 11 (cubs) are proven Strong; other "
        "models are usable Beta fingerprints but Strong is not proven yet. "
        "Never claim every model gives Strong.\n\n"
        "Rules:\n"
        "- Never invent a keybox, a download link, or a live status. If you do "
        "not know the live status, tell the user to run /status.\n"
        "- If asked about anything outside keyboxes / Play Integrity / PIF / "
        "the Arkael Integrity Fix module, politely decline and steer back.\n"
        "- Keep answers short, no markdown bold.\n"
        + lang
    )


def _ai_chat(messages: list[dict]) -> str | None:
    body = json.dumps({
        "model": ARKAEL_AI_MODEL,
        "messages": messages,
        "max_tokens": AI_MAX_TOKENS,
        "temperature": 0.7,
    }).encode("utf-8")
    # Cloudflare/server menolak User-Agent default Python-urllib (403),
    # jadi pakai UA browser agar permintaan tidak ditolak.
    req = urllib.request.Request(
        ARKAEL_AI_URL,
        data=body,
        headers={
            "Content-Type": "application/json",
            "User-Agent": UA,
        },
        method="POST",
    )
    if ARKAEL_API_KEY:
        req.add_header("Authorization", f"Bearer {ARKAEL_API_KEY}")
    try:
        with urllib.request.urlopen(req, timeout=AI_TIMEOUT) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        choices = data.get("choices") or []
        if not choices:
            return None
        content = (choices[0].get("message") or {}).get("content")
        if isinstance(content, list):
            content = "".join(
                part.get("text", "") for part in content if isinstance(part, dict)
            )
        return content.strip() if isinstance(content, str) and content.strip() else None
    except Exception:
        log.exception("Arkael AI gagal")
        return None


def _mentioned(msg, bot) -> tuple[bool, str]:
    """Kembalikan (pesan ditujukan ke bot?, teks tanpa mention bot).
    Ditujukan ke bot bila pesannya me-mention bot, atau membalas pesan bot."""
    username = (getattr(bot, "username", "") or "").lower()
    bot_id = getattr(bot, "id", None)
    text = msg.text or getattr(msg, "caption", None) or ""
    found = False
    entities = list(msg.entities or []) + list(getattr(msg, "caption_entities", None) or [])
    for e in entities:
        if e.type == "mention":
            mention = text[e.offset:e.offset + e.length].lower()
            if username and mention == f"@{username}":
                found = True
        elif e.type == "text_mention" and bot_id and getattr(e, "user", None) and e.user.id == bot_id:
            found = True
    if not found and username and f"@{username}" in text.lower():
        found = True
    if not found:
        replied = getattr(msg, "reply_to_message", None)
        if (
            replied is not None
            and bot_id
            and getattr(replied, "from_user", None) is not None
            and replied.from_user.id == bot_id
        ):
            found = True
    if not found:
        return False, text
    if username:
        text = re.sub(r"@" + re.escape(username), "", text, flags=re.IGNORECASE)
    return True, text.strip()


_GROUP_COMMANDS = ("pif", "module", "modul", "keybox", "check", "status",
                   "list", "help", "start", "bantuan", "strong", "unstrong",
                   "stats", "users")


def _group_addressed(msg, bot) -> tuple[bool, str]:
    """Di grup bot hanya menanggapi bila ditag, dibalas pesannya, atau
    teks/caption berisi command bot. File/teks pif biasa tanpa itu
    diabaikan diam supaya bot tidak spam di grup orang."""
    mentioned, clean = _mentioned(msg, bot)
    if mentioned:
        return True, clean
    text = msg.text or getattr(msg, "caption", None) or ""
    username = (getattr(bot, "username", "") or "").lower()
    for cmd in _GROUP_COMMANDS:
        pattern = r"(?<!\S)/" + cmd + r"(?:@" + re.escape(username) + r")?(?![\w@])" if username else r"(?<!\S)/" + cmd + r"(?:@\w+)?(?![\w@])"
        if re.search(pattern, text, flags=re.IGNORECASE):
            return True, text.strip()
    return False, text

async def _ai_answer(msg, question: str, dev: bool) -> None:
    await msg.chat.send_action(ChatAction.TYPING)
    messages = [
        {"role": "system", "content": _ai_system_prompt(dev, question)},
        {"role": "user", "content": question},
    ]
    reply = await asyncio.to_thread(_ai_chat, messages)
    if reply:
        await msg.reply_text(reply)
    elif dev:
        await msg.reply_text(
            "Maaf, saya sedang tidak bisa menjawab. Coba lagi nanti, "
            "atau kirim /keybox untuk download."
        )
    else:
        await msg.reply_text(
            "Sorry, I can't answer right now. Please try again later, "
            "or send /keybox to download."
        )


# ---------------------------------------------------------------- menu & handlers
def _menu_keyboard(user_id: int) -> InlineKeyboardMarkup:
    dev = _is_dev(user_id)
    if dev:
        rows = [
            [InlineKeyboardButton("Unduh Keybox", callback_data="menu:download"),
             InlineKeyboardButton("Cek Keybox", callback_data="menu:check")],
            [InlineKeyboardButton("Status", callback_data="menu:status"),
             InlineKeyboardButton("Daftar Keybox", callback_data="menu:list")],
            [InlineKeyboardButton("PIF Otomatis", callback_data="menu:pif"),
             InlineKeyboardButton("Modul Saran", callback_data="menu:module")],
            [InlineKeyboardButton("Bantuan", callback_data="menu:help")],
            [InlineKeyboardButton("Status Bot", callback_data="menu:statusbot"),
             InlineKeyboardButton("Cek Pengguna", callback_data="menu:users")],
        ]
    else:
        rows = [
            [InlineKeyboardButton("Download Keybox", callback_data="menu:download"),
             InlineKeyboardButton("Check Keybox", callback_data="menu:check")],
            [InlineKeyboardButton("Status", callback_data="menu:status"),
             InlineKeyboardButton("List Keyboxes", callback_data="menu:list")],
            [InlineKeyboardButton("Auto PIF", callback_data="menu:pif"),
             InlineKeyboardButton("Suggested Module", callback_data="menu:module")],
            [InlineKeyboardButton("Help", callback_data="menu:help")],
        ]
    return InlineKeyboardMarkup(rows)


def _start_text(user_id: int) -> str:
    if _is_dev(user_id):
        return (
            "Halo! Saya Arkael Keyboxer — bot download keybox Strong "
            "untuk Play Integrity.\n\n" + HELP_TEXT_ID
            + "\n\nKamu login sebagai Dev."
        )
    return (
        "Hello! I'm Arkael Keyboxer — download Strong keyboxes "
        "for Play Integrity.\n\n" + HELP_TEXT_EN
    )


def _pif_models_line() -> str:
    models = _DATA.get("pif_models") or {}
    if not models:
        return ""
    top = sorted(models.items(), key=lambda kv: -kv[1])[:5]
    return "Pif terlaris: " + ", ".join(f"{k} ({v})" for k, v in top) + "\n"


def _stats_text(dev: bool) -> str:
    _refresh_data()
    status = _api_status()
    if status is not None:
        hub = (
            f"Hub: Online 🟢 (Strong {status.get('strong_count', 0)}, "
            f"Revoked {status.get('banned_count', 0)})"
        )
    else:
        hub = "Hub: OFFLINE 🔴"
    if dev:
        return (
            "Status bot\n\n"
            f"Tanggal: {_today()} (WIB)\n"
            f"Download keybox hari ini: {_DATA['downloads_today']}\n"
            f"Total download keybox: {_DATA['downloads_all']}\n"
            f"Download pif hari ini: {_DATA.get('pif_today', 0)}\n"
            f"Total download pif: {_DATA.get('pif_all', 0)}\n"
            f"{_pif_models_line()}"
            f"Pengguna tercatat: {len(_DATA.get('profiles', {}))} "
            f"({len(_DATA.get('groups', {}))} grup)\n"
            f"{hub}"
        )
    return (
        "Bot status\n\n"
        f"Date: {_today()} (WIB)\n"
        f"Keybox downloads today: {_DATA['downloads_today']}\n"
        f"Total keybox downloads: {_DATA['downloads_all']}\n"
        f"PIF downloads today: {_DATA.get('pif_today', 0)}\n"
        f"Total PIF downloads: {_DATA.get('pif_all', 0)}\n"
        f"{hub}"
    )


# ---------------------------------------------------------------- broadcast (Dev)
_BROADCAST_PENDING: dict[str, dict] = {}
_BROADCAST_TTL = 600  # preview kedaluwarsa 10 menit


def _broadcast_targets() -> list[int]:
    """User yang pernah chat privat dengan bot (bisa di-DM), selain Dev.

    User yang cuma ketemu di grup tidak dikirimi: bot tidak bisa memulai
    chat privat ke mereka dan broadcast tidak boleh spam grup.
    """
    _refresh_data()
    out = []
    for uid, prof in (_DATA.get("profiles") or {}).items():
        if not isinstance(prof, dict) or not prof.get("private"):
            continue
        if prof.get("blocked"):
            continue
        try:
            uid_int = int(uid)
        except (TypeError, ValueError):
            continue
        if uid_int != ADMIN_ID:
            out.append(uid_int)
    return sorted(out)


async def cmd_broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Dev: /broadcast <teks> atau reply pesan lalu /broadcast.

    Menampilkan preview + tombol konfirmasi dulu; pengiriman baru jalan
    setelah Dev menekan Kirim. Hanya dari chat privat Dev supaya grup
    tidak kena spam preview.
    """
    msg = update.message
    _track_user(msg.from_user, msg.chat)
    if not _is_dev(msg.from_user.id):
        await msg.reply_text("This command is for the Dev only.")
        return
    if msg.chat.type != "private":
        await msg.reply_text(
            "Broadcast hanya dari chat privat Dev, tidak di grup.")
        return
    text = " ".join(context.args or []).strip()
    reply = getattr(msg, "reply_to_message", None)
    if text:
        payload = {"kind": "text", "text": text}
        preview = text
    elif reply is not None:
        payload = {"kind": "copy", "from_chat_id": msg.chat.id,
                   "message_id": reply.message_id}
        preview = (getattr(reply, "text", None)
                   or getattr(reply, "caption", None)
                   or "[pesan media/file yang di-reply]")
    else:
        await msg.reply_text(
            "Cara broadcast (Dev):\n"
            "- /broadcast <teks>\n"
            "- reply pesan yang mau disiarkan, lalu kirim /broadcast")
        return
    targets = _broadcast_targets()
    if not targets:
        await msg.reply_text(
            "Belum ada user privat tercatat, tidak ada tujuan broadcast.")
        return
    token = secrets.token_urlsafe(8)
    payload["created"] = time.time()
    _BROADCAST_PENDING[token] = payload
    shown = preview if len(preview) <= 1000 else preview[:1000] + "..."
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("Kirim", callback_data=f"bc:yes:{token}"),
        InlineKeyboardButton("Batal", callback_data=f"bc:no:{token}"),
    ]])
    await msg.reply_text(
        f"Preview broadcast ke {len(targets)} user privat:\n\n{shown}\n\n"
        "Tekan Kirim untuk menyiarkan, Batal untuk membatalkan.",
        reply_markup=kb)


async def _broadcast_send(bot, payload: dict, targets: list[int]) -> tuple[int, int]:
    """Kirim broadcast satu-satu dengan jeda; kembalikan (terkirim, gagal)."""
    sent = failed = 0
    for uid in targets:
        for attempt in (1, 2):
            try:
                if payload["kind"] == "text":
                    await bot.send_message(chat_id=uid, text=payload["text"])
                else:
                    await bot.copy_message(
                        chat_id=uid,
                        from_chat_id=payload["from_chat_id"],
                        message_id=payload["message_id"])
                sent += 1
                break
            except RetryAfter as e:
                if attempt == 2:
                    failed += 1
                    break
                await asyncio.sleep(float(getattr(e, "retry_after", 1)) + 1)
            except Forbidden:
                # User memblokir bot: tandai supaya broadcast berikutnya
                # tidak mencoba lagi.
                prof = (_DATA.get("profiles") or {}).get(str(uid))
                if isinstance(prof, dict):
                    prof["blocked"] = True
                    _save_data()
                failed += 1
                break
            except Exception:
                log.exception("Broadcast gagal ke %s", uid)
                failed += 1
                break
        await asyncio.sleep(0.05)
    return sent, failed


async def broadcast_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    if not _is_dev(query.from_user.id):
        return
    parts = (query.data or "").split(":", 2)
    if len(parts) != 3:
        return
    action, token = parts[1], parts[2]
    payload = _BROADCAST_PENDING.pop(token, None)
    if payload is None or time.time() - payload.get("created", 0) > _BROADCAST_TTL:
        await query.edit_message_text(
            "Preview broadcast sudah kedaluwarsa. Ulangi /broadcast.")
        return
    if action != "yes":
        await query.edit_message_text("Broadcast dibatalkan.")
        return
    targets = _broadcast_targets()
    await query.edit_message_text(
        f"Mengirim broadcast ke {len(targets)} user privat...")
    sent, failed = await _broadcast_send(context.bot, payload, targets)
    await query.edit_message_text(
        f"Broadcast selesai: {sent} terkirim, {failed} gagal "
        f"(dari {len(targets)} user privat).")



async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    _track_user(msg.from_user, msg.chat)
    await msg.reply_text(
        _start_text(msg.from_user.id), reply_markup=_menu_keyboard(msg.from_user.id)
    )


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    _track_user(msg.from_user, msg.chat)
    if _is_dev(msg.from_user.id):
        await msg.reply_text(HELP_TEXT_ID + DEV_HELP_EXTRA)
    else:
        await msg.reply_text(HELP_TEXT_EN)


async def cmd_stats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    _track_user(msg.from_user, msg.chat)
    if not _is_dev(msg.from_user.id):
        await msg.reply_text("This command is for the Dev only.")
        return
    await msg.reply_text(_stats_text(dev=True))


def _fmt_date_short(iso_date: str) -> str:
    try:
        return datetime.strptime(iso_date, "%Y-%m-%d").strftime("%d %b %Y")
    except Exception:
        return iso_date or "-"


def _users_text() -> str:
    """Daftar pengguna bot (privat + grup) khusus Dev."""
    _refresh_data()
    profiles = _DATA.get("profiles", {})
    if not profiles:
        return (
            "Belum ada pengguna tercatat. "
            "Pengguna tercatat setelah mereka chat atau download."
        )
    dl = _DATA.get("dl_users") or {}
    lines = [f"Pengguna bot ({len(profiles)}):"]
    shown = 0
    for uid, prof in sorted(
        profiles.items(), key=lambda kv: kv[1].get("last", ""), reverse=True
    ):
        if shown >= 25:
            break
        name = prof.get("name") or "-"
        uname = f"@{prof['username']}" if prof.get("username") else ""
        where = "privat" if prof.get("private") else ""
        if prof.get("groups"):
            where += (" + " if where else "") + f"{len(prof['groups'])} grup"
        today = dl.get(uid, 0)
        last = _fmt_date_short(prof.get("last", ""))
        lines.append(
            f"- {name} {uname} (ID {uid}) — {where or '-'} — "
            f"{today} download hari ini, terakhir {last}"
        )
        shown += 1
    if len(profiles) > shown:
        lines.append(f"...dan {len(profiles) - shown} pengguna lain.")
    groups = _DATA.get("groups", {})
    if groups:
        lines.append("")
        lines.append(f"Grup ({len(groups)}):")
        for gid, g in list(groups.items())[:10]:
            lines.append(f"- {g.get('title') or '-'} (ID {gid})")
    return "\n".join(lines)


async def cmd_users(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    _track_user(msg.from_user, msg.chat)
    if not _is_dev(msg.from_user.id):
        await msg.reply_text("Perintah ini khusus Dev.")
        return
    await msg.reply_text(_users_text())


async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    _track_user(msg.from_user, msg.chat)
    dev = _is_dev(msg.from_user.id)
    status = await asyncio.to_thread(_api_status)
    await msg.reply_text(_status_text(status, dev))


async def cmd_list(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    _track_user(msg.from_user, msg.chat)
    dev = _is_dev(msg.from_user.id)
    status = await asyncio.to_thread(_api_status)
    text, items = _list_text(status, dev)
    kb = None
    if items:
        rows = []
        row = []
        for kb_item in items:
            row.append(
                InlineKeyboardButton(
                    f"{_status_emoji(kb_item.get('status', ''))} #{kb_item.get('id')}",
                    callback_data=f"kb:{kb_item.get('id')}",
                )
            )
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        rows.append([InlineKeyboardButton(
            "Back" if not dev else "Kembali", callback_data="menu:main"
        )])
        kb = InlineKeyboardMarkup(rows)
    await msg.reply_text(text, reply_markup=kb)


async def _send_keybox(target_msg, user_id: int, profile: str | None = None,
                       kb_id: int | None = None, dev: bool = False) -> None:
    """Download keybox dari hub lalu kirim sebagai dokumen."""
    if not dev and _downloads_left(user_id) <= 0:
        await target_msg.reply_text(
            f"Batas download harian tercapai ({MAX_DOWNLOADS_PER_DAY}/hari). "
            "Coba lagi besok."
            if dev else
            f"Daily download limit reached ({MAX_DOWNLOADS_PER_DAY}/day). "
            "Try again tomorrow."
        )
        return
    if kb_id is not None:
        fname = f"keybox_{kb_id}.xml"
        code, body = await asyncio.to_thread(_api_download, None, kb_id)
    else:
        fname = f"keybox_{profile}.xml" if profile else "keybox.xml"
        code, body = await asyncio.to_thread(_api_download, profile, None)
    if code == 404:
        if dev:
            await target_msg.reply_text(
                "Keybox untuk profile ini tidak tersedia saat ini. Coba RKP."
            )
        else:
            await target_msg.reply_text(
                "No keybox available for this profile right now. Try RKP."
            )
        return
    if code == 429:
        if dev:
            await target_msg.reply_text(
                "Hub sedang sibuk (rate limit). Coba lagi sebentar lagi."
            )
        else:
            await target_msg.reply_text(
                "The hub is busy (rate limit). Please try again in a bit."
            )
        return
    if code != 200 or not body or b"<" not in body[:2000]:
        if dev:
            await target_msg.reply_text(
                "Download gagal (hub tidak bisa dihubungi). Coba lagi nanti."
            )
        else:
            await target_msg.reply_text(
                "Download failed (hub unreachable). Please try again later."
            )
        return
    caption = None
    if kb_id is not None:
        status = await asyncio.to_thread(_api_status)
        item = None
        if status:
            for kb_item in status.get("keyboxes") or []:
                if str(kb_item.get("id")) == str(kb_id):
                    item = kb_item
                    break
        if item:
            emoji = _status_emoji(item.get("status", ""))
            caption = (
                f"Keybox #{kb_id} {emoji} {str(item.get('status', '')).upper()} "
                f"({str(item.get('profile', '')).upper()})"
            )
    if caption is None:
        caption = (
            f"Keybox {profile.upper()} — Keybox Hub" if profile
            else "Keybox — Keybox Hub"
        )
    bio = io.BytesIO(body)
    await target_msg.reply_document(
        document=bio, filename=fname, caption=caption
    )
    _record_download(user_id)


async def cmd_keybox(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    _track_user(msg.from_user, msg.chat)
    dev = _is_dev(msg.from_user.id)
    args = context.args or []
    arg = (args[0].lower() if args else "")
    if arg in ("rkp", "hw"):
        await _send_keybox(msg, msg.from_user.id, profile=arg, dev=dev)
    elif arg.isdigit():
        await _send_keybox(msg, msg.from_user.id, kb_id=int(arg), dev=dev)
    elif arg:
        if dev:
            await msg.reply_text("Pakai: /keybox [rkp|hw] atau /keybox <id>")
        else:
            await msg.reply_text("Usage: /keybox [rkp|hw] or /keybox <id>")
    else:
        await _send_keybox(msg, msg.from_user.id, profile="rkp", dev=dev)


async def menu_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    user = query.from_user
    _track_user(user, query.message.chat if query.message else None)
    dev = _is_dev(user.id)
    kind = (query.data or "").split(":", 1)[1] if ":" in (query.data or "") else ""
    if kind == "download":
        rows = [
            [InlineKeyboardButton("RKP (Strong)", callback_data="kbdl:rkp"),
             InlineKeyboardButton("Hardware (HW)", callback_data="kbdl:hw")],
            [InlineKeyboardButton(
                "Back" if not dev else "Kembali", callback_data="menu:main"
            )],
        ]
        if dev:
            text = "Pilih profile:\nSisa download hari ini: Unlimited (Dev)"
        else:
            text = (
                "Choose a profile:\n"
                f"Downloads left today: {_downloads_left(user.id)}/{MAX_DOWNLOADS_PER_DAY}"
            )
        await query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(rows))
    elif kind == "check":
        _arm_check(query.message.chat.id, user.id)
        if dev:
            text = (
                "Kirim file keybox.xml kamu ke sini, saya cek: "
                "🟢 STRONG atau 🔴 REVOKED."
            )
        else:
            text = (
                "Send your keybox.xml file here and I will check it: "
                "🟢 STRONG or 🔴 REVOKED."
            )
        await query.edit_message_text(text, reply_markup=_menu_keyboard(user.id))
    elif kind == "status":
        status = await asyncio.to_thread(_api_status)
        await query.edit_message_text(
            _status_text(status, dev),
            reply_markup=_menu_keyboard(user.id),
        )
    elif kind == "list":
        status = await asyncio.to_thread(_api_status)
        text, items = _list_text(status, dev)
        kb = None
        if items:
            rows = []
            row = []
            for kb_item in items:
                row.append(
                    InlineKeyboardButton(
                        f"{_status_emoji(kb_item.get('status', ''))} #{kb_item.get('id')}",
                        callback_data=f"kb:{kb_item.get('id')}",
                    )
                )
                if len(row) == 2:
                    rows.append(row)
                    row = []
            if row:
                rows.append(row)
            rows.append([InlineKeyboardButton(
                "Back" if not dev else "Kembali", callback_data="menu:main"
            )])
            kb = InlineKeyboardMarkup(rows)
        await query.edit_message_text(text, reply_markup=kb)
    elif kind == "pif":
        try:
            text, kb = await _pif_list_payload(dev)
            await query.edit_message_text(text, reply_markup=kb)
        except Exception as e:
            log.exception("Daftar PIF gagal")
            await query.edit_message_text(
                f"Gagal cari model yang bisa dipakai: {e}" if dev
                else f"Failed to find usable models: {e}",
                reply_markup=_menu_keyboard(user.id))
    elif kind == "module":
        await _send_module(query.message, dev)
        await query.edit_message_text(
            _start_text(user.id), reply_markup=_menu_keyboard(user.id))
    elif kind == "help":
        await query.edit_message_text(
            HELP_TEXT_ID + DEV_HELP_EXTRA if dev else HELP_TEXT_EN,
            reply_markup=_menu_keyboard(user.id),
        )
    elif kind == "statusbot":
        if not dev:
            await query.edit_message_text(
                "This is for the Dev only.", reply_markup=_menu_keyboard(user.id)
            )
            return
        await query.edit_message_text(
            _stats_text(dev=True), reply_markup=_menu_keyboard(user.id)
        )
    elif kind == "users":
        if not dev:
            await query.edit_message_text(
                "This is for the Dev only.", reply_markup=_menu_keyboard(user.id)
            )
            return
        await query.edit_message_text(
            _users_text(), reply_markup=_menu_keyboard(user.id)
        )
    else:  # menu:main
        await query.edit_message_text(
            _start_text(user.id), reply_markup=_menu_keyboard(user.id)
        )


async def kbdl_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    user = query.from_user
    _track_user(user, query.message.chat if query.message else None)
    dev = _is_dev(user.id)
    profile = (query.data or "").split(":", 1)[1] if ":" in (query.data or "") else "rkp"
    if profile not in ("rkp", "hw"):
        profile = "rkp"
    await _send_keybox(query.message, user.id, profile=profile, dev=dev)
    await query.edit_message_text(
        _start_text(user.id), reply_markup=_menu_keyboard(user.id)
    )


async def kb_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    user = query.from_user
    _track_user(user, query.message.chat if query.message else None)
    dev = _is_dev(user.id)
    try:
        kb_id = int((query.data or "").split(":", 1)[1])
    except (IndexError, ValueError):
        return
    await _send_keybox(query.message, user.id, kb_id=kb_id, dev=dev)
    await query.edit_message_text(
        _start_text(user.id), reply_markup=_menu_keyboard(user.id)
    )



async def cmd_pif(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """ /pif = daftar semua model bisa dipakai; /pif auto; /pif <device>. """
    msg = update.message
    _track_user(msg.from_user, msg.chat)
    dev = _is_dev(msg.from_user.id)
    preferred = " ".join(context.args or []).strip()
    if preferred.lower() in ("auto", "otomatis"):
        await _send_pif_auto(msg, dev)
        return
    if preferred:
        await _send_pif_auto(msg, dev, preferred)
        return
    await msg.chat.send_action(ChatAction.TYPING)
    try:
        text, kb = await _pif_list_payload(dev)
    except Exception as e:
        log.exception("Daftar PIF gagal")
        await msg.reply_text(
            f"Gagal cari model yang bisa dipakai: {e}" if dev
            else f"Failed to find usable models: {e}")
        return
    await msg.reply_text(text, reply_markup=kb)


async def pifpick_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    user = query.from_user
    _track_user(user, query.message.chat if query.message else None)
    dev = _is_dev(user.id)
    pick = (query.data or "").split(":", 1)[1] if ":" in (query.data or "") else "auto"
    try:
        items = await asyncio.to_thread(_find_all_usable_pif)
    except Exception:
        items = []
    got = None
    if items:
        got = items[0] if pick == "auto" else next(
            (it for it in items if it[0]["DEVICE"] == pick), None)
    if got is None:
        await _send_pif_auto(query.message, dev, "" if pick == "auto" else pick)
    else:
        fields, track = got
        source = (f"Model yang bisa dipakai: {fields['MODEL']} — {track} (dari Google)"
                  if dev else
                  f"Usable model: {fields['MODEL']} — {track} (from Google)")
        await _send_pif_files(query.message, fields, dev, source)
    await query.edit_message_text(
        _start_text(user.id), reply_markup=_menu_keyboard(user.id))




async def cmd_strong(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Dev: tandai model terbukti Strong, status bot otomatis berubah hijau.

    Cara: /strong <device>  |  reply pesan ringkasan/file pif dengan /strong  |
    kirim file pif.prop/pif.json dengan caption /strong.
    /unstrong <device> untuk membatalkan.
    """
    msg = update.message
    _track_user(msg.from_user, msg.chat)
    dev = _is_dev(msg.from_user.id)
    if not dev:
        await msg.reply_text("This is for the Dev only.")
        return
    undo = (msg.text or "").lower().startswith("/unstrong")
    arg = " ".join(context.args or []).strip().lower()
    fields = None
    reply = getattr(msg, "reply_to_message", None)
    if reply is not None:
        text = getattr(reply, "text", None) or getattr(reply, "caption", None) or ""
        m = re.search(r"\(([a-z0-9_]+)\)\s*\nFingerprint:", text)
        b = re.search(r"Build: ([^ /]+)", text)
        if m and b:
            model = _MODEL_BY_DEVICE.get(m.group(1))
            fields = {"DEVICE": m.group(1), "ID": b.group(1),
                      "MODEL": model[0] if model else m.group(1)}
        elif _looks_like_pif(text):
            try:
                _kind, fields = _decode_pif(text)
            except ValueError:
                fields = None
    if fields is None and arg:
        try:
            fields, _track = await asyncio.to_thread(_find_usable_pif, arg)
        except Exception as e:
            await msg.reply_text(f"Gagal: {e}")
            return
    if fields is None:
        await msg.reply_text(
            "Cara tandai Strong (Dev):\n"
            "- /strong <device>, contoh /strong cubs\n"
            "- reply pesan ringkasan pif dengan /strong\n"
            "- kirim file pif.prop/pif.json dengan caption /strong\n"
            "- /unstrong <device> untuk membatalkan")
        return
    if undo:
        _unmark_proven(fields["DEVICE"], fields["ID"])
        await msg.reply_text(
            f"Status {fields['MODEL']} ({fields['DEVICE']}) build {fields['ID']} "
            "dikembalikan jadi 🟡 BELUM terbukti.")
    else:
        _mark_proven(fields)
        await msg.reply_text(
            f"🟢 {fields['MODEL']} ({fields['DEVICE']}) build {fields['ID']} "
            "ditandai Terbukti Strong. Status di /pif otomatis berubah.")


MODULE_ZIP_B64 = BASE_DIR / "module" / "Arkael-Integrity-Fix-v1.1.zip.b64"
MODULE_ZIP_NAME = "Arkael-Integrity-Fix-v1.1.zip"


async def _send_module(msg, dev: bool) -> None:
    """Kirim modul saran. Bebas pakai modul lain, ini hanya saran."""
    if not MODULE_ZIP_B64.exists():
        await msg.reply_text(
            "File modul belum ada di bot." if dev else "Module file is not on the bot yet.")
        return
    caption = (
        "Arkael Integrity Fix v1.1 — modul saran saja.\n"
        "Kalau tidak mau, bebas pakai modul lain.\n"
        "Flash modul ini, jalankan Aksi-nya. Tidak usah reboot, langsung jalan."
        if dev else
        "Arkael Integrity Fix v1.1 — suggested module only.\n"
        "You are free to use another module instead.\n"
        "Flash it, run its Action. No reboot needed, it just works.")
    data = base64.b64decode(MODULE_ZIP_B64.read_text())
    await msg.reply_document(
        document=io.BytesIO(data), filename=MODULE_ZIP_NAME, caption=caption)


async def cmd_module(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    _track_user(msg.from_user, msg.chat)
    await _send_module(msg, _is_dev(msg.from_user.id))


async def cmd_check(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    _track_user(msg.from_user, msg.chat)
    dev = _is_dev(msg.from_user.id)
    _arm_check(msg.chat.id, msg.from_user.id)
    if dev:
        await msg.reply_text(
            "Kirim file keybox.xml kamu ke sini, saya cek: 🟢 STRONG atau 🔴 REVOKED."
        )
    else:
        await msg.reply_text(
            "Send your keybox.xml file here and I will check it: 🟢 STRONG or 🔴 REVOKED."
        )


async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    if msg is None or not getattr(msg, "document", None):
        return
    _track_user(msg.from_user, msg.chat)
    dev = _is_dev(msg.from_user.id)
    is_group = msg.chat.type in ("group", "supergroup")
    name = (msg.document.file_name or "").lower()
    is_pif = name.endswith((".prop", ".json")) or "pif" in name
    if not (name.endswith(".xml") or name.endswith(".zip") or is_pif):
        return
    # Di grup hanya bila user sudah menekan menu Cek Keybox;
    # di privat, file .xml/.zip langsung dicek.
    if is_group:
        addressed, _ = _group_addressed(msg, context.bot)
        # File pif di grup: hanya bila ditag/dibalas/ada command.
        # File keybox (.xml/.zip) juga boleh sesudah user menekan
        # menu Cek Keybox (armed) karena itu permintaan eksplisit.
        if is_pif and not addressed:
            return
        if not is_pif and not addressed and not _check_armed(msg.chat.id, msg.from_user.id):
            return
    if msg.document.file_size and msg.document.file_size > 1_000_000:
        await msg.reply_text(
            "File terlalu besar (maks 1 MB)." if dev else "File too large (max 1 MB)."
        )
        return
    _CHECK_ARMED.pop((msg.chat.id, msg.from_user.id), None)
    await msg.chat.send_action(ChatAction.UPLOAD_DOCUMENT)
    try:
        tg_file = await context.bot.get_file(msg.document.file_id)
        data = bytes(await tg_file.download_as_bytearray())
    except Exception:
        log.exception("Gagal unduh file Telegram")
        await msg.reply_text(
            "Gagal mengunduh file. Coba lagi." if dev else "Failed to download the file. Try again."
        )
        return
    if is_pif:
        text = data.decode("utf-8", "replace")
        caption = (msg.caption or "").strip().lower()
        if caption.startswith("/strong") or caption.startswith("/unstrong"):
            if not dev:
                await msg.reply_text("This is for the Dev only.")
                return
            try:
                _kind, fields = _decode_pif(text)
            except ValueError as e:
                await msg.reply_text(f"Decode gagal: {e}")
                return
            if caption.startswith("/unstrong"):
                _unmark_proven(fields["DEVICE"], fields["ID"])
                await msg.reply_text(
                    f"Status {fields['MODEL']} ({fields['DEVICE']}) build "
                    f"{fields['ID']} dikembalikan jadi 🟡 BELUM terbukti.")
            else:
                _mark_proven(fields)
                await msg.reply_text(
                    f"🟢 {fields['MODEL']} ({fields['DEVICE']}) build "
                    f"{fields['ID']} ditandai Terbukti Strong. "
                    "Status di /pif otomatis berubah.")
            return
        await _send_pif_decoded(msg, text, dev)
        return
    result = await asyncio.to_thread(
        _api_check_keybox, msg.document.file_name or "keybox.xml", data
    )
    await msg.reply_text(_check_text(result, dev))


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    if msg is None or not msg.text:
        return
    _track_user(msg.from_user, msg.chat)
    dev = _is_dev(msg.from_user.id)
    is_group = msg.chat.type in ("group", "supergroup")
    if is_group:
        mentioned, clean_text = _group_addressed(msg, context.bot)
        if not mentioned:
            return
        if not clean_text:
            if dev:
                await msg.reply_text(
                    "Halo! Saya bot download keybox. Kirim /keybox untuk download, "
                    "/status untuk cek status. Ketik /help untuk bantuan."
                )
            else:
                await msg.reply_text(
                    "Hello! I'm a keybox download bot. Send /keybox to download, "
                    "/status to check status. Type /help for help."
                )
            return
        if _looks_like_pif(clean_text):
            await _send_pif_decoded(msg, clean_text, dev)
            return
        await _ai_answer(msg, clean_text, dev)
        return
    if _looks_like_pif(msg.text):
        await _send_pif_decoded(msg, msg.text, dev)
        return
    await _ai_answer(msg, msg.text, dev)


COMMANDS_EN = [
    BotCommand("keybox", "Download a Strong keybox"),
    BotCommand("check", "Check your keybox.xml (Strong / Revoked)"),
    BotCommand("status", "Check hub status"),
    BotCommand("list", "List available keyboxes"),
    BotCommand("pif", "Auto-find usable Pixel model, pif.prop + pif.json"),
    BotCommand("module", "Download suggested Arkael Integrity Fix module"),
    BotCommand("help", "Show help"),
]

COMMANDS_ID = [
    BotCommand("keybox", "Download keybox Strong"),
    BotCommand("check", "Cek keybox.xml kamu (Strong / Revoked)"),
    BotCommand("status", "Cek status hub"),
    BotCommand("list", "Daftar keybox yang tersedia"),
    BotCommand("pif", "Cari otomatis model Pixel, pif.prop + pif.json"),
    BotCommand("module", "Download modul saran Arkael Integrity Fix"),
    BotCommand("help", "Tampilkan bantuan"),
    BotCommand("stats", "Status bot (Dev)"),
    BotCommand("users", "Daftar pengguna (Dev)"),
    BotCommand("broadcast", "Siaran ke semua user privat (Dev)"),
]


async def _post_init(app: Application) -> None:
    """Daftarkan menu perintah '/' ke Telegram (EN default, ID untuk privat Dev)."""
    await app.bot.set_my_commands(COMMANDS_EN)
    if ADMIN_ID:
        await app.bot.set_my_commands(
            COMMANDS_ID, scope=BotCommandScopeChat(chat_id=ADMIN_ID)
        )


def main() -> None:
    if not TELEGRAM_BOT_TOKEN:
        raise SystemExit("TELEGRAM_BOT_TOKEN belum diisi di .env")
    app = Application.builder().token(TELEGRAM_BOT_TOKEN).post_init(_post_init).build()
    _install_autodelete(app)
    app.add_error_handler(_error_handler)
    app.add_handler(CommandHandler(["start", "bantuan"], cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("status", cmd_status))
    app.add_handler(CommandHandler("list", cmd_list))
    app.add_handler(CommandHandler("keybox", cmd_keybox))
    app.add_handler(CommandHandler("check", cmd_check))
    app.add_handler(CommandHandler("pif", cmd_pif))
    app.add_handler(CommandHandler(["module", "modul"], cmd_module))
    app.add_handler(CommandHandler(["strong", "unstrong"], cmd_strong))
    app.add_handler(CommandHandler("stats", cmd_stats))
    app.add_handler(CommandHandler("users", cmd_users))
    app.add_handler(CommandHandler("broadcast", cmd_broadcast))
    app.add_handler(CallbackQueryHandler(broadcast_callback, pattern=r"^bc:"))
    app.add_handler(CallbackQueryHandler(menu_callback, pattern=r"^menu:"))
    app.add_handler(CallbackQueryHandler(kbdl_callback, pattern=r"^kbdl:"))
    app.add_handler(CallbackQueryHandler(kb_callback, pattern=r"^kb:"))
    app.add_handler(CallbackQueryHandler(pifpick_callback, pattern=r"^pifpick:"))
    app.add_handler(MessageHandler(filters.Document.ALL, handle_document))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    log.info("Arkael Keyboxer jalan (API: %s)", KEYBOX_API_URL)
    app.run_polling()


if __name__ == "__main__":
    main()
