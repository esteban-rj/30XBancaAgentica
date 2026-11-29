import fcntl
import http.client
import json
import os
import re
import secrets
import sqlite3
import subprocess
import time
from contextlib import closing, contextmanager
from pathlib import Path


HOST = "api.telegram.org"
POLL_TIMEOUT = 25
UPDATE_RETENTION = 24 * 60 * 60
ERROR_REPORT_INTERVAL = 60
MAX_API_BODY = 2 * 1024 * 1024
MAX_VOICE_BODY = 16 * 1024 * 1024
FILE_ID = re.compile(r"[A-Za-z0-9_-]{1,512}")
FILE_PATH_SEGMENT = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,127}")
UNSUPPORTED_MESSAGE_FIELDS = {
    "business_connection_id", "edit_date", "forward_origin", "forward_date", "forward_from",
    "forward_from_chat", "forward_from_message_id", "forward_sender_name", "forward_signature",
    "guest_query_id", "is_automatic_forward", "is_from_offline", "is_topic_message", "message_thread_id",
    "sender_chat", "via_bot",
}


def positive_id(value):
    return type(value) is int and 0 < value < 2 ** 52


class TelegramError(OSError):
    def __init__(self, operation, *, status=None, retry_after=None, permanent=False):
        super().__init__(f"Telegram {operation} was not confirmed.")
        self.operation = operation
        self.status = status
        self.retry_after = retry_after
        self.permanent = permanent


def decode_response(raw):
    try:
        result = json.loads(raw)
    except (ValueError, RecursionError):
        return {}
    return result if isinstance(result, dict) else {}


def api_error(operation, status, response):
    code = response.get("error_code")
    if status == 200 and type(code) is int and 400 <= code <= 599:
        status = code
    parameters = response.get("parameters")
    retry_after = parameters.get("retry_after") if isinstance(parameters, dict) else None
    if type(retry_after) is not int or not 0 < retry_after < 2 ** 31:
        retry_after = None
    permanent = ((operation in ("sendMessage", "sendVoice", "sendAnimation") and status in (400, 403, 413)) or
                 (operation == "getFile" and status in (400, 413)) or
                 (operation == "download" and (300 <= status < 400 or status in (400, 403, 404, 410, 413))))
    return TelegramError(operation, status=status, retry_after=retry_after, permanent=permanent)


def private_chat_id(value):
    if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,15}", value):
        value = int(value)
    return value if positive_id(value) else None


