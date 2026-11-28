import http.client
import json
import re
import threading
from contextlib import closing, contextmanager

from .intent import REFERENCE, REFERENCE_ALIAS


DEMO_PATH = "/whatsapp/agent/demo-read"
READS = {
    "demo_budget": "Read the remaining simulated spending budget in the 30X demo wallet.",
    "demo_wallet_balance": "Read the balance of the separate, synthetic demo wallet when explicitly requested.",
    "demo_operation_status": "Read the status of a demo operation using its literal reference from this message.",
}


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
        return result

    def call(self, name, args):
        if name not in (*READS, "linked_connector_balances", "legacy_available") or not isinstance(args, dict):
            raise ValueError("Unsupported demo read")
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
    def open(self, turn, text, private_reference, linked, previous_session=None):
        with self.lock:
            self.turns[turn] = (text, private_reference, linked, previous_session)
        try:
            yield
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
        text, private, linked, previous = scope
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
            demo = re.search(r"\b(?:demo|prueba|simulad[ao]|simulated|test)\b", text, re.I)
            if not demo and (linked or text.strip().casefold() not in ("saldo", "balance", "mi saldo", "my balance")):
                return 403, {}
            row = self.bank.state()
            result = {"currency": row["currency"], "balance": row["balance"]}
        else:
            return 400, {}
        return 200, {"source": "synthetic_demo_wallet", **result}
