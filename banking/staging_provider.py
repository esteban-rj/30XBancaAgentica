import hashlib
import hmac
import json
import os
import re
import secrets
import socket
import stat
from contextlib import ExitStack, contextmanager
from decimal import Decimal, localcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .balance_data import positive_balance_symbols
from .belo import VERSIONS
from .belo_capabilities import CAPABILITIES, bounded_summary, instant, render_read
from .hermes_mcp import APPROVAL_DIRECTORY, GRANT_DIRECTORY, serve_rpc
from .income import PAGE_SIZE, VAULTS, projected_vaults
from .recurring_fixture import RECURRING_MERCHANTS, STATEMENT
from .staging_catalog import SCOPES, STAGING_PREVIEWS, catalog, checked_arguments
from .staging_ledger import ACCOUNTS, FIXTURE_CARD, NETWORKS, TURN, StagingLedger, amount, asset, binding_for, iso, peer


MAX_RPC_BYTES = 32768
ANALYTIC_CATEGORIES = frozenset(("housing", "utilities", "food", "transport", "leisure", "shopping", "salary",
                                 "freelance", "deposit", "transfer", "withdrawal", "pix_payout", "swap", "vault", "payment", "other"))
CHAT_QUOTE_LABELS = {"Titular simulado": "Titular", "Cobro simulado": "Cobro", "Tipo de cambio simulado": "Tipo de cambio",
                     "Tarjeta simulada": "Tarjeta"}


def contact(account):
    other = peer(account)
    return {"name": ACCOUNTS[other], "nickname": other, "id": binding_for(other)[:24],
            "accounts": [{"addresses": [{"addressType": "BELOTAG", "address": "@" + other}]}]}


def vault_data(ledger, db, account, vault):
    return {"id": str(vault["id"]), "details": {"name": vault["name"]}, "currencyCode": vault["currency"],
            "balance": amount(ledger.balance(db, account, str(vault["id"]), vault["currency"])),
            "isYieldActive": False, "rate": "0%",
            "earned": dict.fromkeys(("total", "today", "yesterday", "week", "month", "year"), "0")}


def transaction(db, account, identifier):
    row = db.execute("SELECT body FROM history WHERE account=? AND id=?", (account, identifier)).fetchone()
    if row:
        return json.loads(row[0])
    row = db.execute("SELECT * FROM proposals WHERE account=? AND id=?", (account, identifier)).fetchone()
    if not row:
        raise ValueError("Synthetic transaction unavailable.")
    plan = json.loads(row["plan"])
    events = plan["events"]
    data = {"id": identifier, "status": row["state"], "createdAt": plan.get("createdAt", iso(row["expires"] - 600)),
            "type": row["operation"].removeprefix("belo_preview_")}
    if events:
        data.update(currency=events[0]["currency"], amount=events[0]["amount"])
    return data


def collection_data(row, now):
    status = ("paid" if row["paid"] else "expired" if now >= row["expires"]
              else "awaiting_approval" if row["pending"] else "open")
    return {"id": row["id"], "uri": "belo-staging://collect/" + row["id"], "status": status, "amount": row["amount"],
            "currency": row["currency"], "expiresAt": iso(row["expires"]), "paymentReference": row["paid"]}


def collection_line(item):
    status = {"paid": "pagado", "expired": "vencido", "awaiting_approval": "en revisión", "open": "abierto"}
    return (f"{item['amount']} {item['currency']} · {status[item['status']]} · vence {item['expiresAt']}\n"
            f"{item['uri']}")


