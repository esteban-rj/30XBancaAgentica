import json
import time
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from threading import RLock
from urllib.parse import urlsplit
from uuid import UUID

from . import belo
from .balance_data import positive_balance_symbols
from .belo_capabilities import CAPABILITIES, PREVIEWS, arguments_for, descriptor, preview_details, render_read
from .belo_oauth import EXPANDED_SCOPES, SCOPE
from .income import HISTORY, VAULTS, analytics_page, income_page, income_share, matching_vaults


CONFIRMS = {
    "belo_preview_transfer": "belo_confirm_transfer",
    "belo_preview_swap": "belo_confirm_swap",
    "belo_preview_pix_payout": "belo_confirm_pix_payout",
}
STATUSES = {"awaiting_approval", "pending", "success", "failed", "expired", "rejected", "unknown"}
MAX_QUOTES = 64


def transaction_id(value):
    if not isinstance(value, str) or len(value) != 36:
        raise ValueError("Invalid transaction reference.")
    identifier = str(UUID(value))
    if identifier != value:
        raise ValueError("Invalid transaction reference.")
    return identifier


def timestamp(value):
    if not isinstance(value, str) or len(value) > 64:
        raise ValueError("Invalid provider expiry.")
    result = datetime.fromisoformat(value.removesuffix("Z") + "+00:00" if value.endswith("Z") else value)
    if result.tzinfo is None:
        raise ValueError("Invalid provider expiry.")
    return result.astimezone(timezone.utc)


