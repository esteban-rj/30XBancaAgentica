import http.client
import json
import os
import secrets
import sqlite3
import time
from contextlib import closing
from decimal import Decimal
from pathlib import Path

from banking.belo_oauth import EXPANDED_SCOPES
from banking.staging_ledger import binding_for


SERVICES = {"provider": 8094, "payments": 8080, "hermes": 8090}


def require(condition, description):
    if not condition:
        raise RuntimeError(description)


def request(service, path, payload=None, *, headers=None, expected=200):
    method = "GET" if payload is None else "POST"
    data = None if payload is None else json.dumps(payload).encode()
    headers = {"Content-Type": "application/json", **(headers or {})}
    if service == "payments":
        headers["Host"] = "127.0.0.1:18080"
    with closing(http.client.HTTPConnection(service, SERVICES[service], timeout=35)) as connection:
        connection.request(method, path, data, headers)
        with connection.getresponse() as response:
            require(response.status == expected, f"{service} {method} {path} returned HTTP {response.status}, expected {expected}.")
            return json.loads(response.read()) if expected != 202 else None, response.getheader("Set-Cookie")


class MCP:
    def __init__(self, token):
        self.headers = {"Authorization": "Bearer " + token}
        self.sequence = 0

    def rpc(self, method, params=None):
        self.sequence += 1
        body = {"jsonrpc": "2.0", "id": self.sequence, "method": method, "params": params or {}}
        result, _ = request("provider", "/mcp", body, headers=self.headers)
        require(result.get("id") == self.sequence and "result" in result, "Invalid staging JSON-RPC response.")
        return result["result"]

    def initialize(self):
        info = self.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                       "clientInfo": {"name": "staging-integration", "version": "1"}})
        require(info["serverInfo"]["name"] == "synthetic-belo-staging", "Expected the isolated synthetic provider.")
        self.headers["MCP-Protocol-Version"] = info["protocolVersion"]
        request("provider", "/mcp", {"jsonrpc": "2.0", "method": "notifications/initialized"},
                headers=self.headers, expected=202)

    def call(self, name, arguments, key=None, *, error=False):
        params = {"name": name, "arguments": arguments}
        if key is not None:
            params["_meta"] = {"idempotencyKey": key}
        result = self.rpc("tools/call", params)
        require(bool(result.get("isError")) == error, f"Unexpected MCP outcome for {name}.")
        return result.get("structuredContent")

    def funds(self, unit):
        return next((Decimal(item["amount"]) for item in self.call("belo_get_balances", {})["balances"]
                     if item["currency"] == unit), Decimal(0))


class Owner:
    def __init__(self):
        request("payments", "/api/dashboard", expected=401)
        request("payments", "/api/belo/market-performance", expected=401)
        response, cookie = request("payments", "/api/login", {"key": os.environ["STAGING_OWNER_SECRET"]})
        require(cookie.startswith("bank_local_owner_staging="), "Expected a staging owner session.")
        self.headers = {"Cookie": cookie.split(";", 1)[0], "X-CSRF-Token": response["csrf"]}
        dashboard = self.dashboard()
        require(dashboard["environment"] == "staging" and dashboard["paired"] and dashboard["connected"],
                "Expected a paired staging dashboard before running checks.")

    def dashboard(self):
        return request("payments", "/api/dashboard", headers=self.headers)[0]

    def decide(self, proposal, decision="approve", *, check_csrf=False):
        path = "/api/belo/approvals/" + proposal["id"]
        review, _ = request("payments", path, headers=self.headers)
        require(review["status"] == "review" and review["quote"] == proposal["quote"],
                "Owner review differs from the quoted provider reference and terms.")
        body = {"decision": decision, "fingerprint": review["fingerprint"]}
        if check_csrf:
            request("payments", path, body, headers={"Cookie": self.headers["Cookie"]}, expected=403)
            request("payments", path, {**body, "fingerprint": "0" * 64}, headers=self.headers, expected=409)
        expected = "success" if decision == "approve" else "rejected"
        for _ in range(2):
            result, _ = request("payments", path, body, headers=self.headers)
            require(result["status"] == expected, "Owner decision did not reconcile to the expected state.")