def read_tool(ledger, db, account, name, args):
    if name == "belo_get_balances":
        return ledger.balances(db, account)
    if name == "belo_list_transactions":
        return ledger.history(db, account, args)
    if name == "belo_get_transaction":
        return transaction(db, account, args["transactionId"])
    if name == "belo_list_collection_links":
        rows = db.execute("SELECT * FROM collection_links WHERE merchant=? ORDER BY expires DESC,id LIMIT 20", (account,))
        return {"data": [collection_data(row, ledger.clock()) for row in rows]}
    if name == "belo_list_payments":
        return ledger.history(db, account, {"type": "payment", "limit": 20})
    if name == "belo_get_vault":
        return vault_data(ledger, db, account, ledger.vault(db, account, args["vaultId"]))
    if name == "belo_list_vaults":
        rows = db.execute("SELECT * FROM vaults WHERE account=? ORDER BY id", (account,))
        return {"data": [vault_data(ledger, db, account, row) for row in rows
                         if "currencyCode" not in args or asset(args["currencyCode"]) == row["currency"]][:100]}
    if name == "belo_get_contact":
        result = contact(account)
        if args["contactId"] != result["id"]:
            raise ValueError("Unknown synthetic contact.")
        return result
    if name == "belo_list_contacts":
        result = contact(account)
        matches = (args.get("addressType", "BELOTAG") == "BELOTAG" and
                   args.get("search", "").casefold() in (result["name"] + " " + result["nickname"]).casefold())
        return {"data": [result] if matches else []}
    if name == "belo_get_transfer_networks":
        return {"currency": asset(args["currency"]), "networks": [
            {"addressType": network, "available": True, "minAmount": "0.000000000000000001",
             "maxAmount": "999999999999999999999999999999999999", "fee": "0"} for network in NETWORKS]}
    if name == "belo_get_deposit_addresses":
        unit = asset(args.get("currency", "USDT"))
        return {"data": [{"currencyCode": unit, "network": "STAGING", "value": f"staging-{account}-{unit}"}]}
    if name == "belo_find_pix_recipient":
        return {"data": [{"name": ACCOUNTS[peer(account)], "addressType": "PIX"}]}
    if name == "belo_get_pix_payout_price":
        return {"pairCode": "USDT/BRL", "price": "5"}
    if name == "belo_list_cards":
        status = db.execute("SELECT card FROM accounts WHERE id=?", (account,)).fetchone()[0]
        prepaid = amount(ledger.balance(db, account, FIXTURE_CARD, "USDT"))
        return {"data": [{"name": "Tarjeta de " + ACCOUNTS[account], "status": status},
                         {"name": "Tarjeta prepaga de prueba", "status": "simulada", "balance": prepaid, "currency": "USDT"}]}
    if name == "belo_list_end_users":
        rows = db.execute("SELECT id,name FROM end_users WHERE account=? ORDER BY id LIMIT 100", (account,))
        return {"data": [dict(row) for row in rows]}
    raise ValueError("Unknown synthetic capability.")


def display(name, result):
    if name in CAPABILITIES:
        if (name == "belo_get_transaction" and result.get("fundingSource") == FIXTURE_CARD
                and result.get("receipt", {}).get("network") == "Tarjeta prepaga simulada"):
            result = {**result, "receipt": {**result["receipt"], "network": "Tarjeta prepaga"}}
        return render_read(name, result)
    if name == "belo_list_payments":
        return render_read("belo_list_transactions", result)
    if name == "belo_list_collection_links":
        return bounded_summary("Tus enlaces de cobro", [collection_line(row) for row in result["data"]])
    if name == "belo_list_cards":
        cards = []
        for row in result["data"]:
            if "balance" in row:
                cards.append(f"Tarjeta prepaga · {row['balance']} {row['currency']}")
            else:
                status = {"active": "activa", "frozen": "congelada"}.get(row["status"], row["status"])
                cards.append(f"{row['name']} · {status}")
        return bounded_summary("Tus tarjetas", cards)
    return bounded_summary("Usuarios registrados", [row["name"] for row in result["data"]])


def quote_display(quote):
    lines = ["Cotización para revisar"]
    for label, value in quote["details"]:
        if label == "Operación" and value == "Registrar usuario ficticio":
            value = "Registrar usuario"
        lines.append(f"{CHAT_QUOTE_LABELS.get(label, label)} · {value}")
    return "\n".join(lines)


def history_window(message, required):
    if message.keys() != required | {"op", "from", "to", "page"}:
        raise ValueError("Invalid synthetic history query.")
    if instant(message["from"]) > instant(message["to"]):
        raise ValueError("Invalid synthetic history range.")
    return {key: message[key] for key in ("from", "to", "page")} | {"limit": PAGE_SIZE}


def analytics_row(row):
    direction = {"debit": "expense", "credit": "income"}.get(row["direction"], "other")
    if row["type"] == "swap":
        direction = "exchange"
    result = {"id": hashlib.sha256(row["id"].encode()).hexdigest(), "date": row["createdAt"][:10],
              "occurred_at": row["createdAt"], "currency": row["currency"], "amount": row["amount"],
              "direction": direction, "category": row["category"] if row["category"] in ANALYTIC_CATEGORIES else "other"}
    if row.get("fundingSource") == STATEMENT and row.get("description") in RECURRING_MERCHANTS:
        result["merchant"] = row["description"]
    return result


