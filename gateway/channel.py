import hashlib
import hmac
import json
import os
import re
import unicodedata
from dataclasses import dataclass
from http.client import HTTPException
from threading import Lock
from urllib.parse import parse_qs

from banking.balance_data import SYMBOL
from .connector import BalanceConnector
from .linked_balances import LinkedBalanceWindow
from .market import CHART_LINK
from .intent import OPAQUE, REFERENCE_ALIAS, SECRET, STAGING_COLLECTION_URI, STAGING_OPERATION_ID, prepare_message, validate_intent
from .reply_format import reply_format
from .store import SENDER

HELP_ES = "¿Qué necesitas?"
HELP = "What do you need?"
CONNECT_ES = "Para consultar tu saldo, vincula tu cuenta de belo con el comando «conecta belo» de tu Mac."
CONNECT_EN = "To check your balance, link your belo account using the “conecta belo” command from your Mac."
NO_SPEECH = ("No pude reconocer palabras en tu nota de voz. Intenta de nuevo o escribe tu solicitud. "
             "I couldn’t recognize any speech in your voice note. Try again or type your request.")
LINK = "Ask the account owner for a single-use pairing code. Send “link CODE” from the designated number."
PAIRING_PROMPT = "Pide un código de vinculación al titular y envía «vincula CÓDIGO». / " + LINK
MODEL_LINK = re.compile(r"(?i)(?:[a-z][a-z0-9+.-]*://|www\.|\b(?:[a-z0-9-]+\.)+[a-z]{2,63}\b|/approve/)")
BELO_OWNER_LINK = re.compile(r"^http://127\.0\.0\.1:8080/belo/approve/[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$", re.M)
STAGING_OWNER_LINK = re.compile(r"^http://127\.0\.0\.1:18080/belo/approve/" + STAGING_OPERATION_ID + "$", re.M)
STAGING_COLLECTION_LINK = re.compile("^" + re.escape(STAGING_COLLECTION_URI) + STAGING_OPERATION_ID + "$", re.M)
EXPLICIT_LINK = re.compile(r"(?i)(?:[a-z][a-z0-9+.-]*://|www\.|/approve/)")
LIVE_BALANCE_ES = "\0belo.balance.es"
LIVE_BALANCE_EN = "\0belo.balance.en"
LIVE_BTC_ES = "\0belo.balance.btc.es"
LIVE_BTC_EN = "\0belo.balance.btc.en"
LIVE_BALANCE_REQUESTS = {
    LIVE_BALANCE_ES: (True, None), LIVE_BALANCE_EN: (False, None),
    LIVE_BTC_ES: (True, "BTC"), LIVE_BTC_EN: (False, "BTC"),
}
ASSET_REQUEST = re.compile(r"\x00belo\.asset\.(es|en)\.([A-Z0-9]+)")
ASK_ES = "¿Quieres consultar todos tus saldos de belo o el de una moneda en particular?"
ASK_EN = "Would you like your belo balances or the balance of a specific asset?"
PROTECTED = "Guarda tus claves y códigos en privado. / Keep your keys and codes private."
VOICE_TOPIC_ES = "¿Qué quieres que te responda en una nota de voz? Envíame tu pregunta."
VOICE_TOPIC_EN = "What would you like me to answer in a voice note? Send me your question."
OWNER_DECISION = re.compile(r"\b(?:confirmar|confirmo|aprobar|apruebo|aprueba|rechazar|rechazo|rechaza|approve|reject|confirm)\b", re.I)
BTC_NAME = re.compile(r"\b(?:btc|b[. ]+t[. ]+c|be te ce|bitcoins?|bitcoines)\b")
BTC_QUERY_ES = re.compile(
    r"(?:(?:dime|dame|muestrame|consulta|(?:quiero|quisiera) saber|me (?:puedes|podrias) (?:decir|dar)"
    r"|(?:puedes|podrias) (?:decirme|darme)) )?"
    r"(?:(?:(?:cual|cuanto) es )?(?:mi |el )?saldo (?:en |de )?btc"
    r"|cuantos? (?:tengo (?:de saldo )?(?:en |de )?btc|btc tengo)|(?:que|cuanto) saldo tengo en btc)"
    r"(?: en mi (?:cuenta|billetera)(?: de belo)?)?"
)
BTC_QUERY_EN = re.compile(
    r"(?:(?:(?:can|could) you )?(?:show|tell) me )?"
    r"(?:(?:(?:what is|what's) )?(?:my )?(?:btc balance|balance (?:in )?btc)"
    r"|how much (?:btc (?:do i have|i have)|do i have in btc))"
    r"(?: in my (?:belo )?(?:account|wallet))?"
)
QUERY_PUNCTUATION = " \t\r\n.,;:!?¿¡…«»“”‘’\"'()"
QUERY_ACCENTS = str.maketrans("áéíóú’", "aeiou'")


