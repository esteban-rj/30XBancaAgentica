import hmac
import os
import re
import secrets
from pathlib import Path

from .channel import AgentReply, Channel, agent_delivery_marker, conversation_session
from .intent import CONTROL, STAGING_COLLECTION_REFERENCE
from .telegram_transport import FILE_ID, TelegramError, positive_id


NUMBER = re.compile(r"[1-9][0-9]{0,15}")
PAIR = re.compile(r"/(?:start|link)\s+([A-Za-z0-9_-]{32})")
BOT_COMMAND = re.compile(r"^/(?:start|link)\b|^start\s+[A-Za-z0-9_-]{32}\b", re.I)
MAC_CONTROLS = "Administra las vinculaciones de Ana de Belo desde la Mac."
PAIRED = "Telegram quedó vinculado a Ana de Belo. Puedes escribirme o enviarme una nota de voz."
INVALID_CODE = "El código de Telegram es inválido o ya venció. Solicita otro en la Mac."
AUDIO_UNAVAILABLE = "No pude descargar esa nota de voz. Envía otra nota o escribe tu solicitud."
INTRO_RECEIPT = "\0telegram.intro"
INVALID_RECEIPT = "\0telegram.invalid"
PAIRED_RECEIPT = "\0telegram.paired."
MASCOT_ANIMATION = Path(__file__).with_name("belocito.gif")


def numeric_id(text):
    return isinstance(text, str) and NUMBER.fullmatch(text) is not None and positive_id(int(text))


def telegram_number(value):
    if positive_id(value):
        return str(value)
    if not numeric_id(value):
        raise ValueError("Use a positive numeric Telegram ID.")
    return value