class TelegramAPI:
    def __init__(self, token):
        if not isinstance(token, str) or not re.fullmatch(r"[0-9]{1,16}:[A-Za-z0-9_-]{1,128}", token):
            raise ValueError("Invalid Telegram bot token format.")
        self._token = token

    def _request(self, operation, path, data, *, timeout, limit, content_type="application/json"):
        method = "GET" if data is None else "POST"
        headers = {} if data is None else {"Content-Type": content_type}
        try:
            with closing(http.client.HTTPSConnection(HOST, timeout=timeout)) as conn:
                conn.request(method, path, data, headers)
                with conn.getresponse() as response:
                    status = response.status
                    length = response.length
                    bound = limit if status == 200 else min(limit, MAX_API_BODY)
                    raw = response.read(bound + 1) if length is None or length <= bound else None
        except (OSError, http.client.HTTPException, ValueError):
            pass
        else:
            if raw is None or len(raw) > bound:
                raise TelegramError(operation, status=status, permanent=operation == "download" and status == 200)
            if length is None or len(raw) == length:
                return status, raw
        raise TelegramError(operation)

    def _call(self, operation, payload, *, timeout=12):
        return self._post(operation, json.dumps(payload).encode(), timeout=timeout)

    def _post(self, operation, body, *, timeout=12, content_type="application/json"):
        status, raw = self._request(operation, f"/bot{self._token}/{operation}", body, timeout=timeout,
                                    limit=MAX_API_BODY, content_type=content_type)
        result = decode_response(raw)
        if status == 200 and result.get("ok") is True and "result" in result:
            return result["result"]
        raise api_error(operation, status, result)

    def identify(self):
        bot = self._call("getMe", {})
        if not isinstance(bot, dict) or not positive_id(bot.get("id")) or bot.get("is_bot") is not True:
            raise TelegramError("getMe")
        username = bot.get("username")
        if not isinstance(username, str) or not re.fullmatch(r"[A-Za-z0-9_]{1,32}", username):
            raise TelegramError("getMe")
        return {"id": bot["id"], "username": username}

    def updates(self, offset):
        if type(offset) is not int or not 0 <= offset <= 2 ** 52:
            raise ValueError("Invalid Telegram update offset.")
        updates = self._call("getUpdates", {"offset": offset, "timeout": POLL_TIMEOUT,
                                             "limit": 20, "allowed_updates": ["message"]},
                             timeout=POLL_TIMEOUT + 10)
        if not isinstance(updates, list) or not all(isinstance(update, dict) and positive_id(update.get("update_id"))
                                                    for update in updates):
            raise TelegramError("getUpdates")
        return updates

    def send(self, chat_id, text):
        chat_id = private_chat_id(chat_id)
        if (chat_id is None or not isinstance(text, str) or not 0 < len(text.strip())
                or len(text) > 4096 or "\x00" in text):
            raise TelegramError("sendMessage", permanent=True)
        result = self._call("sendMessage", {"chat_id": chat_id, "text": text, "protect_content": True,
                                             "link_preview_options": {"is_disabled": True}})
        return self._confirm_message("sendMessage", chat_id, result)

    def send_voice(self, chat_id, audio):
        if not isinstance(audio, bytes) or not audio.startswith(b"OggS"):
            raise TelegramError("sendVoice", permanent=True)
        return self._send_media("sendVoice", chat_id, "voice", "reply.ogg", "audio/ogg", audio)

    def send_animation(self, chat_id, gif):
        if not isinstance(gif, bytes) or not gif.startswith((b"GIF87a", b"GIF89a")):
            raise TelegramError("sendAnimation", permanent=True)
        return self._send_media("sendAnimation", chat_id, "animation", "ana-de-belo.gif", "image/gif", gif)

    def _send_media(self, operation, chat_id, field, filename, mime_type, data):
        chat_id = private_chat_id(chat_id)
        if chat_id is None or not isinstance(data, bytes) or not 0 < len(data) <= MAX_VOICE_BODY:
            raise TelegramError(operation, permanent=True)
        boundary = "telegram-" + secrets.token_hex(16)
        parts = [
            f'Content-Disposition: form-data; name="chat_id"\r\n\r\n{chat_id}'.encode(),
            b'Content-Disposition: form-data; name="protect_content"\r\n\r\ntrue',
            (f'Content-Disposition: form-data; name="{field}"; filename="{filename}"\r\n'
             f"Content-Type: {mime_type}\r\n\r\n").encode() + data,
        ]
        marker = b"--" + boundary.encode()
        body = b"".join(marker + b"\r\n" + part + b"\r\n" for part in parts) + marker + b"--\r\n"
        result = self._post(operation, body, content_type="multipart/form-data; boundary=" + boundary)
        return self._confirm_message(operation, chat_id, result)

    def _confirm_message(self, operation, chat_id, result):
        chat = result.get("chat") if isinstance(result, dict) else None
        if (not isinstance(chat, dict) or chat.get("type") != "private" or not positive_id(chat.get("id"))
                or chat["id"] != chat_id or not positive_id(result.get("message_id"))):
            raise TelegramError(operation)
        return True

    def audio(self, file_id):
        if not isinstance(file_id, str) or not FILE_ID.fullmatch(file_id):
            raise TelegramError("getFile", permanent=True)
        result = self._call("getFile", {"file_id": file_id})
        path = result.get("file_path") if isinstance(result, dict) else None
        if (not isinstance(path, str) or not 0 < len(path) <= 512
                or not all(FILE_PATH_SEGMENT.fullmatch(part) for part in path.split("/"))):
            raise TelegramError("getFile", permanent=True)
        size = result.get("file_size")
        if size is not None and (type(size) is not int or not 0 < size <= MAX_VOICE_BODY):
            raise TelegramError("getFile", permanent=True)
        status, audio = self._request("download", f"/file/bot{self._token}/{path}", None,
                                      timeout=20, limit=MAX_VOICE_BODY)
        if status != 200:
            raise api_error("download", status, decode_response(audio))
        if not audio.startswith(b"OggS"):
            raise TelegramError("download", permanent=True)
        return audio