def bitcoin_query(command):
    phrase = unicodedata.normalize("NFC", command).translate(QUERY_ACCENTS)
    phrase = " ".join(phrase.strip(QUERY_PUNCTUATION).split())
    phrase, mentions = BTC_NAME.subn("btc", phrase)
    if not mentions:
        return None
    phrase = re.sub(r"^(?:hola|hi|hey)[ ,¿¡!?.]+", "", phrase)
    phrase = re.sub(r"^(?:por favor|porfa|please)[ ,¿¡!?.]+", "", phrase)
    phrase = re.sub(r"[ ,¿¡!?.]+(?:por favor|porfa|please)$", "", phrase)
    if BTC_QUERY_ES.fullmatch(phrase):
        return LIVE_BTC_ES
    if BTC_QUERY_EN.fullmatch(phrase):
        return LIVE_BTC_EN
    return "ambiguous"


def live_request_for(marker):
    if marker in LIVE_BALANCE_REQUESTS:
        return LIVE_BALANCE_REQUESTS[marker]
    match = ASSET_REQUEST.fullmatch(marker)
    if match and SYMBOL.fullmatch(match[2]) and not match[2].isdigit():
        return match[1] == "es", match[2]
    return None


@dataclass(frozen=True)
class ConversationReply:
    text: str
    voice: bool = False
    private: bool = False


def agent_delivery_marker(profile, event):
    kind = event["type"]
    data = json.dumps([kind, event.get(kind)], sort_keys=True, separators=(",", ":")).encode()
    return "\0belocito." + hmac.new(bytes.fromhex(profile), data, hashlib.sha256).hexdigest()


def conversation_session(profile, generation):
    return hmac.digest(bytes.fromhex(profile), f"belocito:conversation:v1:{generation}".encode("ascii"), "sha256").hex()


def contains_unregistered_links(answer, staging):
    owner_pattern = STAGING_OWNER_LINK if staging else BELO_OWNER_LINK
    remainder, owner_links = owner_pattern.subn("", answer)
    remainder, chart_links = CHART_LINK.subn("", remainder)
    collection_links = 0
    if staging:
        remainder, collection_links = STAGING_COLLECTION_LINK.subn("", remainder)
    check_links = EXPLICIT_LINK if owner_links == 1 else MODEL_LINK
    return (bool(check_links.search(remainder)) or owner_links + chart_links > 1
            or bool(collection_links and (owner_links or chart_links)))


