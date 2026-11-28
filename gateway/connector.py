import hmac
import re
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Optional

from banking.balance_data import normalize_balances, pairing_digest


POLL = "/whatsapp/connector/poll"
RESULT = "/whatsapp/connector/result"


def connector_bearer(authorization):
    if not isinstance(authorization, str):
        return None
    match = re.fullmatch(r"Bearer ([A-Za-z0-9_-]{43})", authorization)
    return match[1] if match else None


@dataclass
class BalanceRequest:
    sender: str
    digest: str
    request_id: str
    expires_at: float
    complete: bool = False
    balances: Optional[list] = None


class BalanceConnector:
    def __init__(self, timeout=8):
        self.timeout = timeout
        self.changed = threading.Condition()
        self.pending = None

    def read(self, sender, digest):
        with self.changed:
            if self.pending is not None:
                return None
            request = BalanceRequest(sender, digest, secrets.token_hex(16), time.monotonic() + self.timeout)
            self.pending = request
            try:
                self.changed.wait_for(lambda: request.complete, timeout=self.timeout)
                return request.balances
            finally:
                self.pending = None

    def exchange(self, path, bearer, data):
        if path not in (POLL, RESULT) or not isinstance(data, dict):
            return 400, {}
        with self.changed:
            request = self.pending
            active = (request is not None and not request.complete and request.expires_at > time.monotonic() and
                      hmac.compare_digest(request.digest, pairing_digest(request.sender, bearer)))
            if path == POLL:
                if data:
                    return 400, {}
                return 200, {"id": request.request_id} if active else {}
            request_id = data.get("id")
            if not isinstance(request_id, str) or not re.fullmatch(r"[a-f0-9]{32}", request_id):
                return 400, {}
            if not active or not hmac.compare_digest(request.request_id, request_id):
                return 409, {}
            if set(data) == {"id", "balances"}:
                try:
                    request.balances = normalize_balances(data["balances"])
                except ValueError:
                    return 400, {}
            elif set(data) != {"id", "unavailable"} or data["unavailable"] is not True:
                return 400, {}
            request.complete = True
            self.changed.notify_all()
            return 200, {"accepted": True}
