import hashlib
import hmac
import json
import re
import unicodedata
from dataclasses import dataclass
from urllib.parse import parse_qs

from banking.balance_data import SYMBOL
from .connector import BalanceConnector
from .demo_tools import DemoReadWindow
from .intent import BELO_PRIVATE_REFERENCE, REFERENCE, prepare_message, validate_intent
from .store import Ledger, SENDER

PAYEE = r"([^\W\d_](?:[^\W\d_]|[ &'’-]){0,63}?)"
DIGITS = r"[1-9][0-9]{0,11}"
PAYMENT = re.compile(rf"pay {PAYEE} COP ({DIGITS}|[1-9][0-9]{{0,2}}(?:,[0-9]{{3}}){{1,3}})", re.IGNORECASE)
PAYMENT_ES = re.compile(rf"paga {PAYEE} COP ({DIGITS}|[1-9][0-9]{{0,2}}(?:\.[0-9]{{3}}){{1,3}})", re.IGNORECASE)
CLARIFY_ES = "Escribe el beneficiario, la moneda y el valor exacto. Por ejemplo, «paga Internet COP 50.000»."
HELP_ES = "Escribe «saldo», «estado ID_OPERACIÓN» o una solicitud como «paga Internet COP 95.000»."
CLARIFY = "Please type the payee, currency and exact amount. For example, send “pay Internet COP 50000”."
HELP = "Send “balance”, “status OPERATION_ID”, or an exact payment request such as “pay Internet COP 95000”."
NO_SPEECH = ("No pude reconocer palabras en tu nota de voz. Intenta de nuevo o escribe tu solicitud. "
             "I couldn’t recognize any speech in your voice note. Try again or type your request.")
LINK = "Ask the demo wallet owner for a single-use pairing code. Send “link CODE” from the designated number."
PAIRING_PROMPT = "Pide un código de vinculación al titular y envía «vincula CÓDIGO». / " + LINK
PROPOSAL_MARKER = "\0belocito-proposal."
MODEL_LINK = re.compile(r"(?i)(?:[a-z][a-z0-9+.-]*://|www\.|\b(?:[a-z0-9-]+\.)+[a-z]{2,63}\b|/approve/)")
BELO_OWNER_LINK = re.compile(r"^http://127\.0\.0\.1:8080/belo/approve/[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$", re.M)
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
ASK_ES = "¿Quieres consultar tus saldos, el saldo de una moneda, tu presupuesto o el estado de una operación?"
ASK_EN = "Would you like your balances, one asset balance, your budget or the status of an operation?"
PROTECTED = "Guarda tus claves y códigos en privado. / Keep your keys and codes private."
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


@dataclass
class AgentReply:
    text: str


def agent_delivery_marker(profile, event):
    kind = event["type"]
    data = json.dumps([kind, event.get(kind)], sort_keys=True, separators=(",", ":")).encode()
    return "\0belocito." + hmac.new(bytes.fromhex(profile), data, hashlib.sha256).hexdigest()


