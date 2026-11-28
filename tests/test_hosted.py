import copy
import json
import secrets
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from types import SimpleNamespace

from banking.dynamo import DynamoLedger, DynamoTable
from banking.owner import HostedAccess, public_host
from banking.server import create_hosted_server


class Conflict(Exception):
    response = {"CancellationReasons": [{"Code": "ConditionalCheckFailed"}]}


class MemoryDynamo:
    exceptions = SimpleNamespace(TransactionCanceledException=Conflict)

    def __init__(self):
        self.lock = threading.Lock()
        self.items = {}
        self.batch_sizes = []
        self.conflicts = 0
        self.race = None

    def get_item(self, *, TableName, Key, ConsistentRead):
        assert ConsistentRead and TableName == "payments"
        with self.lock:
            value = self.items.get(Key["sk"]["S"])
            return {"Item": copy.deepcopy(value)} if value else {}

    def query(self, *, TableName, ConsistentRead, Limit, ScanIndexForward, KeyConditionExpression,
              ExpressionAttributeValues):
        assert ConsistentRead and 0 < Limit <= 100
        start = ExpressionAttributeValues[":start"]["S"]
        end = ExpressionAttributeValues[":end"]["S"]
        with self.lock:
            keys = sorted((key for key in self.items if start <= key <= end), reverse=not ScanIndexForward)[:Limit]
            return {"Items": [copy.deepcopy(self.items[key]) for key in keys]}

    def transact_write_items(self, *, TransactItems, ClientRequestToken):
        guard = TransactItems[0]["Put"]
        race = self.race
        if race is not None:
            race.wait(5)
        with self.lock:
            self.race = None
            last = self.items.get("wallet")
            if last:
                expected = guard.get("ExpressionAttributeValues", {}).get(":rev")
                if expected != last["revision"]:
                    self.conflicts += 1
                    raise Conflict()
            else:
                assert guard["ConditionExpression"] == "attribute_not_exists(pk)"
            keys = set()
            for item in TransactItems:
                action, data = next(iter(item.items()))
                record = data["Item"] if action == "Put" else data["Key"]
                key = record["sk"]["S"]
                assert key not in keys
                assert record["pk"]["S"] == "BANK#SYNTHETIC"
                keys.add(key)
                if action == "Put":
                    self.items[key] = copy.deepcopy(record)
                else:
                    self.items.pop(key, None)
            self.batch_sizes.append(len(keys))


