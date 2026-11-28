import hashlib
import hmac
import http.client
import json
import tempfile
import threading
import unittest
from contextlib import closing
from http.server import ThreadingHTTPServer
from pathlib import Path

from banking.owner import ComposeAccess
from banking.server import create_server
from gateway.__main__ import handler_for
from gateway.channel import Channel, Ledger as Bindings, Webhook
from gateway.clients import BankAPI


class Messages:
    def __init__(self):
        self.sent = []

    def send(self, sender, text):
        self.sent.append((sender, text))


class ComposeAccessTests(unittest.TestCase):
    def test_short_lived_restart_safe_sessions_independent_csrf(self):
        owner = "local-owner-" * 4
        service = "local-service-" * 4
        clock = [100]
        first = ComposeAccess(owner, service, lambda: clock[0])
        second = ComposeAccess(owner, service, lambda: clock[0])
        session = first.login(owner)
        cookie = first.cookie_name + "=" + session
        self.assertEqual(second.session_from(cookie), session)
        self.assertEqual(second.csrf_for(session), first.csrf_for(session))
        self.assertNotEqual(first.csrf_for(first.login(owner)), first.csrf_for(session))
        self.assertEqual(ComposeAccess("other-owner-" * 4, service).session_from(cookie), "")
        clock[0] += first.session_seconds
        self.assertEqual(second.session_from(cookie), "")