class Channel:
    def __init__(self, ledger, bank, whatsapp, hermes, public_url, transcriber=None, speaker=None, connector=None, interpreter=None, agent=None):
        self.ledger = ledger
        self.bank = bank
        self.whatsapp = whatsapp
        self.hermes = hermes
        self.transcriber = transcriber
        if transcriber is None and hasattr(hermes, "transcribe"):
            self.transcriber = hermes
        self.speaker = speaker
        self.connector = connector if connector is not None else BalanceConnector()
        self.interpreter = interpreter
        self.agent = agent
        self.demo_reads = DemoReadWindow(bank, self.connector)
        self.public_url = public_url.rstrip("/")

    def handle(self, event):
        sender = event.get("from")
        message_id = event.get("id")
        if not isinstance(sender, str) or not SENDER.fullmatch(sender):
            return
        if not isinstance(message_id, str) or not 0 < len(message_id) <= 256:
            return
        agent_reply = None
        with self.ledger.transaction(message_id) as state:
            if state.delivery is None:
                reply = self.reply(state, sender, message_id, event)
                if isinstance(reply, AgentReply):
                    agent_reply = reply
                    reply = agent_delivery_marker(state.binding["agent_profile"], event)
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
            if reply.startswith(PROPOSAL_MARKER):
                draft = json.loads(reply[len(PROPOSAL_MARKER):])
                profile = state.binding.get("agent_profile")
                if (not profile or state.binding.get("sender") != sender or event.get("type") != "text" or
                        not hmac.compare_digest(draft["event"], agent_delivery_marker(profile, event))):
                    return
                request_id = "wa-" + hashlib.sha256(message_id.encode()).hexdigest()
                operation = self.bank.propose(request_id, draft["payee"], draft["amount"], draft["currency"])
                spanish = draft["language"] == "es"
                reply = ("Billetera de prueba · " if spanish else "Demo wallet · ") + self.operation(operation, spanish)
                state.check()
            elif reply.startswith("\0belocito."):
                profile = state.binding.get("agent_profile")
                if (not self.agent or not profile or state.binding.get("sender") != sender or
                        not hmac.compare_digest(reply, agent_delivery_marker(profile, event))):
                    return
                if agent_reply is None:
                    agent_reply = self.reply(state, sender, message_id, event, retry=True)
                if not isinstance(agent_reply, AgentReply):
                    return
                state.check()
                reply = agent_reply.text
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
            self.whatsapp.send(sender, reply)
            delivery["reply"] = None
            generation = delivery["generation"]
        if not agent_reply and not live_request and self.speaker and event.get("type") == "audio":
            with self.ledger.transaction() as state:
                if state.binding.get("sender") == sender and state.binding.get("generation", 0) == generation:
                    self.voice_reply(sender, reply, state.check)

    def voice_reply(self, sender, text, check):
        if not re.search(r"^(Escribe|Saldo|Revisa|No encontré)| Estado: ", text):
            return
        spoken = re.sub(r" (Referencia|Comprobante): [A-Za-z0-9_-]+\.", "", text)
        spoken = re.sub(r"Revisa y decide aquí: https?://\S+", "Consulta el enlace en el mensaje de texto.", spoken)
        try:
            audio = self.speaker.synthesize(spoken)
            check()
            self.whatsapp.send_voice(sender, audio)
        except (OSError, ValueError, TimeoutError):
            return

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
                if self.agent is not None:
                    return ("Tu número quedó vinculado a BELOCITO. Puedes escribirme o enviarme una nota de voz."
                            if spanish else "Your number is linked to BELOCITO. Send me a message or a voice note.")
                return ("Este número quedó vinculado a la billetera de demostración. " + HELP_ES
                        if spanish else "This number is now linked to the demo wallet. " + HELP)
            return "El código es inválido o ya venció." if spanish else "That pairing code is invalid or has expired."
        if state.binding.get("sender") != sender:
            return PAIRING_PROMPT
        if command in ("disconnect", "desvincula"):
            state.revoke()
            if command == "desvincula":
                return "Este número quedó desvinculado de la billetera de demostración."
            return "This number has been disconnected from the demo wallet."
        state.check()
        if kind == "audio":
            if not self.transcriber or not str(data.get("mime_type", "")).lower().startswith("audio/ogg"):
                return "Please send your request as text. Escribe tu solicitud. " + HELP
            media_id = data.get("id")
            if not isinstance(media_id, str) or not re.fullmatch(r"[0-9]{1,40}", media_id):
                return CLARIFY
            content = self.transcriber.transcribe(self.whatsapp.audio(media_id))
            if content is None:
                return "La transcripción no está disponible. Intenta más tarde o escribe tu solicitud."
            if isinstance(content, str) and not content.strip():
                return NO_SPEECH
        if not isinstance(content, str) or not content or len(content) > 4096:
            return HELP_ES + " / " + HELP
        state.check()
        content = content.strip()
        command = content.casefold()
        if command.startswith(("conecta belo", "desconecta belo")):
            if kind == "text" and command == "desconecta belo":
                state.bind_connector(None)
                if self.agent is not None:
                    return "Conector de belo desvinculado. Puedes volver a conectarlo en la Mac para consultar tu cuenta."
                return "Conector de belo desvinculado. «saldo» vuelve a consultar la billetera de prueba."
            connect = re.fullmatch(r"(?i:conecta belo) ([0-9a-f]{64})", content)
            if kind == "text" and connect:
                state.bind_connector(connect[1])
                return "Conector de belo vinculado. Mantén el conector abierto en tu Mac y envía «saldo»."
            return "Copia y envía como texto el comando «conecta belo» completo que aparece en tu Mac."
        owns_belo = self.agent is not None and bool(state.binding.get("belo_connector"))
        safe_text, private_reference = prepare_message(content, allow_private_reference=self.agent is not None,
                                                       allow_belo_reference=owns_belo)
        if safe_text is None:
            return PROTECTED
        if self.agent is not None:
            profile = state.binding["agent_profile"]
            profile_key = bytes.fromhex(profile)
            turn = hmac.digest(profile_key, b"turn:" + message_id.encode(), "sha256").hex()
            generation = state.binding.get("generation", 0)
            session = hmac.digest(profile_key, f"belocito:conversation:v1:{generation}".encode("ascii"), "sha256").hex()
            binding = state.binding.get("belo_connector") or ""
            previous = (sender, binding) if binding and state.binding.get("legacy_connector") == binding else None
            with self.demo_reads.open(turn, safe_text, private_reference, bool(binding), previous,
                                      written=kind == "text" and not retry) as scope:
                context = {"session": session}
                if retry:
                    context["retry"] = True
                if owns_belo and private_reference and BELO_PRIVATE_REFERENCE.fullmatch(private_reference):
                    context["private_reference"] = private_reference
                answer = self.agent.respond(safe_text, binding, profile, turn, **context)
            if scope.proposal:
                return PROPOSAL_MARKER + json.dumps({**scope.proposal, "event": agent_delivery_marker(profile, event)})
            if scope.payment_status:
                return AgentReply("Para preparar una propuesta de prueba, escribe el beneficiario, la moneda y el importe exacto. "
                                  "/ To prepare a demo proposal, write the payee, currency and exact amount.")
            if answer:
                without_owner_link, links = BELO_OWNER_LINK.subn("", answer)
                check_links = EXPLICIT_LINK if links == 1 else MODEL_LINK
                if check_links.search(without_owner_link) or links > 1:
                    answer = "Abre la página del titular en la Mac para revisar tus operaciones. / Open the owner page on your Mac to review operations."
            return AgentReply(answer or ("BELOCITO no pudo responder en este momento. Intenta de nuevo. "
                                         "/ BELOCITO is unavailable. Please try again."))
        spanish = "¿" in command or bool(re.search(r"\b(paga|pagar|saldo|estado|presupuesto|puedo|cuánto|factura|quiero|tengo|mis)\b", command))
        confirmation = command.strip(QUERY_PUNCTUATION)
        if confirmation in ("sí", "si", "no", "yes") or OWNER_DECISION.search(command):
            english = confirmation == "yes" or re.search(r"\b(?:approve|reject|confirm)\b", command)
            return ("Review the payment and confirm your decision on the authenticated approval page." if english else
                    "Revisa la operación en la página de aprobación e inicia sesión para aprobarla o rechazarla.")
        if command.startswith("pay "):
            spanish = False
        payment = (PAYMENT_ES if spanish else PAYMENT).fullmatch(content)
        clarification = CLARIFY_ES if spanish else CLARIFY
        if payment and kind == "text":
            payee, amount = payment.groups()
            if re.search(r"\b(or|o|instead|COP|USD|EUR)\b", payee, re.IGNORECASE):
                return clarification
            request_id = "wa-" + hashlib.sha256(message_id.encode()).hexdigest()
            amount = int(amount.replace("," if not spanish else ".", ""))
            operation = self.bank.propose(request_id, payee, amount, "COP")
            return self.operation(operation, spanish)
        if self.interpreter is not None:
            return self.semantic_reply(state, safe_text, private_reference, spanish)
        bitcoin = bitcoin_query(command)
        if bitcoin in (LIVE_BTC_ES, LIVE_BTC_EN):
            if state.binding.get("belo_connector"):
                return bitcoin
            return ("Para consultar tu saldo de BTC, vincula tu cuenta de belo con el comando «conecta belo» de tu Mac."
                    if bitcoin == LIVE_BTC_ES else
                    "To check your BTC balance, link your belo account using the “conecta belo” command from your Mac.")
        balance_query = command
        if kind == "audio":
            balance_query = command.strip(QUERY_PUNCTUATION)
        if balance_query in ("balance", "saldo", "mi saldo", "cuál es mi saldo", "my balance", "what is my balance"):
            if state.binding.get("belo_connector"):
                return LIVE_BALANCE_ES if spanish else LIVE_BALANCE_EN
            return self.balance(spanish)
        if balance_query in ("budget", "presupuesto", "mi presupuesto", "cuál es mi presupuesto"):
            return self.balance(spanish, budget_only=bool(state.binding.get("belo_connector")))
        status = re.fullmatch(r"(?:status|estado) ([A-Za-z0-9_-]{1,100})", content, re.IGNORECASE)
        if status:
            return self.status_reply(status[1], spanish)
        if private_reference:
            return "Escribe «estado REFERENCIA». / Send “status REFERENCE”."
        if command.startswith(("pay", "pag")):
            return clarification
        if bitcoin == "ambiguous":
            return ("Para consultar solo BTC, escribe «saldo en BTC»." if spanish else
                    "To check BTC only, send “BTC balance”.")
        if self.hermes:
            intent = self.hermes.classify(content)
            if intent == "balance":
                state.check()
                if state.binding.get("belo_connector"):
                    return ("Escribe «saldo» para consultar tu cuenta de belo." if spanish else
                            "Send “balance” to check your belo account.")
                return self.balance(spanish)
            if intent == "payment":
                return clarification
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
            return self.balance(spanish)
        if action == "asset_balance":
            if state.binding.get("belo_connector"):
                return f"\0belo.asset.{language}.{currency}"
            return (f"Para consultar tu saldo de {currency}, vincula tu cuenta de belo con el comando «conecta belo» de tu Mac."
                    if spanish else f"To check your {currency} balance, link your belo account using the “conecta belo” command from your Mac.")
        if action == "budget":
            return self.balance(spanish, budget_only=True)
        if action == "status":
            return self.status_reply(reference, spanish)
        if action == "payment":
            return CLARIFY_ES if spanish else CLARIFY
        if action == "help":
            if spanish:
                return ("Soy el asistente de 30X Agentic Banking. Puedes escribirme o enviarme una nota de voz "
                        "para consultar tus saldos en belo. También puedo mostrarte el presupuesto y el estado "
                        "de los pagos de la billetera de prueba.")
            return ("I'm the 30X Agentic Banking assistant. You can send me a text or a voice note to check "
                    "your belo balances. I can also show you the demo wallet's budget and payment status.")
        return ASK_ES if spanish else ASK_EN

    def status_reply(self, reference, spanish):
        operation = self.bank.status(reference)
        if operation:
            return self.operation(operation, spanish)
        return "No encontré esa operación." if spanish else "I could not find that operation."

    def balance(self, spanish=False, budget_only=False):
        state = self.bank.state()
        currency = state["currency"]
        if budget_only:
            return (("Presupuesto de prueba disponible: " if spanish else "Available demo budget: ") +
                    f"{currency} {money(state['available_budget'], spanish)}.")
        if spanish:
            return (f"Saldo de la billetera de prueba: {currency} {money(state['balance'], True)}. "
                    f"Presupuesto disponible: {currency} {money(state['available_budget'], True)}.")
        return (f"Demo wallet balance: {currency} {state['balance']:,}. "
                f"Available budget: {currency} {state['available_budget']:,}.")

    def operation(self, op, spanish=False):
        status, ref, currency = op["status"], op["id"], op["currency"]
        status_es = {"pending": "pendiente", "blocked": "bloqueada", "approved": "aprobada", "expired": "vencida",
                     "unknown": "por conciliar", "rejected": "rechazada"}
        text = f"{op['payee']} · {currency} {money(op['amount'], spanish)}. "
        if spanish:
            text += f"Estado: {status_es.get(status, status)}. Referencia: {ref}."
        else:
            text += f"Status: {status}. Reference: {ref}."
        if status == "blocked" and op.get("reason") and not spanish:
            text += " " + op["reason"] + "."
        elif op.get("shortfall"):
            text += (" Faltan " if spanish else " Shortfall: ") + f"{currency} {money(op['shortfall'], spanish)}."
        if status in ("pending", "blocked") and op.get("remaining_budget") is not None:
            label = "Presupuesto restante" if spanish else "Budget remaining"
            text += f" {label}: COP {money(op['remaining_budget'], spanish)}."
        if status == "pending" and REFERENCE.fullmatch(ref) and op.get("approval_path") == "/approve/" + ref:
            label = "Revisa y decide aquí" if spanish else "Review and decide here"
            text += f" {label}: " + self.public_url + op["approval_path"]
        if op.get("receipt"):
            receipt = op["receipt"]
            value = receipt.get("id") if isinstance(receipt, dict) else receipt
            if isinstance(value, str):
                text += (" Comprobante: " if spanish else " Receipt: ") + value + "."
            if isinstance(receipt, dict) and receipt.get("balance") is not None:
                label = "Saldo después del pago" if spanish else "Wallet balance after settlement"
                text += f" {label}: COP {money(receipt['balance'], spanish)}."
            if isinstance(receipt, dict) and receipt.get("available_budget") is not None:
                label = "Presupuesto después del pago" if spanish else "Budget after settlement"
                text += f" {label}: COP {money(receipt['available_budget'], spanish)}."
        return text


def money(amount, spanish):
    formatted = f"{amount:,}"
    return formatted.replace(",", ".") if spanish else formatted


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
            self.channel.handle(message)
        return 200, "OK"
