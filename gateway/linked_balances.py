import http.client
import json
import threading
from contextlib import closing, contextmanager


LINKED_BALANCES_PATH = "/whatsapp/agent/linked-balances"
BALANCES = "linked_connector_balances"
AVAILABILITY = "legacy_available"


class LinkedBalances:
    def __init__(self, turn):
        self.turn = turn

    def call(self, name, args):
        if name not in (BALANCES, AVAILABILITY) or args != {}:
            raise ValueError("Unsupported linked connector request")
        with closing(http.client.HTTPConnection("gateway:8081", timeout=5)) as conn:
            conn.request("POST", LINKED_BALANCES_PATH, json.dumps({"name": name, "arguments": args}).encode(),
                         {"Content-Type": "application/json", "Authorization": "Bearer " + self.turn})
            with conn.getresponse() as response:
                data = response.read(4097)
                if response.status != 200 or len(data) > 4096:
                    raise ValueError("Linked connector unavailable")
                return json.loads(data)

    def legacy_available(self):
        return self.call(AVAILABILITY, {}).get("available") is True


class LinkedBalanceWindow:
    def __init__(self, connector):
        self.connector = connector
        self.turns = {}
        self.lock = threading.Lock()

    @contextmanager
    def open(self, turn, previous_session):
        with self.lock:
            if turn in self.turns:
                raise ValueError("Turn is already active.")
            self.turns[turn] = previous_session
        try:
            yield
        finally:
            with self.lock:
                self.turns.pop(turn, None)

    def read(self, turn, request):
        with self.lock:
            if turn not in self.turns:
                return 403, {}
            session = self.turns[turn]
        if type(request) is not dict or set(request) != {"name", "arguments"} or request["arguments"] != {}:
            return 400, {}
        if request["name"] == AVAILABILITY:
            return 200, {"available": bool(session)}
        if request["name"] != BALANCES:
            return 400, {}
        if not session:
            return 403, {}
        rows = self.connector.read(*session)
        return (503, {}) if rows is None else (200, {"balances": rows})