def staging_identity():
    path = Path("/gateway-data/gateway.sqlite3")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        row = db.execute("SELECT agent_profile,belo_connector FROM binding WHERE singleton=1 AND sender IS NOT NULL").fetchone()
    require(row and row[1] == binding_for("luna"), "Expected the paired Luna staging account.")
    return {"profile": row[0], "binding": row[1], "session": secrets.token_hex(32)}


def chat(identity, text):
    payload = {**identity, "turn": secrets.token_hex(32), "channel": "telegram", "text": text}
    return request("hermes", "/respond", payload)[0]["reply"]


def income_deposit(luna, identity, key, quantity):
    require("20%" in chat(identity, "activa avisos de ingresos al 20%"), "Could not enable income notifications.")
    args = {"currency": "XTS", "amount": quantity}
    start = luna.funds("XTS")
    receipt = luna.call("belo_simulate_deposit", args, key)
    require(luna.call("belo_simulate_deposit", args, key) == receipt, "A repeated deposit returned another receipt.")
    luna.call("belo_simulate_deposit", {**args, "amount": "999"}, key, error=True)
    require(luna.funds("XTS") == start + Decimal(quantity), "Deposit retry changed the credited balance.")
    scope = {**identity, "turn": secrets.token_hex(32)}
    result, _ = request("hermes", "/income-notification", {**scope, "op": "poll"})
    require("convertir" in (result["notice"] or "") and "20%" in result["notice"], "Expected the deposit conversion prompt.")
    ack, _ = request("hermes", "/income-notification", {**scope, "op": "delivered"})
    require(ack["accepted"], "Hermes did not acknowledge the deposit notification.")
    reply = chat(identity, "sí")
    expected = format(Decimal(quantity) / 5, "f").rstrip("0").rstrip(".")
    require(expected + " XTS" in reply and "conversión" in reply, "Income allocation did not use the original deposit.")
    require(luna.funds("XTS") == start + Decimal(quantity), "Calculating a deposit share changed the wallet.")


def movements(luna, sol, owner, key):
    destination = sol.funds("XTS")
    start = luna.funds("XTS")
    args = {"address": "@sol", "addressType": "BELOTAG", "currency": "XTS", "quoteAmount": "3.20"}
    proposal = luna.call("belo_preview_transfer", args, key + "-transfer")
    require(luna.call("belo_preview_transfer", args, key + "-transfer") == proposal, "Transfer proposal retry changed terms.")
    require(luna.funds("XTS") == start - Decimal("3.2") and sol.funds("XTS") == destination,
            "Transfer reservation changed the recipient balance before owner review.")
    luna.call("belo_confirm_transfer", {"transactionId": proposal["id"]}, key + "-forbidden", error=True)
    owner.decide(proposal, check_csrf=True)
    receipt_args = {"transactionId": proposal["id"]}
    for account, direction in ((luna, "debit"), (sol, "credit")):
        receipt = account.call("belo_get_transaction", receipt_args)
        require(receipt["status"] == "success" and receipt["direction"] == direction and receipt["id"] == proposal["id"],
                "Transfer receipt did not match the settled movement on both sides.")
    require(sol.funds("XTS") == destination + Decimal("3.2"), "Duplicate approval credited the recipient twice.")
    rejected = luna.call("belo_preview_transfer", args, key + "-reject")
    owner.decide(rejected, "reject")
    require(luna.funds("XTS") == start - Decimal("3.2"), "Rejected quote did not release reserved funds.")
    name = "Viajes " + key
    create = luna.call("belo_preview_create_vault", {"name": name, "currency": "XTS"}, key + "-vault")
    owner.decide(create)
    vaults = luna.call("belo_list_vaults", {"currencyCode": "XTS"})["data"]
    vault_id, = [item["id"] for item in vaults if item["details"]["name"] == name]
    sol.call("belo_get_vault", {"vaultId": vault_id}, error=True)
    before = luna.funds("XTS")
    for tool, quantity in (("belo_preview_fund_vault", "1.5"), ("belo_preview_withdraw_vault", "0.25")):
        owner.decide(luna.call(tool, {"vaultId": vault_id, "amount": quantity}, key + tool))
    require(luna.call("belo_get_vault", {"vaultId": vault_id})["balance"] == "1.25" and
            luna.funds("XTS") == before - Decimal("1.25"), "Settled vault movement changed the wrong balances.")
    merchant = sol.funds("XTS")
    link = sol.call("belo_create_collection_link", {"currency": "XTS", "amount": "0.5"}, key + "-collect")
    require(link["uri"] == "belo-staging://collect/" + link["id"], "Expected a simulation-only collection link.")
    pay = luna.call("belo_preview_pay_collection_link", {"transactionId": link["id"]}, key + "-pay-link")
    owner.decide(pay)
    links = sol.call("belo_list_collection_links", {})["data"]
    require(sol.funds("XTS") == merchant + Decimal("0.5") and
            any(item["id"] == link["id"] and item["paymentReference"] == pay["id"] for item in links),
            "The synthetic merchant did not receive the reviewed single-use payment.")
    usd, brl = luna.funds("USDT"), luna.funds("BRL")
    swap = luna.call("belo_preview_swap", {"pairCode": "USDT/BRL", "quoteCurrency": "USDT",
                     "quoteAmount": "1", "type": "SELL"}, key + "-swap")
    owner.decide(swap)
    require(luna.funds("USDT") == usd - 1 and luna.funds("BRL") == brl + 5, "Swap did not settle both currency legs.")


