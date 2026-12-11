"""Harness fokus: hapus otomatis pesan bot + smoke test handler (arkael-keyboxer)."""
import asyncio
import io
import json
import sys
import tempfile
import types
import urllib.error
import urllib.request
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="test_kb_ad_"))
passed = 0
failed = 0


def check(name, ok):
    global passed, failed
    if ok:
        passed += 1
        print("PASS", name)
    else:
        failed += 1
        print("FAIL", name)


class FakeButton:
    def __init__(self, text, callback_data=None):
        self.text = text
        self.callback_data = callback_data


class FakeMarkup:
    def __init__(self, inline_keyboard):
        self.inline_keyboard = inline_keyboard


class ChatAction:
    UPLOAD_DOCUMENT = "upload_document"
    TYPING = "typing"


class _SentMsg:
    def __init__(self, chat_id, message_id):
        self.chat_id = chat_id
        self.message_id = message_id


class _RichFakeBot:
    def __init__(self):
        self.deleted = []
        self._next = 100

    async def send_message(self, chat_id, text, **k):
        self._next += 1
        return _SentMsg(chat_id, self._next)

    async def send_photo(self, chat_id, photo, **k):
        self._next += 1
        return _SentMsg(chat_id, self._next)

    async def send_document(self, chat_id, document, **k):
        self._next += 1
        return _SentMsg(chat_id, self._next)

    async def send_video(self, chat_id, video, **k):
        self._next += 1
        return _SentMsg(chat_id, self._next)

    async def send_audio(self, chat_id, audio, **k):
        self._next += 1
        return _SentMsg(chat_id, self._next)

    async def edit_message_text(self, text, chat_id=None, message_id=None, **k):
        return _SentMsg(chat_id, message_id)

    async def edit_message_caption(self, chat_id=None, message_id=None, **k):
        return True

    async def delete_message(self, chat_id, message_id):
        self.deleted.append((chat_id, message_id))

    async def get_file(self, file_id):
        return _FakeTGFile(KEYBOX_XML)

    async def set_my_commands(self, commands, scope=None):
        pass


class _FakeTGFile:
    def __init__(self, data):
        self._data = data

    async def download_as_bytearray(self):
        return bytearray(self._data)


class FakeChat:
    def __init__(self, type="private", title=""):
        self.id = 1
        self.type = type
        self.title = title

    async def send_action(self, *a, **k):
        pass


class FakeUser:
    def __init__(self, uid, full_name="User", username=None, first_name=None):
        self.id = uid
        self.full_name = full_name
        self.first_name = first_name or full_name
        self.username = username


class FakeMsg:
    def __init__(self, user, bot, text=None, entities=None, chat_type="private",
                 reply_to_message=None, document=None):
        self.from_user = user
        self.text = text
        self.entities = entities or []
        self.reply_to_message = reply_to_message
        self.document = document
        self.chat = FakeChat(chat_type)
        self.chat_id = 1
        self._bot = bot
        self.replies = []
        self.markups = []
        self.documents = []

    async def reply_text(self, text, **k):
        self.replies.append(text)
        self.markups.append(k.get("reply_markup"))
        return await self._bot.send_message(self.chat_id, text, **k)

    async def reply_document(self, document, filename=None, caption=None, **k):
        data = document.read() if hasattr(document, "read") else b""
        self.documents.append((filename, caption, data))
        return await self._bot.send_document(self.chat_id, document,
                                             filename=filename, caption=caption, **k)

    async def edit_text(self, *a, **k):
        pass

    async def delete(self):
        pass


class FakeQuery:
    def __init__(self, data, user, message, bot):
        self.data = data
        self.from_user = user
        self.message = message
        self._bot = bot
        self.answered = None
        self.edits = []

    async def answer(self, text=None, **k):
        self.answered = text

    async def edit_message_text(self, text, **k):
        self.edits.append(text)
        return await self._bot.edit_message_text(
            text, chat_id=self.message.chat_id, message_id=1, **k)


class FakeCtx:
    def __init__(self, bot=None, args=None):
        self.bot = bot or _RichFakeBot()
        self.args = args or []


class FakeUpdate:
    def __init__(self, message=None, callback_query=None):
        self.message = message
        self.callback_query = callback_query


class FakeBotCommand:
    def __init__(self, command, description):
        self.command = command
        self.description = description


class FakeBotCommandScopeChat:
    def __init__(self, chat_id):
        self.chat_id = chat_id


class FakeBadRequest(Exception):
    pass


# --- stub modul telegram ---
telegram = types.ModuleType("telegram")
telegram.InlineKeyboardButton = FakeButton
telegram.InlineKeyboardMarkup = FakeMarkup
telegram.Update = FakeUpdate
telegram.BotCommand = FakeBotCommand
telegram.BotCommandScopeChat = FakeBotCommandScopeChat
telegram.Bot = _RichFakeBot
sys.modules["telegram"] = telegram

telegram_constants = types.ModuleType("telegram.constants")
telegram_constants.ChatAction = ChatAction
sys.modules["telegram.constants"] = telegram_constants

telegram_error = types.ModuleType("telegram.error")
telegram_error.BadRequest = FakeBadRequest
sys.modules["telegram.error"] = telegram_error


class _Filters:
    TEXT = "text"
    COMMAND = "command"
    PHOTO = "photo"

    class Document:
        ALL = "document"

    def __and__(self, other):
        return self

    def __invert__(self):
        return self


telegram_ext = types.ModuleType("telegram.ext")
telegram_ext.Application = object
telegram_ext.CallbackQueryHandler = object
telegram_ext.CommandHandler = object
telegram_ext.ContextTypes = types.SimpleNamespace(DEFAULT_TYPE=object)
telegram_ext.MessageHandler = object
telegram_ext.filters = _Filters()
sys.modules["telegram.ext"] = telegram_ext