class StagingProvider:
    def __init__(self, ledger, account):
        binding_for(account)
        self.ledger = ledger
        self.account = account

    def call(self, name, arguments, turn=None, *, chat=False):
        if not isinstance(name, str) or name not in SCOPES:
            raise ValueError("Tool unavailable for this account.")
        args = checked_arguments(name, arguments)
        with self.ledger.transaction() as db:
            if name in STAGING_PREVIEWS or name in ("belo_simulate_deposit", "belo_create_collection_link"):
                row = self.ledger.propose(db, self.account, name, args, turn)
                if name == "belo_create_collection_link":
                    link = db.execute("SELECT * FROM collection_links WHERE merchant=? AND id=?", (self.account, row["id"])).fetchone()
                    item = collection_data(link, self.ledger.clock())
                    return {"display": "Enlace para cobrar a la otra cuenta de Ana de Belo\n" + collection_line(item)} if chat else item
                if name == "belo_simulate_deposit":
                    msg = f"Depósito recibido · {args['amount']} {asset(args['currency'])}\nReferencia {row['id']}"
                    return {"display": msg} if chat else transaction(db, self.account, row["id"])
                quote = json.loads(row["quote"])
                if not chat:
                    return {"id": row["id"], "status": row["state"], "quote": quote}
                if row["state"] != "awaiting_approval":
                    raise ValueError("This synthetic quote has already been reviewed or expired.")
                return {"display": quote_display(quote), "proposal_id": row["id"]}
            result = read_tool(self.ledger, db, self.account, name, args)
            if chat and name != "belo_get_balances":
                return {"display": display(name, result)}
            return result

    def agent(self, message):
        if message == {"op": "tools"}:
            return {"tools": catalog()}
        if message == {"op": "income_available"}:
            return {"available": True}
        if message.keys() == {"op", "name", "arguments", "turn"} and message["op"] == "call":
            return self.call(message["name"], message["arguments"], message["turn"], chat=True)
        with self.ledger.transaction() as db:
            if message.get("op") == "history_export" and message.keys() <= {"op", "page", "limit"}:
                history = self.ledger.history(db, self.account, {"page": message.get("page", 1),
                                                                 "limit": message.get("limit", 50)})
                return {"transactions": history["data"], "next": history["pagination"]["nextPage"]}
            if message.get("op") == "analytics_page":
                args = history_window(message, set())
                history = self.ledger.history(db, self.account, args, include_start=True)
                return {"transactions": [analytics_row(row) for row in history["data"]],
                        "next": history["pagination"]["nextPage"]}
            if message.get("op") not in ("income_page", "income_share"):
                raise ValueError("Unsupported agent operation.")
            sharing = message["op"] == "income_share"
            args = history_window(message, {"scope", "event", "share"} if sharing else set())
            history = self.ledger.history(db, self.account, {**args, "type": "deposit"})
            deposits = [(hashlib.sha256(row["id"].encode()).digest(), row) for row in history["data"]]
            if not sharing:
                return {"deposits": [key.hex() for key, _ in deposits], "next": history["pagination"]["nextPage"]}
            if (type(message["share"]) is not int or not 1 <= message["share"] <= 100
                    or not all(isinstance(message[field], str) and TURN.fullmatch(message[field]) for field in ("scope", "event"))):
                raise ValueError("Invalid deposit scope.")
            for key, row in deposits:
                event_id = hmac.digest(bytes.fromhex(message["scope"]), key, "sha256").hex()
                if hmac.compare_digest(event_id, message["event"]):
                    with localcontext() as precision:
                        precision.prec = 90
                        share = format(Decimal(row["amount"]) * message["share"] / 100, "f")
                    unit = row["currency"]
                    vaults = read_tool(self.ledger, db, self.account, VAULTS, {"currencyCode": unit})
                    return {"amount": share.rstrip("0").rstrip(".") if "." in share else share,
                            "currency": unit, "vaults": projected_vaults(vaults, unit)}
            return {}

    def owner(self, message):
        if message == {"op": "market_assets"}:
            with self.ledger.transaction() as db:
                return {"assets": positive_balance_symbols(self.ledger.balances(db, self.account)["balances"])}
        return self.ledger.owner(self.account, message)


