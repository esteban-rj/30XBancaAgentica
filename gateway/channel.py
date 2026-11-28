import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from urllib.parse import parse_qs


SENDER = re.compile(r"[0-9]{5,20}")
REFERENCE = re.compile(r"[A-Za-z0-9_-]{1,100}")
PAYEE = r"([^\W\d_](?:[^\W\d_]|[ &'’-]){0,63}?)"
DIGITS = r"[1-9][0-9]{0,11}"
PAYMENT = re.compile(rf"pay {PAYEE} COP ({DIGITS}|[1-9][0-9]{{0,2}}(?:,[0-9]{{3}}){{1,3}})", re.IGNORECASE)
PAYMENT_ES = re.compile(rf"paga {PAYEE} COP ({DIGITS}|[1-9][0-9]{{0,2}}(?:\.[0-9]{{3}}){{1,3}})", re.IGNORECASE)
CLARIFY_ES = "Escribe el beneficiario, la moneda y el valor exacto. Por ejemplo, «paga Internet COP 50.000»."
HELP_ES = "Escribe «saldo», «estado ID_OPERACIÓN» o una solicitud como «paga Internet COP 95.000»."
CLARIFY = "Please type the payee, currency and exact amount. For example, send “pay Internet COP 50000”."
HELP = "Send “balance”, “status OPERATION_ID”, or an exact payment request such as “pay Internet COP 95000”."
LINK = "Ask the demo wallet owner for a single-use pairing code. Send “link CODE” from the designated number."