sys.path.insert(0, "/home/hatch/workspace/arkael-keyboxer")
import os
os.environ["ADMIN_ID"] = "8575335581"
os.environ["TELEGRAM_BOT_TOKEN"] = "test-token"
import bot

bot.DATA_FILE = TMP / "usage.json"
bot._DATA = bot._load_data()

KEYBOX_XML = (
    b'<?xml version="1.0"?>\n<!-- Keybox ID: #353 | Status: STRONG -->\n'
    b'<AndroidKeybox><Key algorithm="ecdsa"></Key></AndroidKeybox>'
)
STATUS_JSON = {
    "status": "strong", "strong_count": 8, "device_count": 0,
    "banned_count": 0, "total_keys": 8,
    "last_updated": "2026-12-11T09:31:38.599Z",
    "keyboxes": [
        {"id": 353, "device_id": "92f1f5a75e6cc29efd79af6682bdbba7",
         "status": "strong", "profile": "rkp",
         "uploaded_at": "2026-12-10T08:35:48.889Z", "algorithms": ["ecdsa"]},
    ],
}


class _FakeResp:
    def __init__(self, status, payload):
        self.status = status
        self.payload = payload

    def read(self):
        return self.payload

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _fake_urlopen(req, timeout=None):
    url = req.full_url if hasattr(req, "full_url") else str(req)
    if url.endswith("/api/status"):
        return _FakeResp(200, json.dumps(STATUS_JSON).encode())
    if "/api/download" in url:
        return _FakeResp(200, KEYBOX_XML)
    return _FakeResp(404, b"")


_orig_urlopen = urllib.request.urlopen
urllib.request.urlopen = _fake_urlopen


async def run_tests():
    dev = FakeUser(8575335581, "Dev")
    user = FakeUser(444, "Pembeli", username="pembeli", first_name="Pembeli")
    fb = _RichFakeBot()

    # --- mesin hapus otomatis ---
    check("auto-delete default 5 menit", bot.AUTO_DELETE_SECONDS == 300)
    bot._install_autodelete(types.SimpleNamespace(bot=fb))
    recorded = []
    orig_schedule = bot._schedule_delete

    def _rec(b, c, m, delay=bot.AUTO_DELETE_SECONDS):
        recorded.append((c, m, delay))

    bot._schedule_delete = _rec
    await fb.send_message(1, "halo")
    check("wrap send jadwalkan hapus 300s", recorded == [(1, 101, 300)])
    recorded.clear()
    await fb.send_photo(1, b"x")
    check("wrap send_photo jadwalkan hapus", recorded == [(1, 102, 300)])
    recorded.clear()
    with bot._keep_message():
        await fb.send_message(1, "penting")
    check("keep_message lewati jadwal", recorded == [])
    recorded.clear()
    await fb.edit_message_text("baru", chat_id=1, message_id=101)
    check("wrap edit jadwalkan hapus ulang", recorded == [(1, 101, 300)])
    recorded.clear()
    await fb.edit_message_caption(chat_id=1, message_id=101)
    check("wrap edit caption True pakai kwargs", recorded == [(1, 101, 300)])
    bot._schedule_delete = orig_schedule

    fb2 = _RichFakeBot()
    bot._schedule_delete(fb2, 7, 55, delay=0.01)
    await asyncio.sleep(0.05)
    check("delete_message dipanggil setelah delay", (7, 55) in fb2.deleted)
    check("registry bersih setelah hapus", (7, 55) not in bot._DELETE_TASKS)
    bot._schedule_delete(fb2, 7, 56, delay=10)
    old_task = bot._DELETE_TASKS[(7, 56)][1]
    bot._schedule_delete(fb2, 7, 56, delay=0.01)
    await asyncio.sleep(0)
    check("edit batalkan timer lama", old_task.cancelled())
    await asyncio.sleep(0.05)
    check("timer baru hapus pesan", (7, 56) in fb2.deleted)
    bot._schedule_delete(fb2, 7, 57, delay=0)
    check("delay 0 tidak jadwalkan", (7, 57) not in bot._DELETE_TASKS)

    class _Ctx:
        def __init__(self, error):
            self.error = error

    await bot._error_handler(None, _Ctx(FakeBadRequest("Message to edit not found")))
    check("error handler abaikan pesan terhapus", True)
    await bot._error_handler(None, _Ctx(ValueError("boom")))
    check("error handler error lain tidak crash", True)

    # --- smoke test handler (pastikan edit impor/wiring tidak merusak) ---
    bot._DATA = bot._fresh_data()
    m_s = FakeMsg(dev, fb)
    await bot.cmd_start(FakeUpdate(message=m_s), FakeCtx(bot=fb))
    check("start Dev balas Indonesia", any("Kamu login sebagai Dev" in r for r in m_s.replies))
    m_k = FakeMsg(user, fb)
    await bot.cmd_keybox(FakeUpdate(message=m_k), FakeCtx(bot=fb, args=["rkp"]))
    check("keybox kirim dokumen", len(m_k.documents) == 1
          and m_k.documents[0][0] == "keybox_rkp.xml")
    check("limit berkurang setelah download", bot._downloads_left(444) == 2)
    m_st = FakeMsg(dev, fb)
    await bot.cmd_status(FakeUpdate(message=m_st), FakeCtx(bot=fb))
    check("status tampilkan Strong 8", any("Strong: 8" in r for r in m_st.replies))

    for _, (_, task) in list(bot._DELETE_TASKS.items()):
        task.cancel()


asyncio.run(run_tests())
urllib.request.urlopen = _orig_urlopen
print(f"\n{passed}/{passed + failed} lolos")