class TelegramChannel(Channel):
    def __init__(self, ledger, api, bot_id, transcriber=None, agent=None, speaker=None):
        super().__init__(ledger, api, transcriber=transcriber, speaker=speaker, agent=agent)
        self.api = api
        self.bot_id = telegram_number(bot_id)

    def invite_digest(self, profile, user_id, code):
        invitation = f"telegram:invite:{self.bot_id}:{user_id}:{code}".encode("ascii")
        return hmac.digest(bytes.fromhex(profile), invitation, "sha256").hex()

    @staticmethod
    def owner_scope(binding):
        if binding.get("sender") and binding.get("agent_profile"):
            return conversation_session(binding["agent_profile"], binding["generation"])
        return None

    def invite(self, user_id):
        user_id = telegram_number(user_id)
        with self.ledger.transaction() as state:
            binding = state.binding
            owner = self.owner_scope(binding)
            if not owner:
                raise ValueError("Pair the account owner's WhatsApp number on this Mac first.")
            if binding.get("telegram_epoch") and binding.get("telegram_owner") == owner:
                raise ValueError("Unlink the current Telegram chat before issuing a new invitation.")
            code = secrets.token_urlsafe(24)
            state.clear_telegram()
            binding.update(telegram_bot=self.bot_id, telegram_user=user_id, telegram_owner=owner,
                           telegram_digest=self.invite_digest(binding["agent_profile"], user_id, code),
                           telegram_expires=int(self.ledger.clock()) + 600)
        return code

    def unlink(self):
        with self.ledger.transaction() as state:
            state.clear_telegram()

    def session(self, binding):
        return self.paired_session(binding, self.bot_id)

    @staticmethod
    def paired_session(binding, bot_id):
        if (not binding.get("telegram_owner") or binding["telegram_owner"] != TelegramChannel.owner_scope(binding)
                or not binding.get("telegram_user")
                or not bot_id or binding.get("telegram_bot") != bot_id or not binding.get("telegram_link_message")
                or not binding.get("telegram_epoch")):
            return None
        scope = f"{binding['generation']}:telegram:{binding['telegram_epoch']}"
        return conversation_session(binding["agent_profile"], scope)

    def notification_target(self, state):
        session = self.session(state.binding)
        if session and state.binding.get("belo_connector"):
            return state.binding["telegram_user"], session
        return None

    def start_receipt(self, state, user_id, number, command, event):
        binding = state.binding
        if command == "/start":
            session = self.session(binding)
            if user_id == binding.get("telegram_user") and session:
                return PAIRED_RECEIPT + agent_delivery_marker(session, event)
            return INTRO_RECEIPT
        match = PAIR.fullmatch(command)
        if (match and binding.get("telegram_owner") and binding["telegram_owner"] == self.owner_scope(binding)
                and binding.get("telegram_digest")
                and self.bot_id == binding.get("telegram_bot") and user_id == binding.get("telegram_user")
                and self.ledger.clock() < binding["telegram_expires"]
                and hmac.compare_digest(binding["telegram_digest"],
                                        self.invite_digest(binding["agent_profile"], user_id, match[1]))):
            binding.update(telegram_epoch=secrets.token_hex(32), telegram_link_message=number,
                           telegram_digest=None, telegram_expires=None)
            return PAIRED_RECEIPT + agent_delivery_marker(self.session(binding), event)
        return INVALID_RECEIPT

    def handle(self, event, *, signed_timestamp=None):
        user_id = event.get("from")
        message_id = event.get("id")
        kind = event.get("type")
        if (not numeric_id(user_id)
                or not isinstance(message_id, str) or kind not in ("text", "audio") or not isinstance(event.get(kind), dict)):
            return
        address = f"telegram:{self.bot_id}:{user_id}"
        sequence = message_id.removeprefix(address + ":")
        if sequence == message_id or not numeric_id(sequence):
            return
        number = int(sequence)
        with self.delivery_locks[hash(message_id) % len(self.delivery_locks)]:
            text = event[kind].get("body") if kind == "text" else None
            command = text.strip() if isinstance(text, str) else ""
            if re.match(r"^/(?:start|link)(?:\s|$)", command):
                self.deliver_start(event, address, user_id, message_id, number, command)
            else:
                self.deliver_private(event, address, user_id, message_id, number)

    def deliver_start(self, event, address, user_id, message_id, number, command):
        with self.ledger.transaction(message_id) as state:
            if state.delivery is None:
                receipt = self.start_receipt(state, user_id, number, command, event)
                state.delivery = {"sender": address, "reply": receipt, "generation": state.binding["generation"]}
        with self.ledger.transaction(message_id) as state:
            if state.delivery["sender"] != address or state.delivery["generation"] != state.binding["generation"]:
                return
            receipt = state.delivery["reply"]
            if receipt == INTRO_RECEIPT:
                reply = (f"Tu ID de Telegram es {user_id}. En la Mac, genera un código para ese ID "
                         "y envía /start CÓDIGO en este chat privado.")
            elif receipt == INVALID_RECEIPT:
                reply = INVALID_CODE
            else:
                session = self.session(state.binding)
                if (not session or state.binding["telegram_user"] != user_id
                        or receipt != PAIRED_RECEIPT + agent_delivery_marker(session, event)):
                    return
                reply = PAIRED
            public_prompt = (receipt in (INTRO_RECEIPT, INVALID_RECEIPT)
                             and (state.binding.get("telegram_user") != user_id or not self.session(state.binding)))
            self.send_receipt(state, user_id, reply, public_prompt=public_prompt)

    def deliver_private(self, event, address, user_id, message_id, number):
        animation = event["type"] == "text" and event["text"].get("body") in ("/ana", "/belocito")
        reply = None
        with self.ledger.transaction(message_id) as state:
            if state.delivery and (state.delivery["sender"] != address or state.delivery["reply"] is None):
                return
            binding = state.binding
            session = self.session(binding)
            if not session or user_id != binding["telegram_user"] or number <= binding["telegram_link_message"]:
                return
            marker = agent_delivery_marker(session, event)
            if state.delivery is None:
                if not animation:
                    reply = self.private_reply(state, event, message_id, session, retry=False)
                state.delivery = {"sender": address, "reply": marker, "generation": binding["generation"]}
                binding["telegram_activity"] = (binding.get("telegram_activity") or 0) + 1
            elif state.delivery["reply"] != marker:
                return
        with self.ledger.transaction(message_id) as state:
            if (state.delivery["reply"] != marker or state.delivery["generation"] != state.binding["generation"]
                    or self.session(state.binding) != session or state.binding["telegram_user"] != user_id):
                return
            if animation:
                try:
                    state.check()
                    self.api.send_animation(user_id, MASCOT_ANIMATION.read_bytes())
                except TelegramError as error:
                    if not error.permanent:
                        raise
                state.delivery["reply"] = None
                return
            voice = reply is not None and event["type"] == "audio"
            if reply is None:
                reply = self.private_reply(state, event, message_id, session, retry=True)
            self.send_receipt(state, user_id, reply, voice=voice)

    def send_receipt(self, state, user_id, reply, *, public_prompt=False, voice=False):
        try:
            self.send_reply(user_id, reply, state.check, voice=voice)
        except TelegramError as error:
            rate_limited_prompt = public_prompt and error.operation == "sendMessage" and error.status == 429
            if not error.permanent and not rate_limited_prompt:
                raise
        state.delivery["reply"] = None

    def private_reply(self, state, event, message_id, session, *, retry):
        kind = event["type"]
        if kind == "audio":
            try:
                content, error = self.transcribe(event["audio"], FILE_ID)
            except TelegramError as error:
                if error.permanent:
                    return AUDIO_UNAVAILABLE
                raise
            if error:
                return error
        else:
            content = event["text"].get("body")
        if not isinstance(content, str) or not content.strip() or len(content) > 4096:
            return "Escribe tu solicitud o envía una nota de voz."
        content = content.strip()
        controls = STAGING_COLLECTION_REFERENCE.sub("collection", content) if os.getenv("BANK_ENVIRONMENT") == "staging" else content
        if CONTROL.search(controls) or BOT_COMMAND.match(content):
            return MAC_CONTROLS
        if self.agent is None:
            return "Ana de Belo no está disponible. Intenta más tarde."
        reply = self.conversation_reply(state, state.binding["sender"], message_id, kind, content,
                                        session=session, retry=retry)
        return reply.text if isinstance(reply, AgentReply) else reply