class BankingHTTP(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.server = create_server(self.root / "wallet.db", 0, "internal-test-token")
        self.addCleanup(self.server.ledger.close)
        self.serve(self.server)
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def serve(self, server):
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)

    def call(self, path, data=None, headers=None, port=None):
        headers = dict(headers or {})
        raw = None
        if data is not None:
            raw = json.dumps(data).encode()
            headers["Content-Type"] = "application/json"
        with closing(http.client.HTTPConnection("127.0.0.1", port or self.server.server_port, timeout=5)) as conn:
            conn.request("GET" if data is None else "POST", path, raw, headers)
            response = conn.getresponse()
            body = response.read()
            value = json.loads(body) if response.getheader("Content-Type") == "application/json" else body.decode()
            return response.status, value, response.getheader("Set-Cookie")

    def login(self):
        status, data, cookie = self.call("/api/login", {"key": self.server.access.login_key})
        self.assertEqual(status, 200)
        self.assertIn("HttpOnly", cookie)
        return {"Cookie": cookie.split(";")[0], "X-CSRF-Token": data["csrf"]}

    def test_owner_and_service_permissions(self):
        key = self.server.access.login_key
        owner = self.login()
        service = {"Authorization": "Bearer internal-test-token"}
        self.assertEqual(self.call("/api/login", {"key": key})[0], 403)
        self.assertEqual(self.call("/api/state")[0], 401)
        self.assertEqual(self.call("/api/session", headers=service)[0], 401)
        self.assertEqual(self.call("/health", headers={"Host": "untrusted.test"})[0], 403)
        self.assertEqual(self.call("/api/budget", {"limit": 210000}, service)[0], 401)
        self.assertEqual(self.call("/api/budget", {"limit": 210000}, {"Cookie": owner["Cookie"]})[0], 403)
        self.assertEqual(self.call("/api/budget", {"limit": 210000}, owner)[1]["budget_limit"], 210000)
        data = {"request_id": "bill1", "payee": "ISP", "amount": 95000, "currency": "COP"}
        status, proposal, _ = self.call("/api/proposals", data, service)
        self.assertEqual(status, 200)
        self.assertIn("Review an operation", self.call(proposal["approval_path"])[1])
        path = "/api/operations/" + proposal["id"] + "/decision"
        self.assertEqual(self.call(path, {"decision": "approve"}, service)[0], 401)
        self.assertEqual(self.call(path, {"decision": "approve"}, {"Cookie": owner["Cookie"]})[0], 403)
        rejected = self.call(path, {"decision": "reject"}, owner)[1]
        self.assertEqual(rejected["status"], "rejected")
        self.assertEqual(self.call("/api/state", headers=owner)[1]["balance"], 300000)

    def test_compose_binds_with_separate_owner_and_internal_service_credentials(self):
        owner = "local-owner-" * 4
        token = "local-service-" * 4
        for invalid in ("", "short", owner):
            with self.assertRaises(ValueError):
                create_server(self.root / "invalid-wallet", 0, invalid, owner_secret=owner)
        server = create_server(self.root / "compose-wallet", 0, token, owner_secret=owner)
        self.addCleanup(server.ledger.close)
        self.serve(server)
        port = server.server_port
        internal = {"Host": f"payments:{port}", "Authorization": "Bearer " + token}
        self.assertEqual(server.server_address[0], "0.0.0.0")
        self.assertEqual(self.call("/api/state", headers=internal, port=port)[0], 200)
        self.assertEqual(self.call("/api/state", headers={"Host": internal["Host"]}, port=port)[0], 403)
        self.assertEqual(self.call("/api/session", headers=internal, port=port)[0], 403)
        self.assertEqual(self.call("/api/login", {"key": owner}, internal, port=port)[0], 403)
        self.assertEqual(self.call("/api/budget", {"limit": 210000}, internal, port=port)[0], 403)
        self.assertEqual(self.call("/api/state", headers={"Host": "other.example"}, port=port)[0], 403)
        self.assertTrue(self.call("/api/session", port=port)[1]["owner_login"])
        self.assertEqual(self.call("/api/login", {"key": token}, port=port)[0], 403)
        status, session, cookie = self.call("/api/login", {"key": owner}, port=port)
        self.assertEqual(status, 200)
        browser = {"Cookie": cookie.split(";")[0], "X-CSRF-Token": session["csrf"]}
        self.assertEqual(self.call("/api/budget", {"limit": 210000}, browser, port=port)[0], 200)
        self.assertEqual(self.call("/api/login", {"key": owner}, port=port)[0], 200)

    def test_whatsapp_to_browser_receipt(self):
        bank = BankAPI(self.url, "internal-test-token")
        messages = Messages()
        bindings = Bindings(str(self.root / "channel.db"))
        channel = Channel(bindings, bank, messages, self.url)
        meta = ThreadingHTTPServer(("127.0.0.1", 0), handler_for(Webhook("fixture-secret", "verify", "123", channel)))
        self.serve(meta)
        owner = self.login()
        sender = "573000000000"

        def deliver(message_id, text):
            item = {"from": sender, "id": message_id, "type": "text", "text": {"body": text}}
            payload = {"object": "whatsapp_business_account", "entry": [{"changes": [{"field": "messages", "value": {"metadata": {"phone_number_id": "123"}, "messages": [item]}}]}]}
            signature = hmac.new(b"fixture-secret", json.dumps(payload).encode(), hashlib.sha256).hexdigest()
            response = self.call("/whatsapp/webhook", payload, {"X-Hub-Signature-256": "sha256=" + signature}, meta.server_port)
            self.assertEqual(response[0], 200)

        deliver("link-1", "link " + bindings.invite(sender))
        deliver("msg-1", "pay Internet COP 95000")
        deliver("msg-1", "pay Internet COP 95000")
        state = bank.state()
        self.assertEqual(len(state["operations"]), 1)
        op = state["operations"][0]
        self.assertEqual((state["balance"], state["reserved"]), (300000, 95000))
        self.assertIn(self.url + "/approve/" + op["id"], messages.sent[-1][1])
        path = "/api/operations/" + op["id"] + "/decision"
        receipt = self.call(path, {"decision": "approve"}, owner)[1]["receipt"]
        self.assertEqual(receipt["balance"], 205000)
        self.assertEqual(self.call(path, {"decision": "approve"}, owner)[1]["receipt"], receipt)
        deliver("msg-2", "pay Internet COP 40000")
        state = bank.state()
        self.assertEqual((state["reserved"], state["available_budget"], len(state["receipts"])), (0, 25000, 1))
        self.assertEqual(state["operations"][0]["shortfall"], 15000)
        deliver("msg-3", "status " + op["id"])
        self.assertIn(receipt["id"], messages.sent[-1][1])

    def test_income_and_supplier_invoice(self):
        owner = self.login()
        data = {"request_id": "income", "invoice": "client", "amount": 1000, "invoice_amount": 1000, "percent": 20, "currency": "USD"}
        self.assertEqual(self.call("/api/income", data, owner)[1]["status"], "allocated")
        proposal = self.call("/api/exchange", {"request_id": "fx", "usd_amount": 25}, owner)[1]
        self.call("/api/operations/" + proposal["id"] + "/decision", {"decision": "approve"}, owner)
        bill = {"request_id": "supplier", "invoice_id": "INV-25", "payee": "Supplier", "currency": "COP", "amount": 100000}
        pending = self.call("/api/proposals", bill, owner)[1]
        self.call("/api/operations/" + pending["id"] + "/decision", {"decision": "approve"}, owner)
        state = self.call("/api/state", headers=owner)[1]
        self.assertEqual((state["usd_balance"], state["tax_reserve"]), (975, 200))
        self.assertIn("INV-25", [item["id"] for item in state["invoices"]])