def check_dashboard(owner, quantity):
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        view = owner.dashboard()
        if any(row["currency"] == "XTS" and Decimal(row["amount"]) == Decimal(quantity)
               and row["direction"] == "income" for row in view["transactions"]):
            require(view["as_of"] and view["monthly"] and view["categories"] and view["daily"],
                    "Dashboard is missing the imported history and spending breakdowns.")
            require(any(entry["category"] == "shopping" for entry in view["anomalies"]),
                    "Dashboard did not flag the seeded spending anomaly against the historical baseline.")
            labels = {row["label"] for row in view["obligations"]}
            require({"Netflix", "Disney+", "Rappi Pro", "Uber One", "Claro"} <= labels
                    and isinstance(view["skills"], list),
                    "Dashboard did not include the staging obligations and active skills.")
            require(len(view["report_months"]) == 13, "Expected the current month and twelve complete months.")
            history, _ = request("payments", "/api/dashboard?month=" + view["report_months"][-1],
                                 headers=owner.headers)
            require({"Netflix", "Rappi Pro", "Claro"} <= {row.get("merchant") for row in history["transactions"]},
                    "The oldest synthetic month is missing its named recurring payments.")
            return
        time.sleep(1)
    raise RuntimeError("The staging analytics worker did not import the settled deposit into the dashboard within 90 seconds.")


def main():
    require(os.getenv("BANK_ENVIRONMENT") == "staging" and os.getenv("STAGING_TEST_RUN") == "1",
            "Run this scenario inside the staging checks service.")
    luna, sol = MCP(os.environ["STAGING_MCP_TOKEN"]), MCP(os.environ["STAGING_MCP_SOL_TOKEN"])
    for account in (luna, sol):
        account.initialize()
    descriptors = luna.rpc("tools/list")["tools"]
    require(set(EXPANDED_SCOPES) <= {item["_meta"]["stagingScope"] for item in descriptors},
            "The simulated provider is missing a published scope.")
    owner = Owner()
    identity = staging_identity()
    require(request("hermes", "/health")[0] == {"status": "ok"}, "Hermes health check failed.")
    key = secrets.token_hex(6)
    quantity = "30." + str(secrets.randbelow(890000) + 100001)
    income_deposit(luna, identity, key, quantity)
    movements(luna, sol, owner, key)
    check_dashboard(owner, quantity)
    market, _ = request("payments", "/api/belo/market-performance", headers=owner.headers)
    assets = {row["currency"] for row in luna.call("belo_get_balances", {})["balances"] if Decimal(row["amount"]) > 0}
    require(assets and {row["currency"] for row in market["assets"]} == assets,
            "The owner market view did not use the currently linked synthetic wallet.")
    print("Passed staging MCP, owner decisions, transfers, vaults, swap, Hermes deposit notifications and dashboard history.")


if __name__ == "__main__":
    main()