class Channel:
    def __init__(self, ledger, whatsapp, transcriber=None, speaker=None, connector=None, interpreter=None, agent=None):
        self.ledger = ledger
        self.whatsapp = whatsapp
        self.transcriber = transcriber
        self.speaker = speaker
        self.connector = connector if connector is not None else BalanceConnector()
        self.interpreter = interpreter
        self.agent = agent
        self.linked_balances = LinkedBalanceWindow(self.connector)
        self.delivery_locks = tuple(Lock() for _ in range(32))

    def handle(self, event, *, signed_timestamp=None):
        sender = event.get("from")
        message_id = event.get("id")
        if not isinstance(sender, str) or not SENDER.fullmatch(sender):
            return
        if not isinstance(message_id, str) or not 0 < len(message_id) <= 256:
            return
        with self.delivery_locks[hash(message_id) % len(self.delivery_locks)]:
            self.deliver(sender, message_id, event, signed_timestamp)

    def deliver(self, sender, message_id, event, signed_timestamp):
        conversation = None
        with self.ledger.transaction(message_id) as state:
            if state.delivery is None:
                reply = self.reply(state, sender, message_id, event)
                if state.binding.get("sender") == sender:
                    state.record_activity(signed_timestamp, self.ledger.clock())
                if isinstance(reply, ConversationReply):
                    conversation = reply
                    reply = agent_delivery_marker(state.binding["agent_profile"], event) if reply.private else reply.text
                state.delivery = {"sender": sender, "reply": reply, "generation": state.binding.get("generation", 0)}
            elif state.delivery["sender"] != sender:
                return
        with self.ledger.transaction(message_id) as state:
            delivery = state.delivery
            reply = delivery["reply"]
            if reply is None:
                return
            if delivery["generation"] != state.binding.get("generation", 0):
                delivery["reply"] = None
                return
            state.check()
            live_request = live_request_for(reply)
            if reply.startswith("\0belocito."):
                profile = state.binding.get("agent_profile")
                if (not self.agent or not profile or state.binding.get("sender") != sender or
                        not hmac.compare_digest(reply, agent_delivery_marker(profile, event))):
                    return
                if conversation is None:
                    conversation = self.reply(state, sender, message_id, event, retry=True)
                if not isinstance(conversation, ConversationReply) or not conversation.private:
                    return
                state.check()
                reply = conversation.text
            elif reply.startswith("\0") and not live_request:
                delivery["reply"] = None
                return
            if live_request:
                digest = state.binding.get("belo_connector")
                if state.binding.get("sender") != sender or not digest:
                    delivery["reply"] = None
                    return
                balances = self.connector.read(sender, digest)
                reply = live_balance_reply(balances, *live_request)
                state.check()
            self.send_reply(sender, reply, state.check, voice=conversation is not None and conversation.voice)
            delivery["reply"] = None

    def send_reply(self, sender, text, check, *, voice):
        speech = spoken_text(text) if voice and self.speaker else None
        if speech:
            try:
                audio = self.speaker.synthesize(speech)
                check()
                self.whatsapp.send_voice(sender, audio)
                return
            except (OSError, ValueError, HTTPException):
                pass
        check()
        self.whatsapp.send(sender, text)

    def reply(self, state, sender, message_id, event, *, retry=False):
        kind = event.get("type")
        data = event.get(kind) if isinstance(kind, str) else None
        data = data if isinstance(data, dict) else {}
        content = data.get("body") if kind == "text" else None
        content = content.strip() if isinstance(content, str) else ""
        command = content.casefold()
        pair = re.fullmatch(r"(link|vincula)\s+([A-Za-z0-9_-]{32})", content, re.IGNORECASE)
        if pair:
            spanish = pair[1].casefold() == "vincula"
            if state.redeem(sender, pair[2], self.ledger.clock()):
                return ("Tu número quedó vinculado a Beli. Puedes escribirme o enviarme una nota de voz."
                        if spanish else "Your number is linked to Beli. Send me a message or a voice note.")
            return "El código es inválido o ya venció." if spanish else "That pairing code is invalid or has expired."
        if state.binding.get("sender") != sender:
            return PAIRING_PROMPT
        if command in ("disconnect", "desvincula"):
            state.revoke()
            if command == "desvincula":
                return "Este número quedó desvinculado de Beli."
            return "This number has been disconnected from Beli."
        state.check()
        if kind == "audio":
            content, error = self.transcribe(data, r"[0-9]{1,40}")
            if error:
                return error
        if not isinstance(content, str) or not content or len(content) > 4096:
            return HELP_ES + " / " + HELP
        state.check()
        content = content.strip()
        command = content.casefold()
        if command.startswith(("conecta belo", "desconecta belo")):
            if kind == "text" and command == "desconecta belo":
                state.bind_connector(None)
                return "Conector de belo desvinculado. Puedes volver a conectarlo en la Mac para consultar tu cuenta."
            connect = re.fullmatch(r"(?i:conecta belo) ([0-9a-f]{64})", content)
            if kind == "text" and connect:
                state.bind_connector(connect[1])
                return "Conector de belo vinculado. Mantén el conector abierto en tu Mac y envía «saldo»."
            return "Copia y envía como texto el comando «conecta belo» completo que aparece en tu Mac."
        return self.conversation_reply(state, sender, message_id, content, retry=retry)

    def transcribe(self, data, media_pattern):
        if not self.transcriber or not str(data.get("mime_type", "")).lower().startswith("audio/ogg"):
            return None, "Please send your request as text. Escribe tu solicitud. " + HELP
        media_id = data.get("id")
        if not isinstance(media_id, str) or not re.fullmatch(media_pattern, media_id):
            return None, HELP_ES + " / " + HELP
        content = self.transcriber.transcribe(self.whatsapp.audio(media_id))
        if content is None:
            return None, "La transcripción no está disponible. Intenta más tarde o escribe tu solicitud."
        if isinstance(content, str) and not content.strip():
            return None, NO_SPEECH
        return content, None

    def conversation_reply(self, state, sender, message_id, content, *, retry=False, session=None):
        owns_belo = self.agent is not None and bool(state.binding.get("belo_connector"))
        staging = os.getenv("BANK_ENVIRONMENT") == "staging"
        safe_text, private_reference = prepare_message(content, allow_belo_reference=owns_belo,
                                                       allow_staging_collection=staging)
        if safe_text is None:
            return PROTECTED
        request, wants_voice, language = reply_format(content)
        can_speak = wants_voice and self.speaker is not None
        voice = can_speak and not retry
        if not request:
            if not can_speak:
                return HELP_ES if language == "es" else HELP
            return ConversationReply(VOICE_TOPIC_ES if language == "es" else VOICE_TOPIC_EN, voice)
        if request != content:
            safe_text, private_reference = prepare_message(request, allow_belo_reference=owns_belo,
                                                           allow_staging_collection=staging)
            if safe_text is None:
                return PROTECTED
        if self.agent is not None:
            profile = state.binding["agent_profile"]
            profile_key = bytes.fromhex(profile)
            turn = hmac.digest(profile_key, b"turn:" + message_id.encode(), "sha256").hex()
            generation = state.binding.get("generation", 0)
            session = session or conversation_session(profile, generation)
            binding = state.binding.get("belo_connector") or ""
            previous = (sender, binding) if binding and state.binding.get("legacy_connector") == binding else None
            with self.linked_balances.open(turn, previous):
                context = {"session": session}
                if voice:
                    context["voice"] = True
                if retry:
                    context["retry"] = True
                if private_reference:
                    context["private_reference"] = private_reference
                answer = self.agent.respond(safe_text, binding, profile, turn, **context)
            if answer and contains_unregistered_links(answer, staging):
                answer = "Abre la página del titular en la Mac para revisar tus operaciones. / Open the owner page on your Mac to review operations."
                voice = False
            return ConversationReply(answer or ("Beli no pudo responder en este momento. Intenta de nuevo. "
                                               "/ Beli is unavailable. Please try again."), voice, private=True)
        command = request.casefold()
        confirmation = command.strip(QUERY_PUNCTUATION)
        if confirmation in ("sí", "si", "no", "yes") or OWNER_DECISION.search(command):
            english = confirmation == "yes" or re.search(r"\b(?:approve|reject|confirm)\b", command)
            return ("Review the payment and confirm your decision on the authenticated approval page." if english else
                    "Revisa la operación en la página de aprobación e inicia sesión para aprobarla o rechazarla.")
        reply = self.local_conversation_reply(state, command, safe_text, private_reference)
        return ConversationReply(reply, voice)

    def local_conversation_reply(self, state, command, safe_text, private_reference):
        spanish = "¿" in command or bool(re.search(r"\b(paga|pagar|saldo|estado|presupuesto|puedo|cuánto|factura|quiero|tengo|mis)\b", command))
        if self.interpreter is not None:
            return self.semantic_reply(state, safe_text, private_reference, spanish)
        bitcoin = bitcoin_query(command)
        if bitcoin in (LIVE_BTC_ES, LIVE_BTC_EN):
            if state.binding.get("belo_connector"):
                return bitcoin
            return ("Para consultar tu saldo de BTC, vincula tu cuenta de belo con el comando «conecta belo» de tu Mac."
                    if bitcoin == LIVE_BTC_ES else
                    "To check your BTC balance, link your belo account using the “conecta belo” command from your Mac.")
        balance_query = command.strip(QUERY_PUNCTUATION)
        if balance_query in ("balance", "saldo", "mi saldo", "cuál es mi saldo", "my balance", "what is my balance"):
            if state.binding.get("belo_connector"):
                return LIVE_BALANCE_ES if spanish else LIVE_BALANCE_EN
            return CONNECT_ES if spanish else CONNECT_EN
        if bitcoin == "ambiguous":
            return ("Para consultar solo BTC, escribe «saldo en BTC»." if spanish else
                    "To check BTC only, send “BTC balance”.")
        greeting = command.strip(QUERY_PUNCTUATION)
        if greeting in ("hola", "buenas", "buenos días", "buenas tardes", "buenas noches"):
            return HELP_ES
        return HELP_ES if spanish else HELP

    def semantic_reply(self, state, text, private_reference, spanish):
        try:
            result = self.interpreter.interpret(text)
        except Exception:
            result = None
        if result is None:
            return ("No pude interpretar tu solicitud en este momento. Vuelve a intentarlo en unos segundos." if spanish else
                    "I couldn't interpret your request just now. Please try again in a few seconds.")
        intent = validate_intent(result, text, private_reference)
        if intent is None:
            return ASK_ES if spanish else ASK_EN
        action, currency, reference, language = intent
        spanish = language == "es"
        state.check()
        if action == "list_balances":
            if state.binding.get("belo_connector"):
                return LIVE_BALANCE_ES if spanish else LIVE_BALANCE_EN
            return CONNECT_ES if spanish else CONNECT_EN
        if action == "asset_balance":
            if state.binding.get("belo_connector"):
                return f"\0belo.asset.{language}.{currency}"
            return (f"Para consultar tu saldo de {currency}, vincula tu cuenta de belo con el comando «conecta belo» de tu Mac."
                    if spanish else f"To check your {currency} balance, link your belo account using the “conecta belo” command from your Mac.")
        return HELP_ES if spanish else HELP


