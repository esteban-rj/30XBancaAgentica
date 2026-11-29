import hashlib
import hmac
import http.client
import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
from decimal import Decimal
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from banking import belo
from banking.belo import VERSIONS
from banking.belo_oauth import EXPANDED_SCOPES
from banking.hermes_mcp import BeloSession, approval_request
from banking.staging_catalog import SCOPES, STAGING_PREVIEWS
from banking.staging_ledger import StagingLedger, binding_for, iso
from banking.staging_provider import StagingProvider, http_handler, provider_sockets
from gateway.intent import REFERENCE_ALIAS, prepare_message


def turn(label):
    return hashlib.sha256(label.encode()).hexdigest()


class ProviderTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.TemporaryDirectory()
        self.addCleanup(self.root.cleanup)
        self.path = Path(self.root.name) / "wallets.sqlite3"
        self.now = 1795971600
        self.restart()

    def restart(self):
        ledger = StagingLedger(self.path, lambda: self.now)
        self.luna = StagingProvider(ledger, "luna")
        self.sol = StagingProvider(ledger, "sol")

    def funds(self, provider, unit):
        return next((Decimal(r["amount"]) for r in provider.call("belo_get_balances", {})["balances"]
                     if r["currency"] == unit), Decimal(0))

    def transfer(self, qty, key):
        return self.luna.call("belo_preview_transfer",
                              {"currency": "USDT", "address": "@sol", "addressType": "BELOTAG", "quoteAmount": qty},
                              turn(key), chat=True)["proposal_id"]

    def confirm(self, provider, identifier):
        return provider.owner({"op": "confirm", "id": identifier})["status"]

    def test_reservation_concurrent_confirm_restart_and_receipts(self):
        initial = self.funds(self.luna, "USDT")
        destination = self.funds(self.sol, "USDT")
        debit = str(initial - 1)
        with ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(self.transfer, debit, key) for key in ("one", "two")]
        successful = [f.result() for f in futures if not f.exception()]
        self.assertEqual(len(successful), 1)
        identifier, = successful
        self.assertEqual(self.funds(self.luna, "USDT"), 1)
        self.assertEqual(self.funds(self.sol, "USDT"), destination)
        self.assertEqual(self.confirm(self.sol, identifier), "unknown")
        self.assertEqual(self.sol.owner({"op": "quote", "id": identifier}), {"quote": None})
        self.restart()
        with ThreadPoolExecutor(4) as pool:
            statuses = list(pool.map(lambda _: self.confirm(self.luna, identifier), range(8)))
        self.assertEqual(statuses, ["success"] * 8)
        self.assertEqual(self.funds(self.luna, "USDT"), 1)
        self.assertEqual(self.funds(self.sol, "USDT"), destination + Decimal(debit))
        for provider, flow in ((self.luna, "debit"), (self.sol, "credit")):
            receipt = provider.call("belo_get_transaction", {"transactionId": identifier})
            self.assertEqual((receipt["id"], receipt["direction"], receipt["amount"]), (identifier, flow, debit))
        self.restart()
        self.assertEqual(self.confirm(self.luna, identifier), "success")
        self.assertEqual(self.funds(self.sol, "USDT"), destination + Decimal(debit))

    def test_transfer_migration_and_internal_movements_are_not_deposit_notices(self):
        one = self.transfer("5", "posted")
        self.assertEqual(self.confirm(self.luna, one), "success")
        pending = self.transfer("3", "pending")
        with closing(self.luna.ledger.connect()) as db, db:
            db.execute("UPDATE history SET kind='deposit',body=json_set(body,'$.type','deposit') WHERE id=? AND account='sol'", (one,))
            db.execute("UPDATE proposals SET plan=json_set(plan,'$.events[1].type','deposit') WHERE id=?", (pending,))
        before = self.funds(self.sol, "USDT")
        self.restart()
        self.assertEqual(self.funds(self.sol, "USDT"), before)
        self.assertEqual(self.confirm(self.luna, pending), "success")
        window = {"from": iso(self.now-1), "to": iso(self.now+1), "page": 1}
        for reference in (one, pending):
            receipt = self.sol.call("belo_get_transaction", {"transactionId": reference})
            self.assertEqual((receipt["type"], receipt["direction"], receipt["category"]), ("transfer", "credit", "transfer"))
        self.assertEqual(self.sol.agent({"op": "income_page", **window})["deposits"], [])
        incoming = self.sol.agent({"op": "analytics_page", **window})["transactions"]
        self.assertEqual({(row["direction"], row["category"]) for row in incoming}, {("income", "transfer")})
        for tool, args in (
            ("belo_preview_fund_vault", {"vaultId": "1", "amount": "10"}),
            ("belo_preview_withdraw_vault", {"vaultId": "1", "amount": "4"}),
            ("belo_preview_swap", {"pairCode": "BTC/USDT", "quoteCurrency": "USDT", "quoteAmount": "6", "type": "BUY"}),
        ):
            quote = self.luna.call(tool, args, turn(tool))
            self.assertEqual(self.confirm(self.luna, quote["id"]), "success")
        self.assertEqual(self.luna.agent({"op": "income_page", **window})["deposits"], [])
        activity = self.luna.agent({"op": "analytics_page", **window})["transactions"]
        self.assertEqual({(row["direction"], row["category"]) for row in activity},
                         {("expense", "transfer"), ("other", "vault"), ("exchange", "swap")})
        with closing(self.luna.ledger.connect()) as db:
            allowance = db.execute("SELECT created,id FROM history WHERE kind='allowance' AND account='luna' LIMIT 1").fetchone()
        exact = {"from": iso(datetime.fromisoformat(allowance[0].replace("Z", "+00:00")).timestamp()-0.001),
                 "to": allowance[0], "page": 1}
        self.assertEqual(self.luna.agent({"op": "income_page", **exact})["deposits"], [])
        records = self.luna.agent({"op": "analytics_page", **exact})["transactions"]
        allowance_row, = [row for row in records if row["id"] == turn(allowance[1])]
        self.assertEqual(allowance_row["direction"], "other")

    def test_rejection_expiry_and_conflicting_turn(self):
        initial = self.funds(self.luna, "USDT")
        identifier = self.transfer("11", "one")
        self.assertEqual(identifier, self.transfer("11", "one"))
        with self.assertRaises(ValueError):
            self.transfer("12", "one")
        self.assertEqual(self.luna.owner({"op": "reject", "id": identifier})["status"], "rejected")
        self.assertEqual(self.confirm(self.luna, identifier), "rejected")
        expired = self.transfer("10", "two")
        self.now += 601
        self.assertEqual(self.confirm(self.luna, expired), "expired")
        self.assertEqual(self.funds(self.luna, "USDT"), initial)
        self.assertEqual(self.sol.owner({"op": "status", "id": expired}), {"status": "unknown"})

    def test_catalog_and_vault_card_end_user_payment_workflows(self):
        catalog = self.luna.agent({"op": "tools"})["tools"]
        self.assertTrue(set(EXPANDED_SCOPES) <= set(SCOPES.values()))
        self.assertEqual({tool["name"] for tool in catalog}, set(SCOPES))
        args = {"currency": "XYZ", "amount": "51.123456789012345678"}
        deposit = self.luna.call("belo_simulate_deposit", args, turn("incoming"))
        self.restart()
        self.assertEqual(deposit, self.luna.call("belo_simulate_deposit", args, turn("incoming")))
        self.assertEqual(self.funds(self.luna, "XYZ"), Decimal(args["amount"]))
        self.assertEqual(self.funds(self.sol, "XYZ"), 0)
        with self.assertRaises(ValueError):
            self.luna.call("belo_simulate_deposit", {**args, "amount": "2"}, turn("incoming"))
        def approved(name, arguments):
            proposal = self.luna.call(name, arguments, turn(str(arguments)), chat=True)
            self.assertEqual(self.confirm(self.luna, proposal["proposal_id"]), "success")
            return proposal["proposal_id"]
        approved("belo_preview_create_vault", {"name": "Reserva", "currency": "XYZ"})
        vault, = self.luna.call("belo_list_vaults", {"currencyCode": "XYZ"})["data"]
        with self.assertRaises(ValueError):
            self.sol.call("belo_get_vault", {"vaultId": vault["id"]})
        approved("belo_preview_fund_vault", {"vaultId": vault["id"], "amount": "10"})
        self.assertEqual(self.funds(self.luna, "XYZ"), Decimal(args["amount"]) - 10)
        approved("belo_preview_withdraw_vault", {"vaultId": vault["id"], "amount": "4"})
        self.assertEqual(self.luna.call("belo_get_vault", {"vaultId": vault["id"]})["balance"], "6")
        payment = approved("belo_preview_payment", {"merchant": "Café", "amount": "2", "currency": "XYZ"})
        self.assertEqual(self.luna.call("belo_list_payments", {})["data"][0]["id"], payment)
        approved("belo_preview_set_card_status", {"status": "frozen"})
        self.assertEqual(self.luna.call("belo_list_cards", {})["data"][0]["status"], "frozen")
        self.assertEqual(self.sol.call("belo_list_cards", {})["data"][0]["status"], "active")
        approved("belo_preview_create_end_user", {"name": "Ada"})
        self.assertIn("Ada", str(self.luna.call("belo_list_end_users", {})))
        self.assertNotIn("Ada", str(self.sol.call("belo_list_end_users", {})))

    def test_staging_merchant_link_replays_scope_expiry_and_single_settlement(self):
        args = {"currency": "USDT", "amount": "4.25"}
        start = self.funds(self.luna, "USDT")
        recipient = self.funds(self.sol, "USDT")
        link = self.sol.call("belo_create_collection_link", args, turn("issue"))
        self.assertEqual(link, self.sol.call("belo_create_collection_link", args, turn("issue")))
        self.assertEqual(link["uri"], "belo-staging://collect/" + link["id"])
        self.assertEqual(prepare_message("Paga " + link["uri"], allow_belo_reference=True, allow_staging_collection=True),
                         ("Paga " + REFERENCE_ALIAS, link["id"]))
        message = self.sol.call("belo_create_collection_link", args, turn("issue"), chat=True)["display"]
        self.assertIn("Enlace para cobrar a la otra cuenta de Ana de Belo", message)
        self.assertTrue(message.endswith(link["uri"]))
        self.assertEqual(self.luna.call("belo_list_collection_links", {})["data"], [])
        self.assertEqual(self.sol.call("belo_list_collection_links", {})["data"], [link])
        self.assertEqual(self.funds(self.sol, "USDT"), recipient)
        pay = {"transactionId": link["id"]}
        with self.assertRaises(ValueError):
            self.sol.call("belo_preview_pay_collection_link", pay, turn("self"))
        rejected = self.luna.call("belo_preview_pay_collection_link", pay, turn("reject"))
        self.assertEqual(self.luna.owner({"op": "reject", "id": rejected["id"]})["status"], "rejected")
        self.assertEqual(self.sol.call("belo_list_collection_links", {})["data"][0]["status"], "open")
        self.restart()
        with ThreadPoolExecutor(2) as pool:
            candidates = [pool.submit(self.luna.call, "belo_preview_pay_collection_link", pay, turn(str(i))) for i in range(2)]
        accepted = [proposal.result() for proposal in candidates if not proposal.exception()]
        self.assertEqual(len(accepted), 1)
        proposal, = accepted
        self.assertEqual(self.sol.call("belo_list_collection_links", {})["data"][0]["status"], "awaiting_approval")
        self.assertEqual(self.funds(self.sol, "USDT"), recipient)
        self.assertEqual(self.confirm(self.sol, proposal["id"]), "unknown")
        self.assertEqual(self.confirm(self.luna, proposal["id"]), "success")
        self.assertEqual(self.confirm(self.luna, proposal["id"]), "success")
        self.assertEqual(self.funds(self.luna, "USDT"), start - Decimal("4.25"))
        self.assertEqual(self.funds(self.sol, "USDT"), recipient + Decimal("4.25"))
        paid, = self.sol.call("belo_list_collection_links", {})["data"]
        self.assertEqual((paid["status"], paid["paymentReference"]), ("paid", proposal["id"]))
        deposits = self.sol.agent({"op": "income_page", "from": iso(self.now-1), "to": iso(self.now+1), "page": 1})
        self.assertEqual(deposits["deposits"], [turn(proposal["id"])])
        with self.assertRaises(ValueError):
            self.luna.call("belo_preview_pay_collection_link", pay, turn("again"))
        expiring = self.sol.call("belo_create_collection_link", args, turn("expiring"))
        self.now += 86399
        pending = self.luna.call("belo_preview_pay_collection_link", {"transactionId": expiring["id"]}, turn("late"))
        self.assertEqual(pending["quote"]["expires_at"], expiring["expiresAt"])
        self.now += 2
        self.assertEqual(self.confirm(self.luna, pending["id"]), "expired")
        self.assertEqual(self.funds(self.luna, "USDT"), start - Decimal("4.25"))
        self.assertEqual(self.sol.call("belo_create_collection_link", args, turn("expiring"))["status"], "expired")

    def test_chat_quotes_preserve_owner_terms_and_user_labels_after_restart(self):
        name = "belo_preview_create_end_user"
        args = {"name": "Registrar usuario ficticio"}
        key = turn("same words as the operation label")
        opened = self.luna.call(name, args, key)
        self.restart()
        review = self.luna.call(name, args, key, chat=True)
        self.assertEqual(review, {"proposal_id": opened["id"], "display":
                         "Cotización para revisar\nOperación · Registrar usuario\nNombre · Registrar usuario ficticio"})
        self.assertEqual(self.luna.owner({"op": "quote", "id": opened["id"]})["quote"], opened["quote"])
        self.assertEqual(self.luna.owner({"op": "status", "id": opened["id"]})["status"], "awaiting_approval")

    def test_chat_card_deposit_and_receipt_copy(self):
        text = self.luna.call("belo_list_cards", {}, chat=True)["display"]
        self.assertIn("Tarjeta prepaga · ", text)
        self.assertTrue(text.startswith("Tus tarjetas\n"))
        self.assertNotRegex(text, "simulad|de prueba")
        args = {"currency": "COP", "amount": "137"}
        receipt = self.luna.call("belo_simulate_deposit", args, turn("deposit text"))
        credited = self.luna.call("belo_simulate_deposit", args, turn("deposit text"), chat=True)
        self.assertEqual(credited["display"], "Depósito recibido · 137 COP\nReferencia " + receipt["id"])
        with closing(self.luna.ledger.connect()) as db:
            card_id, = db.execute("SELECT id FROM history WHERE account='luna' AND kind='allowance' LIMIT 1").fetchone()
        query = {"transactionId": card_id}
        self.assertEqual(self.luna.call("belo_get_transaction", query)["receipt"]["network"], "Tarjeta prepaga simulada")
        details = self.luna.call("belo_get_transaction", query, chat=True)["display"]
        self.assertIn("Referencia " + card_id, details)
        self.assertIn("Red · Tarjeta prepaga", details)
        self.assertNotIn("simulada", details)

    def test_swaps_pix_preview_terms_and_both_balance_legs(self):
        usdt = self.funds(self.luna, "USDT")
        btc = self.funds(self.luna, "BTC")
        quote = self.luna.call("belo_preview_swap", {"pairCode": "BTC/USDT", "type": "BUY",
                               "quoteCurrency": "USDT", "quoteAmount": "600"}, turn("swap"))
        self.assertIn("0.01 BTC", str(quote["quote"]["details"]))
        self.assertEqual(self.confirm(self.luna, quote["id"]), "success")
        self.assertEqual(self.funds(self.luna, "USDT"), usdt - 600)
        self.assertEqual(self.funds(self.luna, "BTC"), btc + Decimal("0.01"))
        brl = self.funds(self.luna, "BRL")
        pix = self.luna.call("belo_preview_pix_payout", {"address": "staging-pix-sol", "amount": "15"}, turn("pix"))
        self.assertEqual(self.confirm(self.luna, pix["id"]), "success")
        self.assertEqual(self.funds(self.luna, "BRL"), brl - 15)
        with self.assertRaises(ValueError):
            self.luna.call("belo_preview_swap", {"pairCode": "XYZ/USDT", "type": "BUY",
                           "quoteCurrency": "USDT", "quoteAmount": "600"}, turn("unknown"))
        with self.assertRaises(ValueError):
            self.luna.call("belo_preview_swap", {"pairCode": "BTC/USDT", "type": "BUY",
                           "quoteCurrency": "USDT", "quoteAmount": "0.000000000000000001"}, turn("dust"))

    def test_settled_income_notices_and_analytics_pagination(self):
        args = {"from": iso(self.now-2), "to": iso(self.now+2), "page": 1}
        self.assertTrue(self.luna.agent({"op": "income_available"})["available"])
        self.assertEqual(self.luna.agent({"op": "income_page", **args})["deposits"], [])
        self.luna.call("belo_simulate_deposit", {"currency": "XYZ", "amount": "8.2"}, turn("income"))
        key, = self.luna.agent({"op": "income_page", **args})["deposits"]
        window = {**args, "from": iso(self.now), "to": iso(self.now)}
        self.assertEqual(self.luna.agent({"op": "income_page", **window})["deposits"], [])
        boundary, = self.luna.agent({"op": "analytics_page", **window})["transactions"]
        self.assertEqual((boundary["id"], boundary["occurred_at"]), (key, iso(self.now)))
        scope = turn("scope")
        event = hmac.digest(bytes.fromhex(scope), bytes.fromhex(key), "sha256").hex()
        share = {"op": "income_share", **args, "scope": scope, "event": event, "share": 25}
        self.assertEqual(self.luna.agent(share), {"amount": "2.05", "currency": "XYZ", "vaults": []})
        self.assertEqual(self.sol.agent(share), {})
        analytics = {"op": "analytics_page", **args, "from": iso(self.now-240*86400)}
        first = self.luna.agent(analytics)
        self.assertEqual(len(first["transactions"]), 50)
        self.assertEqual(first["next"], 2)
        history = list(first["transactions"])
        page = first["next"]
        while page is not None:
            chunk = self.luna.agent({**analytics, "page": page})
            history.extend(chunk["transactions"])
            page = chunk["next"]
        self.assertGreaterEqual(len({r["date"][:7] for r in history}), 7)
        self.assertTrue({"salary", "food", "housing", "shopping"} <= {r["category"] for r in history})
        self.assertEqual(history[0], {"id": key, "amount": "8.2", "currency": "XYZ", "direction": "income",
                                      "category": "deposit", "date": iso(self.now)[:10], "occurred_at": iso(self.now)})

    def test_normal_hermes_sockets_and_owner_separation(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as directory:
            grant, approval = Path(directory) / "g", Path(directory) / "a"
            with (patch("banking.hermes_mcp.GRANT_DIRECTORY", grant),
                  patch("banking.hermes_mcp.APPROVAL_DIRECTORY", approval),
                  provider_sockets({"luna": self.luna}, grant, approval)):
                session = BeloSession(binding_for("luna"), turn=turn("socket"))
                self.assertEqual({tool["name"] for tool in session.tools()}, set(SCOPES))
                self.assertTrue(session.expanded)
                result = session.call("belo_preview_transfer", {"currency": "USDT", "address": "@sol",
                                      "addressType": "BELOTAG", "quoteAmount": "3"})
                reference = result["proposal_id"]
                with self.assertRaises(OSError):
                    session.call("belo_confirm_transfer", {"transactionId": reference})
                status = approval_request(binding_for("luna"), {"op": "confirm", "id": reference})
                self.assertEqual(status["status"], "success")
                self.assertEqual(BeloSession(binding_for("sol")).tools(), [])

    def test_http_mcp_has_scoped_auth_and_no_settlement_method(self):
        with (ThreadingHTTPServer(("127.0.0.1", 0), http_handler({"luna-token": self.luna, "sol-token": self.sol})) as server,
              ThreadPoolExecutor(1) as pool):
            future = pool.submit(server.serve_forever, 0.01)
            try:
                def request(method, params, token="luna-token", notification=False):
                    with closing(http.client.HTTPConnection(*server.server_address, timeout=3)) as connection:
                        payload = {"jsonrpc": "2.0", "method": method, "params": params}
                        if not notification:
                            payload["id"] = 1
                        connection.request("POST", "/mcp", json.dumps(payload), {"Authorization": "Bearer " + token})
                        response = connection.getresponse()
                        return response.status, json.loads(response.read()) if response.status == 200 else None
                def local_transport(host, timeout):
                    self.assertEqual(host, belo.HOST)
                    return http.client.HTTPConnection(*server.server_address, timeout=timeout)
                with patch.object(belo.http.client, "HTTPSConnection", local_transport):
                    self.assertEqual(belo.discover_balance_tool("luna-token"), "belo_get_balances")
                    self.assertEqual(belo.read_balances("luna-token"), self.luna.call("belo_get_balances", {})["balances"])
                    self.assertEqual(belo.call_advertised("luna-token", "belo_get_vault", {"vaultId": "1"}, mode="read")["id"], "1")
                self.assertEqual(request("initialize", {}, token="invalid")[0], 401)
                self.assertIn(request("initialize", {})[1]["result"]["protocolVersion"], VERSIONS)
                self.assertEqual(request("notifications/initialized", {}, notification=True)[0], 202)
                self.assertTrue(STAGING_PREVIEWS <= {t["name"] for t in request("tools/list", {})[1]["result"]["tools"]})
                args = {"name": "belo_simulate_deposit", "arguments": {"amount": "5", "currency": "XYZ"}}
                self.assertTrue(request("tools/call", args)[1]["result"]["isError"])
                args["_meta"] = {"idempotencyKey": "deposit-retry"}
                first = request("tools/call", args)[1]["result"]["structuredContent"]
                self.assertEqual(first, request("tools/call", args)[1]["result"]["structuredContent"])
                self.assertEqual(self.funds(self.luna, "XYZ"), 5)
                self.assertEqual(self.funds(self.sol, "XYZ"), 0)
                self.assertTrue(request("tools/call", {"name": "belo_confirm_transfer", "arguments": {}})[1]["result"]["isError"])
                self.assertIn("error", request("confirm", {"id": first["id"]})[1])
            finally:
                server.shutdown()
                future.result()


if __name__ == "__main__":
    unittest.main()
