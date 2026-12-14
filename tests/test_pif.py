"""Tes fitur PIF: decode pif.prop/pif.json + cari model otomatis (mock Google)."""
import asyncio
import json
import os
import sys
import types

# stub telegram secukupnya supaya bot.py bisa diimpor tanpa paket asli
tg = types.ModuleType("telegram")
for name in ("InlineKeyboardButton", "InlineKeyboardMarkup", "Update",
             "BotCommand", "BotCommandScopeChat", "Bot"):
    setattr(tg, name, type(name, (), {"__init__": lambda self, *a, **k: None}))
sys.modules["telegram"] = tg
const = types.ModuleType("telegram.constants")
const.ChatAction = types.SimpleNamespace(TYPING="typing", UPLOAD_DOCUMENT="upload")
sys.modules["telegram.constants"] = const
err = types.ModuleType("telegram.error")
err.BadRequest = type("BadRequest", (Exception,), {})
sys.modules["telegram.error"] = err
ext = types.ModuleType("telegram.ext")
for name in ("Application", "CallbackQueryHandler", "CommandHandler", "MessageHandler"):
    setattr(ext, name, object)
ext.ContextTypes = types.SimpleNamespace(DEFAULT_TYPE=object)
class _F:
    TEXT = COMMAND = "x"
    class Document:
        ALL = "doc"
    def __and__(self, o): return self
    def __invert__(self): return self
ext.filters = _F()
sys.modules["telegram.ext"] = ext

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("TELEGRAM_BOT_TOKEN", "test")
import bot  # noqa: E402

passed = failed = 0
def check(name, ok):
    global passed, failed
    print(("PASS " if ok else "FAIL ") + name)
    passed, failed = passed + bool(ok), failed + (not ok)

EXAMPLE = """# Build Fields
MANUFACTURER=Google
MODEL=Pixel 11 Pro XL
FINGERPRINT=google/kodiak_beta/kodiak:17/DP11.261109.008.A1/17161117:user/release-keys
BRAND=google
PRODUCT=kodiak_beta
DEVICE=kodiak
RELEASE=17
ID=DP11.261109.008.A1
INCREMENTAL=17161117
TYPE=user
TAGS=release-keys
SECURITY_PATCH=2026-11-05
DEVICE_INITIAL_SDK_INT=37

# System Properties
ro.build.fingerprint=google/kodiak_beta/kodiak:17/DP11.261109.008.A1/17161117:user/release-keys
ro.build.id=DP11.261109.008.A1
ro.product.device=kodiak
ro.product.name=kodiak_beta
ro.build.version.security_patch=2026-11-05
ro.board.first_api_level=32
ro.product.first_api_level=37

# Advanced Settings
spoofSignature=0
spoofBuild=1
spoofProps=1
spoofProvider=0
spoofVendingSdk=0
spoofVendingFinger=0
verboseLogs=3
"""

kind, f = bot._decode_pif(EXAMPLE)
check("decode prop jenis", kind == "pif.prop")
check("decode prop model", f["MODEL"] == "Pixel 11 Pro XL" and f["DEVICE"] == "kodiak")
check("build prop persis contoh", bot._build_pif_prop(f) == EXAMPLE)

js = bot._build_pif_json(f)
kind2, f2 = bot._decode_pif(js)
check("decode json jenis", kind2 == "pif.json")
check("json->prop persis contoh", bot._build_pif_prop(f2) == EXAMPLE)
check("json valid", json.loads(js)["MODEL"] == "Pixel 11 Pro XL")

# json lama true/false + field kurang dilengkapi dari fingerprint
old = json.dumps({"MODEL": "Pixel 11 Pro XL",
                  "FINGERPRINT": f["FINGERPRINT"],
                  "spoofBuild": True, "spoofProps": "true", "spoofProvider": False})
_, f3 = bot._decode_pif(old)
check("json lama true/false->1/0", f3["spoofBuild"] == "1" and f3["spoofProvider"] == "0")
check("field kurang dilengkapi", f3["SECURITY_PATCH"] == "2026-11-05"
      and f3["DEVICE_INITIAL_SDK_INT"] == "37" and f3["PRODUCT"] == "kodiak_beta")

for bad in ("", "halo", "{rusak", "MODEL=x"):
    try:
        bot._decode_pif(bad)
        check(f"tolak rusak {bad!r}", False)
    except ValueError:
        check(f"tolak rusak {bad!r}", True)

# cari otomatis: mock Google, kodiak tidak ada Beta -> jatuh ke grizzly
def fake_http(url, referer=None):
    if url == "https://flash.android.com":
        return '<body data-client-config=x;TESTKEY&y>'
    if "kodiak_beta" in url:
        return '{"builds":[]}'
    return json.dumps({"builds": [{
        "buildId": "17161117", "releaseCandidateName": "DP11.261109.008.A1",
        "previewMetadata": {"id": "x", "releaseTrackName": "Android 17 QPR3",
                            "releaseTrackVersionName": "Beta 5.1",
                            "active": True, "canary": False}}]})
# regex butuh format persis respons flashstation (tanpa spasi sesudah titik dua beda)
orig = bot._http_get_text
bot._http_get_text = lambda url, referer=None: (
    '<body data-client-config=x;TESTKEY&y>' if url == "https://flash.android.com"
    else '{"builds":[]}' if "kodiak_beta" in url else
    '{"buildId":"17161117","releaseCandidateName":"DP11.261109.008.A1",'
    '"previewMetadata":{"id":"x","releaseTrackName":"Android 17 QPR3",'
    '"releaseTrackVersionName":"Beta 5.1","active":true,"canary":false}}')
try:
    fields, track = bot._find_usable_pif()
    check("otomatis jatuh ke model berikutnya", fields["DEVICE"] == "grizzly")
    check("otomatis fingerprint benar",
          fields["FINGERPRINT"].startswith("google/grizzly_beta/grizzly:17/DP11."))
    fields2, _ = bot._find_usable_pif("grizzly")
    check("pilih device langsung", fields2["MODEL"] == "Pixel 11 Pro")
    try:
        bot._find_usable_pif("ngawur")
        check("model ngawur ditolak", False)
    except RuntimeError:
        check("model ngawur ditolak", True)
finally:
    bot._http_get_text = orig

# kirim file decode lewat handler palsu
class FakeChat:
    type = "private"
    async def send_action(self, *a, **k): pass
class FakeMsg:
    def __init__(self):
        self.chat = FakeChat(); self.replies = []; self.docs = []
    async def reply_text(self, t, **k): self.replies.append(t)
    async def reply_document(self, document, filename=None, caption=None, **k):
        self.docs.append((filename, document.read().decode()))
msg = FakeMsg()
ok = asyncio.run(bot._send_pif_decoded(msg, EXAMPLE, dev=True))
check("kirim decode sukses", ok and [d[0] for d in msg.docs] == ["pif.prop", "pif.json"])
check("file prop terkirim persis", msg.docs[0][1] == EXAMPLE)
check("ringkasan ada model", "Pixel 11 Pro XL" in msg.replies[0])

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