def spoken_text(text):
    if MODEL_LINK.search(text) or SECRET.search(text) or OPAQUE.search(text) or REFERENCE_ALIAS in text:
        return None
    printable = "".join(char for char in text
                        if char not in "*_`[]\ufe0f" and unicodedata.category(char) not in ("So", "Cf"))
    speech = " ".join(printable.split())
    return speech if 0 < len(speech) <= 3000 else None


def live_balance_reply(balances, spanish, currency=None):
    if balances is None:
        if currency:
            return (f"No pude consultar tu saldo de {currency} en belo. Comprueba el conector en tu Mac y vuelve a enviar «saldo en {currency}»."
                    if spanish else f"Your {currency} balance is unavailable. Check the connector on your Mac and send “{currency} balance” again.")
        return ("No pude consultar el saldo de tu cuenta de belo. Comprueba el conector en tu Mac y vuelve a enviar «saldo»."
                if spanish else "Your belo balance is unavailable. Check the connector on your Mac and send “balance” again.")
    if currency:
        for row in balances:
            if row["currency"] == currency:
                heading = f"Saldo de {currency} en tu cuenta de belo:" if spanish else f"Your belo {currency} balance:"
                return f"{heading}\n{currency} {row['amount']}"
        return (f"Belo no devolvió un saldo en {currency} para tu cuenta." if spanish else
                f"Belo did not report a {currency} balance for your account.")
    if not balances:
        return ("Belo no devolvió saldos para tu cuenta." if spanish else "Belo returned no balances for your account.")
    lines = ["Saldo de tu cuenta de belo:" if spanish else "Your belo account balance:"]
    lines.extend(f"{row['currency']} {row['amount']}" for row in balances)
    return "\n".join(lines)