def telegram_event(bot_id, update):
    if update.keys() != {"update_id", "message"}:
        return None
    message = update["message"]
    if not isinstance(message, dict) or not UNSUPPORTED_MESSAGE_FIELDS.isdisjoint(message):
        return None
    for name in ("entities", "caption_entities"):
        entities = message.get(name, [])
        if not isinstance(entities, list) or any(not isinstance(entity, dict) or entity.get("type") == "bank_card_number"
                                                for entity in entities):
            return None
    chat, sender = message.get("chat"), message.get("from")
    message_id, timestamp = message.get("message_id"), message.get("date")
    if not isinstance(chat, dict) or chat.get("type") != "private" or not isinstance(sender, dict):
        return None
    chat_id, sender_id = chat.get("id"), sender.get("id")
    if (not all(positive_id(value) for value in (chat_id, sender_id, message_id, timestamp))
            or chat_id != sender_id or sender_id == bot_id or sender.get("is_bot") is not False):
        return None
    event = {"from": str(sender_id), "id": f"telegram:{bot_id}:{chat_id}:{message_id}", "timestamp": str(timestamp)}
    body = message.get("text")
    if isinstance(body, str) and 0 < len(body) <= 4096 and "\x00" not in body:
        return {**event, "type": "text", "text": {"body": body}}
    voice = message.get("voice")
    if isinstance(voice, dict):
        file_id = voice.get("file_id")
        mime = voice.get("mime_type", "audio/ogg")
        if (isinstance(file_id, str) and FILE_ID.fullmatch(file_id) and isinstance(mime, str)
                and mime.partition(";")[0].strip().lower() == "audio/ogg"):
            return {**event, "type": "audio", "audio": {"id": file_id, "mime_type": "audio/ogg"}}
    return None


class TelegramOffset:
    def __init__(self, path, bot_id, clock):
        self.path = path
        self.bot_id = bot_id
        self.clock = clock
        with closing(sqlite3.connect(path, timeout=10)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS telegram_offsets (
                bot_id INTEGER PRIMARY KEY, next_update INTEGER NOT NULL, processed_at INTEGER NOT NULL
            )""")

    def read(self):
        with closing(sqlite3.connect(self.path, timeout=10)) as db:
            row = db.execute("SELECT next_update, processed_at FROM telegram_offsets WHERE bot_id=?",
                             (self.bot_id,)).fetchone()
        return row[0] if row and 0 <= self.clock() - row[1] < UPDATE_RETENTION else 0

    def advance(self, offset):
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.execute("""INSERT INTO telegram_offsets(bot_id, next_update, processed_at) VALUES (?, ?, ?)
                       ON CONFLICT(bot_id) DO UPDATE SET next_update=excluded.next_update,
                       processed_at=excluded.processed_at""", (self.bot_id, offset, int(self.clock())))


@contextmanager
def poller_lock(path, bot_id):
    lock_path = f"{Path(path).resolve()}-telegram-{bot_id}.lock"
    fd = os.open(lock_path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("A Telegram poller is already running for this bot.") from None
        yield


def run_poll(api, bot_id, ledger, process, *, stop=None, wait=time.sleep, clock=time.time, on_poll=None, audit=None):
    if not positive_id(bot_id):
        raise ValueError("Invalid Telegram bot ID.")
    stopped = stop if stop is not None else lambda: False
    last_error = None
    last_report_at = 0

    def report(error, operation):
        nonlocal last_error, last_report_at
        if audit is None:
            return
        status = 0
        if isinstance(error, TelegramError):
            if error.operation in ("getUpdates", "getFile", "download", "sendMessage", "sendVoice", "sendAnimation"):
                operation = error.operation
            if type(error.status) is int and 100 <= error.status <= 599:
                status = error.status
        fault = operation, status
        now = clock()
        if fault != last_error or abs(now - last_report_at) >= ERROR_REPORT_INTERVAL:
            audit("telegram_poll_error", operation=operation, status=status)
            last_error, last_report_at = fault, now

    with poller_lock(ledger.path, bot_id):
        state = TelegramOffset(ledger.path, bot_id, clock)
        backoff = 1
        while not stopped():
            operation = "offset"
            try:
                offset = state.read()
                operation = "getUpdates"
                updates = api.updates(offset)
                if stopped():
                    return
                if on_poll:
                    on_poll()
                for update in sorted(updates, key=lambda item: item["update_id"]):
                    if stopped():
                        return
                    update_id = update["update_id"]
                    if update_id < offset:
                        continue
                    event = telegram_event(bot_id, update)
                    if event:
                        operation = "processUpdate"
                        try:
                            process(event)
                        except TelegramError as error:
                            if not error.permanent:
                                raise
                            report(error, operation)
                    offset = update_id + 1
                    operation = "offset"
                    state.advance(offset)
                    if on_poll:
                        on_poll()
                    backoff = 1
            except (OSError, http.client.HTTPException, sqlite3.Error, subprocess.SubprocessError, ValueError) as error:
                report(error, operation)
                delay = error.retry_after if isinstance(error, TelegramError) else None
                if not stopped():
                    wait(max(backoff, delay or 0))
                backoff = min(backoff * 2, 30)
            else:
                backoff = 1