class HostedLedgerTests(unittest.TestCase):
    def setUp(self):
        self.client = MemoryDynamo()
        self.table = DynamoTable("payments", self.client)
        self.now = 1000
        self.ledger = self.replica()

    def replica(self):
        return DynamoLedger(self.table, clock=lambda: self.now)

    def test_independent_replicas_contend_for_same_funds_and_approval(self):
        second = self.replica()
        self.ledger.state()
        self.client.race = threading.Barrier(2)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(self.ledger.propose, "first", "Internet", 95000)
            next_bill = pool.submit(second.propose, "second", "Water", 95000)
            proposals = [first.result(), next_bill.result()]
            self.assertCountEqual([p["status"] for p in proposals], ["pending", "blocked"])
            winner = next(p for p in proposals if p["status"] == "pending")
            self.assertEqual(second.propose(winner["request_id"], winner["payee"], 95000), winner)
            with self.assertRaises(ValueError):
                second.propose(winner["request_id"], "Bad reuse", 1)
            self.assertEqual(second.state()["reserved"], 95000)
            self.client.race = threading.Barrier(2)
            a = pool.submit(self.ledger.decide, winner["id"], "approve")
            b = pool.submit(second.decide, winner["id"], "approve")
            self.assertEqual(a.result(), b.result())
        state = self.replica().state()
        self.assertGreaterEqual(self.client.conflicts, 2)
        self.assertEqual((state["balance"], state["available_budget"], state["reserved"]), (205000, 25000, 0))
        self.assertEqual(len(state["receipts"]), 1)
        self.assertEqual(second.propose("next", "Phone", 40000)["shortfall"], 15000)
        self.assertLessEqual(max(self.client.batch_sizes), 6)

    def test_expiry_and_unknown_outcome_across_restart(self):
        bank = self.ledger
        op = bank.propose("first", "Internet", 95000, invoice_id="A")
        self.assertEqual(bank.propose("dup", "Internet", 95000, invoice_id="A")["status"], "blocked")
        self.now = op["expires_at"]
        self.assertEqual(self.replica().decide(op["id"], "approve")["status"], "expired")
        second = bank.propose("again", "Internet", 95000, invoice_id="A")
        bank.simulate_lost_response(second["id"])
        self.now += 10000
        reopened = self.replica()
        self.assertEqual(reopened.state()["reserved"], 95000)
        settled = reopened.reconcile(second["id"])
        self.assertEqual(reopened.reconcile(second["id"]), settled)
        self.assertEqual(reopened.get(second["id"])["receipt"]["balance"], 205000)
        self.assertEqual(reopened.propose("paid", "Internet", 1000, invoice_id="A")["status"], "blocked")

    def test_secondary_actions_share_local_ledger_rules_and_durable_outcomes(self):
        bank = self.ledger
        op = bank.savings_income("income", 100000, 10, "Emergency", True)
        self.replica().decide(op["id"], "approve")
        self.assertEqual(bank.state()["pots"], {"Emergency": 10000})
        self.assertEqual(bank.state()["balance"], 390000)
        incoming = bank.allocate_income("usd", "client", 1000, 20)
        self.assertEqual(incoming["details"], {"tax": 200, "spendable": 800})
        self.assertEqual(bank.allocate_income("usd2", "client", 1000, 20)["status"], "review")
        fx = bank.propose_exchange("fx", 25)
        self.replica().decide(fx["id"], "approve")
        state = bank.state()
        self.assertEqual((state["usd_balance"], state["tax_reserve"], state["balance"]), (975, 200, 490000))
        review = bank.review_charge("sub", "Streaming", 30000, 45000, True)
        bank.decide(review["id"], "approve")
        self.assertEqual(self.replica().state()["card_state"], "frozen")
        self.assertEqual(bank.set_budget(100000)["available_budget"], 20000)

    def test_long_history_never_enters_the_wallet_or_a_write_batch(self):
        old = self.ledger.propose("old", "Internet", 500)
        for i in range(110):
            self.ledger.propose(f"later-{i}", "Internet", 500000)
        state = self.ledger.state()
        self.assertEqual(len(state["operations"]), 100)
        self.assertNotIn(old["id"], [op["id"] for op in state["operations"]])
        self.assertEqual(self.replica().get(old["id"]), old)
        self.assertLess(len(self.client.items["wallet"]["data"]["S"]), 400)
        self.assertLessEqual(max(self.client.batch_sizes), 6)