class Webhook:
    def __init__(self, secret, verify_token, phone_id, channel, *, setup_mode=False, audit=None):
        if not verify_token or not setup_mode and not all((secret, phone_id, channel)):
            raise ValueError("Webhook credentials and recipient phone ID are required.")
        self.secret = secret.encode() if secret else None
        self.verify_token = verify_token.encode()
        self.phone_id = phone_id
        self.channel = channel
        self.audit = audit

    def challenge(self, query):
        values = parse_qs(query)
        token = values.get("hub.verify_token", [""])[0].encode()
        challenge = values.get("hub.challenge")
        if values.get("hub.mode") == ["subscribe"] and hmac.compare_digest(token, self.verify_token) and challenge:
            if self.audit:
                self.audit("meta_webhook_verified", challenges=1)
            return 200, challenge[0]
        return 403, "Forbidden"

    def receive(self, body, signature):
        if not self.secret or not self.phone_id:
            return 503, "Webhook credentials are not configured"
        expected = "sha256=" + hmac.new(self.secret, body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected.encode(), (signature or "").encode()):
            return 403, "Forbidden"
        try:
            payload = json.loads(body)
            if payload.get("object") != "whatsapp_business_account":
                return 400, "Invalid webhook object"
            messages = []
            changes = 0
            statuses = {"sent": 0, "delivered": 0, "read": 0, "failed": 0}
            failures = {}
            for entry in payload["entry"]:
                for change in entry["changes"]:
                    if change.get("field") != "messages":
                        continue
                    value = change["value"]
                    if value.get("metadata", {}).get("phone_number_id") == self.phone_id:
                        changes += 1
                        if self.audit:
                            for item in value.get("statuses", []):
                                status = item.get("status") if isinstance(item, dict) else None
                                if isinstance(status, str) and status in statuses:
                                    statuses[status] += 1
                                if status == "failed" and isinstance(item.get("errors"), list):
                                    for error in item["errors"]:
                                        code = error.get("code") if isinstance(error, dict) else None
                                        if type(code) is int and 0 <= code <= 99999999 and (code in failures or len(failures) < 8):
                                            failures[code] = failures.get(code, 0) + 1
                        for message in value.get("messages", []):
                            if not isinstance(message, dict):
                                return 400, "Invalid message"
                            messages.append(message)
        except (ValueError, AttributeError, KeyError, TypeError, RecursionError):
            return 400, "Invalid webhook"
        if self.audit:
            self.audit("meta_webhook_signed", matching_changes=changes, messages=len(messages),
                       text=sum(m.get("type") == "text" for m in messages),
                       audio=sum(m.get("type") == "audio" for m in messages), **statuses)
            for code, count in failures.items():
                self.audit("meta_delivery_error", graph_code=code, failures=count)
        if messages and self.channel is None:
            return 503, "WhatsApp sending credentials are not configured"
        for message in messages:
            kind = message.get("type")
            content = message.get(kind) if isinstance(kind, str) else None
            incoming = (isinstance(content, dict) and
                        (kind == "text" and isinstance(content.get("body"), str) and bool(content["body"].strip())
                         or kind == "audio" and isinstance(content.get("id"), str) and content["id"].isdigit()))
            self.channel.handle(message, signed_timestamp=message.get("timestamp") if incoming else None)
        return 200, "OK"