def official_url(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 2048 or any(ord(ch) < 33 for ch in value):
        return None
    parsed = urlsplit(value)
    host = parsed.hostname or ""
    if (parsed.scheme == "https" and parsed.username is None and parsed.password is None
            and parsed.port in (None, 443) and (host == "belo.app" or host.endswith(".belo.app"))):
        return value
    return None


def operation_state(payload, identifier):
    if payload.get("id") != identifier:
        raise ValueError("Provider returned a different transaction.")
    status = payload.get("status")
    result = {"status": status if isinstance(status, str) and status in STATUSES else "unknown"}
    approval = payload.get("approval")
    if isinstance(approval, dict) and approval.get("status") in ("rejected", "expired"):
        result["status"] = approval["status"]
    if result["status"] == "awaiting_approval":
        url = official_url(payload.get("approvalUrl"))
        if url:
            result["approval_url"] = url
        expires = payload.get("approvalExpiresAt")
        if not expires and isinstance(approval, dict):
            expires = approval.get("expiresAt")
        if expires:
            result["approval_expires_at"] = timestamp(expires).isoformat()
    return result


class ExpandedBelo:
    def __init__(self, token, scope, expires):
        self.token = token
        self.scopes = frozenset(scope.split())
        if SCOPE not in self.scopes or not self.scopes <= set(EXPANDED_SCOPES):
            raise ValueError("Invalid expanded authorization.")
        if not isinstance(token, str) or not belo.BEARER.fullmatch(token):
            raise ValueError("Invalid authorization token.")
        self.expires = expires
        catalog = belo.discover_specs(token)
        self.balance = next((name for name in belo.LOCAL_BALANCE_TOOLS if name in catalog
                             and belo.permits_balance_check(catalog[name])), None)
        if self.balance is None:
            raise ValueError("belo did not expose a compatible balance tool.")
        self.available = {}
        for name, permission in CAPABILITIES.items():
            mode = "preview" if name in PREVIEWS else "read"
            if permission not in self.scopes or not belo.compatible_tool(catalog.get(name, {}), mode):
                continue
            if mode == "preview" and (not belo.compatible_tool(catalog.get(CONFIRMS[name], {}), "confirm")
                                      or "transactions:read" not in self.scopes):
                continue
            self.available[name] = mode
        self.quotes = {}
        self.turns = {}
        self.dispatched = set()
        self.lock = RLock()

    def agent_request(self, message):
        self.check_expiry()
        if message.get("op") in ("income_available", "income_page", "income_share", "analytics_page"):
            available = self.available.get(HISTORY) == "read"
            if message == {"op": "income_available"}:
                return {"available": available}
            if not available or message.get("op") == "income_available":
                raise ValueError("Deposit history unavailable.")
            if message["op"] == "analytics_page":
                return analytics_page(self.token, message)
            if message["op"] == "income_page":
                return income_page(self.token, message)
            share = income_share(self.token, message)
            if share and self.available.get(VAULTS) == "read":
                try:
                    share["vaults"] = matching_vaults(self.token, share["currency"])
                except (belo.DiscoveryError, OSError, ValueError):
                    pass
            return share
        if message == {"op": "tools"}:
            return {"tools": [{"name": self.balance, "description": "Read available balances for the linked belo account.",
                               "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
                              *[descriptor(name) for name in self.available]]}
        if message.keys() != {"op", "name", "arguments", "turn"} or message["op"] != "call":
            raise ValueError("Unsupported agent request.")
        name, args = message["name"], message["arguments"]
        if name == self.balance and args == {}:
            return {"balances": belo.read_balances(self.token, expected_tool=self.balance)}
        if not isinstance(name, str) or name not in self.available:
            raise ValueError("Tool unavailable for this connection.")
        values = arguments_for(name, args)
        if self.available[name] == "read":
            payload = belo.call_advertised(self.token, name, values, mode="read")
            return {"display": render_read(name, payload)}
        return self.preview(name, values, message["turn"])

    def check_expiry(self):
        if time.monotonic() >= self.expires:
            raise ValueError("The belo authorization expired.")

    def preview(self, name, arguments, turn):
        from .hermes_mcp import BINDING

        if not isinstance(turn, str) or not BINDING.fullmatch(turn):
            raise ValueError("A proposal requires a paired WhatsApp turn.")
        fingerprint = json.dumps([name, arguments], sort_keys=True, separators=(",", ":"))
        with self.lock:
            now = datetime.now(timezone.utc)
            prior = self.turns.get(turn)
            if prior is not None:
                previous, identifier = prior
                if previous != fingerprint:
                    raise ValueError("This message already requested a different proposal.")
                return self.preview_reply(self.quotes[identifier], now)
            if len(self.quotes) >= MAX_QUOTES:
                raise ValueError("Reconnect the account to create more proposals.")
            payload = belo.call_advertised(self.token, name, arguments, mode="preview")
            quote = preview_details(name, arguments, payload)
            identifier = transaction_id(quote["id"])
            reply = self.preview_reply(quote, datetime.now(timezone.utc))
            if identifier in self.quotes and self.quotes[identifier] != quote:
                raise ValueError("Provider reused the reference for different terms.")
            self.quotes[identifier] = quote
            self.turns[turn] = (fingerprint, identifier)
            return reply

    def preview_reply(self, quote, now):
        if now >= timestamp(quote["expires_at"]) or quote["id"] in self.dispatched:
            raise ValueError("This proposal is expired or already reviewed.")
        details = "\n".join(f"{label} · {value}" for label, value in quote["details"])
        return {"display": "📋 Cotización de belo\n" + details, "proposal_id": quote["id"]}

    def owner_request(self, message):
        self.check_expiry()
        if message == {"op": "market_assets"}:
            assets = positive_balance_symbols(belo.read_balances(self.token, expected_tool=self.balance))
            self.check_expiry()
            return {"assets": assets}
        if message.keys() != {"op", "id"}:
            raise ValueError("Unsupported owner request.")
        identifier = transaction_id(message["id"])
        operation = message["op"]
        with self.lock:
            quote = self.quotes.get(identifier)
            if quote is None:
                raise ValueError("Proposal does not belong to this connection.")
            if operation == "quote":
                return {"quote": quote}
            if operation == "status":
                if identifier not in self.dispatched:
                    return {"status": "unknown"}
                payload = belo.call_advertised(self.token, "belo_get_transaction",
                                               {"transactionId": identifier}, mode="read")
                return operation_state(payload, identifier)
            if (operation != "confirm" or timestamp(quote["expires_at"]) <= datetime.now(timezone.utc)
                    or identifier in self.dispatched):
                raise ValueError("This proposal cannot be confirmed.")
            self.dispatched.add(identifier)
            payload = belo.call_advertised(self.token, CONFIRMS[quote["operation"]],
                                           {"transactionId": identifier}, mode="confirm")
            return operation_state(payload, identifier)


@contextmanager
def expanded_broker(binding, token, scope, expires):
    from .hermes_mcp import APPROVAL_DIRECTORY, GRANT_DIRECTORY, serve_rpc

    bridge = ExpandedBelo(token, scope, expires)
    with ExitStack() as sockets:
        sockets.enter_context(serve_rpc(binding, GRANT_DIRECTORY, expires, bridge.agent_request))
        sockets.enter_context(serve_rpc(binding, APPROVAL_DIRECTORY, expires, bridge.owner_request))
        yield bridge
