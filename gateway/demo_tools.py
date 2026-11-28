from __future__ import annotations

import http.client
import json
import re
import threading
from contextlib import closing, contextmanager
from dataclasses import dataclass

from .intent import REFERENCE, REFERENCE_ALIAS


DEMO_PATH = "/whatsapp/agent/demo-read"
READS = {
    "demo_budget": "Read the remaining simulated spending budget in the 30X demo wallet.",
    "demo_wallet_balance": "Read the balance of the separate, synthetic demo wallet when explicitly requested.",
    "demo_operation_status": "Read the status of a demo operation using its literal reference from this message.",
}
PROPOSAL_TOOL = "prepare_demo_payment"
PAYMENT_FIELDS = {
    "payee": {"type": "string", "description": "Copy the payee as written by the user."},
    "amount_text": {"type": "string", "description": "Copy the exact written positive whole amount, including separators."},
    "currency": {"type": "string", "description": "Copy the explicit three-letter currency code in the message."},
    "language": {"type": "string", "enum": ["es", "en"]},
}


@dataclass
class DemoTurn:
    text: str
    private_reference: str | None
    previous_session: tuple | None
    written: bool
    proposal: dict | None = None
    payment_status: str | None = None

    def prepare(self, args):
        status = "clarification_required"
        if not self.written:
            status = "written_details_required"
        elif self.payment_status is None and not self.private_reference:
            self.proposal = payment_terms(self.text, args)
            if self.proposal:
                status = "requested"
        else:
            self.proposal = None
        self.payment_status = status
        return {"source": "synthetic_demo_wallet", "status": status}


def payment_terms(text, args):
    if type(args) is not dict or set(args) != set(PAYMENT_FIELDS) or not all(isinstance(v, str) for v in args.values()):
        return None
    payee, amount, currency, language = (args[key] for key in ("payee", "amount_text", "currency", "language"))
    if (language not in ("en", "es") or not re.fullmatch(r"[^\W\d_](?:[^\W_]|[ &'’-]){0,63}", payee)
            or payee != payee.strip() or not re.fullmatch(r"[A-Za-z]{3}", currency)
            or not re.fullmatch(r"[1-9][0-9]{0,11}|[1-9][0-9]{0,2}([.,])[0-9]{3}(?:\1[0-9]{3}){0,2}", amount)):
        return None
    payee_match = re.search(r"(?<!\w)" + re.escape(payee) + r"(?!\w)", text, re.I)
    if not payee_match:
        return None
    remainder = text[:payee_match.start()] + " " + text[payee_match.end():]
    if not re.search(r"(?<!\w)" + re.escape(currency) + r"(?!\w)", remainder, re.I):
        return None
    numbers = re.findall(r"(?:[-+−]\s*)?[0-9]+(?:[.,][0-9]+)*", remainder)
    if numbers != [amount] or not re.search(r"(?<![\w.,])" + re.escape(amount) + r"(?!\w|[.,][0-9])", remainder):
        return None
    return {"payee": payee_match[0], "amount": int(amount.replace(".", "").replace(",", "")),
            "currency": currency.upper(), "language": language}


class DemoReads:
    def __init__(self, turn):
        self.turn = turn

    def tools(self):
        result = []
        for name, description in READS.items():
            props = {"reference": {"type": "string"}} if name == "demo_operation_status" else {}
            result.append({"name": name, "description": description,
                           "inputSchema": {"type": "object", "properties": props, "required": list(props),
                                           "additionalProperties": False}})
        result.append({"name": PROPOSAL_TOOL, "description":
                       "Prepare a simulated bill payment for the owner to review. Use only when the current message "
                       "explicitly requests a proposal or bill payment and supplies one payee, currency and whole amount. "
                       "Do not use for hypothetical, negated, ambiguous or quoted requests, or to approve or transfer. "
                       "A voice request needs the exact details in writing. The gateway supplies the approval page.",
                       "inputSchema": {"type": "object", "properties": PAYMENT_FIELDS,
                                       "required": list(PAYMENT_FIELDS), "additionalProperties": False}})
        return result

    def call(self, name, args):
        if name not in (*READS, PROPOSAL_TOOL, "linked_connector_balances", "legacy_available") or not isinstance(args, dict):
            raise ValueError("Unsupported demo tool")
        with closing(http.client.HTTPConnection("gateway:8081", timeout=5)) as conn:
            conn.request("POST", DEMO_PATH, json.dumps({"name": name, "arguments": args}).encode(),
                         {"Content-Type": "application/json", "Authorization": "Bearer " + self.turn})
            with conn.getresponse() as response:
                data = response.read(4097)
                if response.status != 200 or len(data) > 4096:
                    raise ValueError("Demo read unavailable")
                return json.loads(data)

    def legacy_available(self):
        return self.call("legacy_available", {}).get("available") is True


class DemoReadWindow:
    def __init__(self, bank, connector=None):
        self.bank = bank
        self.connector = connector
        self.turns = {}
        self.lock = threading.Lock()

    @contextmanager
    def open(self, turn, text, private_reference, linked, previous_session=None, *, written=False):
        scope = DemoTurn(text, private_reference, previous_session if linked else None, written)
        with self.lock:
            if turn in self.turns:
                raise ValueError("Turn is already active.")
            self.turns[turn] = scope
        try:
            yield scope
        finally:
            with self.lock:
                self.turns.pop(turn, None)

    def read(self, turn, request):
        with self.lock:
            scope = self.turns.get(turn)
            if scope is None:
                return 403, {}
            if not isinstance(request, dict) or set(request) != {"name", "arguments"}:
                return 400, {}
            name, args = request["name"], request["arguments"]
            if name == PROPOSAL_TOOL:
                return 200, scope.prepare(args)
        text, private, previous = scope.text, scope.private_reference, scope.previous_session
        if name == "legacy_available" and args == {}:
            return 200, {"available": bool(previous)}
        if name == "linked_connector_balances" and args == {}:
            if not previous or not self.connector:
                return 403, {}
            rows = self.connector.read(*previous)
            return (503, {}) if rows is None else (200, {"balances": rows})
        if name == "demo_operation_status" and isinstance(args, dict) and set(args) == {"reference"}:
            ref = args["reference"]
            if (not isinstance(ref, str) or not REFERENCE.fullmatch(ref) or
                    not re.search(r"(?<![A-Za-z0-9_-])" + re.escape(ref) + r"(?![A-Za-z0-9_-])", text)):
                return 403, {}
            op = self.bank.status(private if private and ref == REFERENCE_ALIAS else ref)
            result = {"status": op["status"] if op else "not_found"}
        elif name == "demo_budget" and args == {}:
            row = self.bank.state()
            result = {"currency": row["currency"], "available_budget": row["available_budget"]}
        elif name == "demo_wallet_balance" and args == {}:
            row = self.bank.state()
            result = {"currency": row["currency"], "balance": row["balance"]}
        else:
            return 400, {}
        return 200, {"source": "synthetic_demo_wallet", **result}
