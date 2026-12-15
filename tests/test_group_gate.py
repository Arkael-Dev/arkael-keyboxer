"""Tes gerbang grup: bot tidak spam file/teks pif tanpa tag di grup."""
import asyncio
import os
import sys
import types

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

BOT = types.SimpleNamespace(username="Arkaelkeyboxer_bot", id=999)
USER = types.SimpleNamespace(id=123, username="orang", first_name="Orang")

class FakeChat:
    def __init__(self, type="supergroup"):
        self.type = type
        self.id = -1001
    async def send_action(self, *a, **k): pass

class FakeDoc:
    def __init__(self, file_name="pif.prop", file_size=760):
        self.file_name = file_name
        self.file_size = file_size
        self.file_id = "fid"

class FakeMsg:
    def __init__(self, chat_type="supergroup", text=None, caption=None,
                 document=None, reply_to_message=None):
        self.chat = FakeChat(chat_type)
        self.from_user = USER
        self.text = text
        self.caption = caption
        self.document = document
        self.entities = []
        self.caption_entities = []
        self.reply_to_message = reply_to_message
        self.replies = []
        self.docs = []
    async def reply_text(self, t, **k): self.replies.append(t)
    async def reply_document(self, document, filename=None, caption=None, **k):
        self.docs.append(filename)

class FakeFile:
    async def download_as_bytearray(self):
        return bytearray(PIF.encode())

class FakeBot:
    username = "Arkaelkeyboxer_bot"
    id = 999
    async def get_file(self, fid): return FakeFile()

CTX = types.SimpleNamespace(bot=FakeBot())

PIF = """MANUFACTURER=Google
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
"""

def run_doc(msg):
    asyncio.run(bot.handle_document(types.SimpleNamespace(message=msg), CTX))
    return msg

def run_text(msg):
    asyncio.run(bot.handle_text(types.SimpleNamespace(message=msg), CTX))
    return msg

# 1. File pif biasa di grup, caption nama file saja -> diam (kasus screenshot)
m = run_doc(FakeMsg(caption="pif.prop", document=FakeDoc("pif.prop")))
check("grup file pif tanpa tag diam", not m.replies and not m.docs)
m = run_doc(FakeMsg(caption="pif.json", document=FakeDoc("pif.json")))
check("grup file pif.json tanpa tag diam", not m.replies and not m.docs)
m = run_doc(FakeMsg(document=FakeDoc("pif.prop")))
check("grup file pif tanpa caption diam", not m.replies and not m.docs)

# 2. File pif di grup ditag di caption -> ditanggapi
m = run_doc(FakeMsg(caption="@Arkaelkeyboxer_bot", document=FakeDoc()))
check("grup file pif ditag ditanggapi", m.docs == ["pif.prop", "pif.json"])

# 3. File pif di grup membalas pesan bot -> ditanggapi
replied = types.SimpleNamespace(from_user=types.SimpleNamespace(id=999))
m = run_doc(FakeMsg(document=FakeDoc(), reply_to_message=replied))
check("grup file pif reply bot ditanggapi", m.docs == ["pif.prop", "pif.json"])

# 4. File pif di grup caption command -> ditanggapi
m = run_doc(FakeMsg(caption="/pif", document=FakeDoc()))
check("grup file pif caption /pif ditanggapi", m.docs == ["pif.prop", "pif.json"])

# 5. Teks pif biasa di grup tanpa tag -> diam
m = run_text(FakeMsg(text=PIF))
check("grup teks pif tanpa tag diam", not m.replies and not m.docs)

# 6. Teks pif di grup ditag -> decode
m = run_text(FakeMsg(text="@Arkaelkeyboxer_bot\n" + PIF))
check("grup teks pif ditag ditanggapi", m.docs == ["pif.prop", "pif.json"])

# 7. Chat pribadi file/teks pif tetap seperti sekarang
m = run_doc(FakeMsg(chat_type="private", document=FakeDoc()))
check("privat file pif ditanggapi", m.docs == ["pif.prop", "pif.json"])
m = run_text(FakeMsg(chat_type="private", text=PIF))
check("privat teks pif ditanggapi", m.docs == ["pif.prop", "pif.json"])

# 8. Gerbang command
check("command /module di teks grup lolos",
      bot._group_addressed(FakeMsg(text="tolong /module dong"), BOT)[0])
check("command bot lain tidak lolos",
      not bot._group_addressed(FakeMsg(text="/pif@botlain"), BOT)[0])
check("teks biasa grup tidak lolos",
      not bot._group_addressed(FakeMsg(text="halo semua"), BOT)[0])

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