def rpc_result(provider, message):
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        raise ValueError("Invalid JSON-RPC envelope.")
    method, params = message.get("method"), message.get("params", {})
    if method != "notifications/initialized" and type(message.get("id")) not in (int, str):
        raise ValueError("JSON-RPC requests require a request ID.")
    if not isinstance(params, dict):
        raise ValueError("Invalid request parameters.")
    if method == "initialize":
        version = params.get("protocolVersion")
        return {"protocolVersion": version if version in VERSIONS else VERSIONS[0], "capabilities": {"tools": {}},
                "serverInfo": {"name": "synthetic-belo-staging", "version": "1.0"}}
    if method == "notifications/initialized" and "id" not in message:
        return None
    if method == "tools/list":
        return {"tools": catalog()}
    if method == "tools/call":
        name = params.get("name")
        meta = params.get("_meta", {})
        key = meta.get("idempotencyKey") if isinstance(meta, dict) else None
        turn = hashlib.sha256(key.encode()).hexdigest() if isinstance(key, str) and 1 <= len(key) <= 256 else None
        try:
            result = provider.call(name, params.get("arguments", {}), turn)
        except (ValueError, TypeError) as error:
            return {"isError": True, "content": [{"type": "text", "text": str(error)}]}
        return {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}], "structuredContent": result}
    raise KeyError("Unknown MCP method.")


def http_handler(services):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            if self.path != "/mcp":
                return self.send_error(404)
            auth = self.headers.get("Authorization", "")
            service = next((provider for token, provider in services.items()
                            if auth.isascii() and hmac.compare_digest("Bearer " + token, auth)), None)
            if not service:
                return self.send_error(401)
            raw_length = self.headers.get("Content-Length", "")
            if not re.fullmatch(r"[0-9]{1,5}", raw_length) or not 0 < int(raw_length) <= MAX_RPC_BYTES:
                return self.send_error(413)
            identifier = None
            try:
                message = json.loads(self.rfile.read(int(raw_length)))
                identifier = message.get("id") if isinstance(message, dict) else None
                result = rpc_result(service, message)
                if result is None:
                    self.send_response(202)
                    self.end_headers()
                    return
                response = {"result": result}
            except KeyError:
                response = {"error": {"code": -32601, "message": "Unknown method."}}
            except (ValueError, TypeError, RecursionError):
                response = {"error": {"code": -32600, "message": "Invalid request."}}
            payload = json.dumps({"jsonrpc": "2.0", "id": identifier, **response}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
    return Handler


def clear_stale(binding, directory):
    path = directory / binding
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.geteuid():
        raise ValueError("Unexpected staging socket path.")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        try:
            client.connect(str(path))
        except ConnectionRefusedError:
            path.unlink()
        else:
            raise ValueError("A staging provider is already running.")


@contextmanager
def provider_sockets(providers, grant_dir=GRANT_DIRECTORY, approval_dir=APPROVAL_DIRECTORY):
    with ExitStack() as stack:
        for directory in (grant_dir, approval_dir):
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        for account, provider in providers.items():
            binding = binding_for(account)
            for directory, dispatch in ((grant_dir, provider.agent), (approval_dir, provider.owner)):
                clear_stale(binding, directory)
                stack.enter_context(serve_rpc(binding, directory, float("inf"), dispatch))
        yield


def main():
    if os.environ.get("BANK_ENVIRONMENT") != "staging":
        raise SystemExit("The synthetic provider requires the staging environment.")
    os.umask(0o077)
    path = Path(os.environ.get("STAGING_PROVIDER_DB", "/data/staging-provider.sqlite3"))
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    ledger = StagingLedger(path)
    providers = {account: StagingProvider(ledger, account) for account in ACCOUNTS}
    tokens = {"luna": os.environ.get("STAGING_MCP_TOKEN"), "sol": os.environ.get("STAGING_MCP_SOL_TOKEN")}
    services = {}
    for account, token in tokens.items():
        if token is None:
            token = secrets.token_hex(32)
        if token in services or not re.fullmatch(r"[A-Za-z0-9._~-]{16,256}", token):
            raise ValueError("Choose distinct staging MCP tokens of at least sixteen characters.")
        services[token] = providers[account]
    with provider_sockets(providers), ThreadingHTTPServer(("", int(os.environ.get("STAGING_MCP_PORT", 8094))),
                                                         http_handler(services)) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