class Ledger:
    def __init__(self, path, clock=time.time):
        self.path = path
        self.clock = clock
        with self.transaction() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS binding (
                    singleton INTEGER PRIMARY KEY CHECK (singleton=1),
                    sender TEXT, invite TEXT, digest TEXT, expires INTEGER
                );
                INSERT OR IGNORE INTO binding(singleton) VALUES(1);
                CREATE TABLE IF NOT EXISTS deliveries (
                    message_id TEXT PRIMARY KEY, sender TEXT NOT NULL, reply TEXT
                );
            """)

    @contextmanager
    def transaction(self):
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    def invite(self, sender):
        if not SENDER.fullmatch(sender):
            raise ValueError("Use the WhatsApp sender ID including country code, digits only.")
        code = secrets.token_urlsafe(24)
        digest = hashlib.sha256(code.encode()).hexdigest()
        with self.transaction() as db:
            if db.execute("SELECT sender FROM binding").fetchone()[0]:
                raise ValueError("Disconnect the current wallet binding before issuing another invitation.")
            db.execute("UPDATE binding SET invite=?, digest=?, expires=?", (sender, digest, self.clock() + 600))
        return code

    def disconnect(self):
        with self.transaction() as db:
            self.revoke(db)

    @staticmethod
    def revoke(db):
        db.execute("UPDATE deliveries SET reply=NULL WHERE reply IS NOT NULL")
        db.execute("UPDATE binding SET sender=NULL,invite=NULL,digest=NULL,expires=NULL")

    def redeem(self, db, sender, code):
        digest = hashlib.sha256(code.encode()).hexdigest()
        result = db.execute(
            "UPDATE binding SET sender=?,invite=NULL,digest=NULL,expires=NULL "
            "WHERE sender IS NULL AND invite=? AND digest=? AND expires>?",
            (sender, sender, digest, self.clock()),
        )
        return result.rowcount == 1


class Channel:
    def __init__(self, ledger, bank, whatsapp, hermes, public_url, transcriber=None):
        self.ledger = ledger
        self.bank = bank
        self.whatsapp = whatsapp
        self.hermes = hermes
        self.transcriber = transcriber or hermes
        self.public_url = public_url.rstrip("/")

    def handle(self, event):
        sender = event.get("from")
        message_id = event.get("id")
        if not isinstance(sender, str) or not SENDER.fullmatch(sender):
            return
        if not isinstance(message_id, str) or not 0 < len(message_id) <= 256:
            return
        with self.ledger.transaction() as db:
            known = db.execute("SELECT sender FROM deliveries WHERE message_id=?", (message_id,)).fetchone()
            if not known:
                reply = self.reply(db, sender, message_id, event)
                db.execute("INSERT INTO deliveries VALUES(?,?,?)", (message_id, sender, reply))
            elif known[0] != sender:
                return
        with self.ledger.transaction() as db:
            reply = db.execute("SELECT reply FROM deliveries WHERE message_id=?", (message_id,)).fetchone()[0]
            if reply is not None:
                self.whatsapp.send(sender, reply)
                db.execute("UPDATE deliveries SET reply=NULL WHERE message_id=?", (message_id,))

    def reply(self, db, sender, message_id, event):
        kind = event.get("type")
        data = event.get(kind) if isinstance(kind, str) else None
        data = data if isinstance(data, dict) else {}
        content = data.get("body") if kind == "text" else None
        content = content.strip() if isinstance(content, str) else ""
        command = content.casefold()
        if command.startswith(("link ", "vincula ")):
            spanish = command.startswith("vincula ")
            if self.ledger.redeem(db, sender, content.split(maxsplit=1)[1]):
                return ("Este número quedó vinculado a la billetera de demostración. " + HELP_ES
                        if spanish else "This number is now linked to the demo wallet. " + HELP)
            return "El código es inválido o ya venció." if spanish else "That pairing code is invalid or has expired."
        if db.execute("SELECT sender FROM binding").fetchone()[0] != sender:
            if command.startswith(("saldo", "paga", "estado", "presupuesto")):
                return "Pide un código de vinculación al titular y escribe «vincula CÓDIGO» desde el número autorizado."
            return LINK
        if command in ("disconnect", "desvincula"):
            self.ledger.revoke(db)
            if command == "desvincula":
                return "Este número quedó desvinculado de la billetera de demostración."
            return "This number has been disconnected from the demo wallet."
        if kind == "audio":
            if not self.transcriber or not str(data.get("mime_type", "")).lower().startswith("audio/ogg"):
                return "Please send your request as text. Escribe tu solicitud. " + HELP
            media_id = data.get("id")
            if not isinstance(media_id, str) or not re.fullmatch(r"[0-9]{1,40}", media_id):
                return CLARIFY
            content = self.transcriber.transcribe(self.whatsapp.audio(media_id))
        if not isinstance(content, str) or not content or len(content) > 4096:
            return HELP_ES + " / " + HELP
        content = content.strip()
        command = content.casefold()
        spanish = bool(re.search(r"\b(paga|pagar|saldo|estado|presupuesto|puedo|cuánto|factura|quiero)\b", command))
        if command in ("balance", "budget", "saldo", "presupuesto"):
            return self.balance(spanish)
        status = re.fullmatch(r"(?:status|estado) ([A-Za-z0-9_-]{1,100})", content, re.IGNORECASE)
        if status:
            operation = self.bank.status(status[1])
            if operation:
                return self.operation(operation, spanish)
            return "No encontré esa operación." if spanish else "I could not find that operation."
        if command in ("sí", "si", "confirmar", "confirmo", "aprobar", "apruebo", "rechazar", "rechazo", "no"):
            return "Revisa la operación en la página de aprobación e inicia sesión para aprobarla o rechazarla."
        if command in ("yes", "confirm", "approve", "reject"):
            return "Review the payment and confirm your decision on the authenticated approval page."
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
        if command.startswith(("pay", "pag")):
            return clarification
        if self.hermes:
            intent = self.hermes.classify(content)
            if intent == "balance":
                return self.balance(spanish)
            if intent == "payment":
                return clarification
        return HELP_ES if spanish else HELP

    def balance(self, spanish=False):
        state = self.bank.state()
        currency = state["currency"]
        if spanish:
            return (f"Saldo: {currency} {money(state['balance'], True)}. "
                    f"Presupuesto disponible: {currency} {money(state['available_budget'], True)}.")
        return (f"Wallet balance: {currency} {state['balance']:,}. "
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


class Webhook:
    def __init__(self, secret, verify_token, phone_id, channel):
        if not all((secret, verify_token, phone_id)):
            raise ValueError("Webhook credentials and recipient phone ID are required.")
        self.secret = secret.encode()
        self.verify_token = verify_token.encode()
        self.phone_id = phone_id
        self.channel = channel

    def challenge(self, query):
        values = parse_qs(query)
        token = values.get("hub.verify_token", [""])[0].encode()
        challenge = values.get("hub.challenge")
        if values.get("hub.mode") == ["subscribe"] and hmac.compare_digest(token, self.verify_token) and challenge:
            return 200, challenge[0]
        return 403, "Forbidden"

    def receive(self, body, signature):
        expected = "sha256=" + hmac.new(self.secret, body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected.encode(), (signature or "").encode()):
            return 403, "Forbidden"
        try:
            payload = json.loads(body)
            if payload.get("object") != "whatsapp_business_account":
                return 400, "Invalid webhook object"
            messages = []
            for entry in payload["entry"]:
                for change in entry["changes"]:
                    if change.get("field") != "messages":
                        continue
                    value = change["value"]
                    if value.get("metadata", {}).get("phone_number_id") == self.phone_id:
                        for message in value.get("messages", []):
                            if not isinstance(message, dict):
                                return 400, "Invalid message"
                            messages.append(message)
        except (ValueError, AttributeError, KeyError, TypeError, RecursionError):
            return 400, "Invalid webhook"
        for message in messages:
            self.channel.handle(message)
        return 200, "OK"