class HostedAccessTests(unittest.TestCase):
    def setUp(self):
        self.owner = secrets.token_urlsafe(32)
        self.bot = secrets.token_urlsafe(32)

    def test_short_lived_restart_safe_sessions_independent_csrf(self):
        clock = [100]
        replica = lambda: HostedAccess(self.owner, self.bot, lambda: clock[0])
        a, b = replica(), replica()
        session = a.login(self.owner)
        cookie = a.cookie_name + "=" + session
        self.assertEqual(b.session_from(cookie), session)
        self.assertEqual(b.csrf_for(session), a.csrf_for(session))
        self.assertNotEqual(a.csrf_for(a.login(self.owner)), a.csrf_for(session))
        self.assertEqual(HostedAccess(secrets.token_urlsafe(32), self.bot).session_from(cookie), "")
        clock[0] += 1800
        self.assertEqual(b.session_from(cookie), "")

    def test_config_requires_exact_public_origin_and_separate_keys(self):
        for url in ("http://bank.test", "https://user@bank.test", "https://bank.test/a", "https://bank.test?q=x"):
            with self.assertRaises(ValueError):
                public_host(url)
        for secret, bot in [(self.owner, self.owner), ("short", self.bot), (self.owner, "")]:
            with self.assertRaises(ValueError):
                HostedAccess(secret, bot)
        self.assertEqual(public_host("https://bank.test/"), "bank.test")

    def test_owner_form_tls_cookie_private_health_and_service_separation(self):
        env = {"BANK_PUBLIC_URL": "https://bank.test", "BANK_OWNER_SECRET": self.owner, "BANK_SERVICE_TOKEN": self.bot,
               "BANK_INTERNAL_HOSTS": "bank.internal:8080"}
        server = create_hosted_server(env, 0, DynamoTable("payments", MemoryDynamo()))
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)

        def call(path, *, data=None, host="bank.test", tls="https", headers=None):
            conn = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
            try:
                headers = dict({"Host": host, "Content-Type": "application/json", "X-Forwarded-Proto": tls},
                               **(headers or {}))
                conn.request("GET" if data is None else "POST", path, None if data is None else json.dumps(data), headers)
                response = conn.getresponse()
                return response.status, response.read(), response.getheader("Set-Cookie", "")
            finally:
                conn.close()

        self.assertEqual(call("/health", host="10.0.2.10:8080", tls="")[0], 200)
        self.assertEqual(call("/api/state", host="10.0.2.10:8080")[0], 403)
        self.assertEqual(call("/api/login", data={"key": self.owner}, tls="http")[0], 403)
        self.assertEqual(call("/api/login", data={"key": self.bot})[0], 403)
        self.assertTrue(json.loads(call("/api/session")[1])["owner_login"])
        self.assertIn(b'autocomplete="current-password"', call("/approve/fixture")[1])
        status, body, cookie = call("/api/login", data={"key": self.owner})
        self.assertEqual(status, 200)
        self.assertNotIn(self.owner.encode(), body)
        for field in ("__Host-", "Secure", "HttpOnly", "SameSite=Strict", "Path=/"):
            self.assertIn(field, cookie)
        session = {"Cookie": cookie.split(";")[0], "X-CSRF-Token": json.loads(body)["csrf"]}
        bot = {"Authorization": "Bearer " + self.bot}
        invoice = {"request_id": "unique", "payee": "Internet", "amount": 95000, "currency": "COP"}
        status, body, _ = call("/api/proposals", data=invoice, headers=bot, host="bank.internal:8080", tls="")
        self.assertEqual(status, 200)
        path = "/api/operations/" + json.loads(body)["id"] + "/decision"
        self.assertEqual(call(path, data={"decision": "approve"}, headers=bot)[0], 401)
        self.assertEqual(call(path, data={"decision": "approve"}, headers={"Cookie": session["Cookie"]})[0], 403)
        self.assertEqual(call(path, data={"decision": "approve"}, headers=session, host="bank.internal:8080")[0], 403)
        status, body, _ = call(path, data={"decision": "approve"}, headers=session)
        self.assertEqual((status, json.loads(body)["receipt"]["balance"]), (200, 205000))

        api_host = "abcdef123.execute-api.us-east-2.amazonaws.com"
        server.public_host = api_host
        server.allowed_hosts.add(api_host)
        server.trust_api_gateway = True
        marker = {"X-Bank-Public-Host": api_host}
        self.assertEqual(call("/api/session", host="private-alb", tls="http", headers=dict(session, **marker))[0], 200)
        self.assertEqual(call("/api/session", host=api_host, headers=session)[0], 403)
        self.assertEqual(call("/api/session", host="private-alb",
                              headers=dict(session, **{"X-Bank-Public-Host": "wrong.example"}))[0], 403)
