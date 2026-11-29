import copy
import http.client
import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

from banking.belo_approvals import BeloApprovals
from banking.owner import RequestError
from banking.server import create_server
from gateway.store import Ledger


QUOTE = "1f311466-943f-4897-a00c-fcbbf41f9485"
BINDING = "a" * 64
APPROVAL = "/api/belo/approvals/" + QUOTE
OWNER = "fixture-owner-key-" * 3
GATEWAY = "fixture-gateway-secret-" * 3


class Broker:
    def __init__(self):
        self.quote = {"id": QUOTE, "operation": "belo_preview_transfer", "expires_at": "1970-01-01T00:30:00Z",
                      "details": [["Recipient", "Test account"], ["Receive", "USDT 4.5"],
                                  ["Debit", "USDT 5.0"], ["Fee", "USDT 0.5"]]}
        self.results = {
            "confirm": {"status": "awaiting_approval", "approval_url": "https://belo.app/approve/fixture"},
            "status": {"status": "awaiting_approval"},
        }
        self.calls = []

    def __call__(self, binding, payload):
        self.calls.append((binding, payload["op"], payload["id"]))
        if payload["op"] == "quote":
            return {"quote": copy.deepcopy(self.quote)}
        result = self.results[payload["op"]]
        if isinstance(result, Exception):
            raise result
        if callable(result):
            return result()
        return result

    @property
    def confirms(self):
        return sum(op == "confirm" for _, op, _ in self.calls)


class BeloApprovalsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.bindings = Ledger(self.root / "gateway.sqlite3")
        self.link(BINDING)
        self.broker = Broker()
        self.now = 1200
        self.approvals = self.open_approvals()
        self.csrf = "synthetic-csrf"

    def link(self, binding):
        with self.bindings.transaction() as state:
            state.binding["sender"] = "573000000000"
            state.bind_connector(binding)

    def open_approvals(self):
        return BeloApprovals(self.root / "decisions.sqlite3", binding_path=self.bindings.path,
                             request=self.broker, clock=lambda: self.now)

    def reviewed(self, decision="approve"):
        result = self.approvals.get(QUOTE, self.csrf)
        self.assertEqual(result["quote"], self.broker.quote)
        return {"decision": decision, "fingerprint": result["fingerprint"]}

    def test_exact_terms_csrf_binding_and_expiry_are_checked_before_confirmation(self):
        action = self.reviewed()
        with self.assertRaises(RequestError):
            self.approvals.decide(QUOTE, "other-session", action)
        self.broker.quote["details"][1][1] = "USDT 49"
        with self.assertRaises(RequestError):
            self.approvals.decide(QUOTE, self.csrf, action)
        action = self.reviewed()
        self.link("b" * 64)
        with self.assertRaises(RequestError):
            self.approvals.decide(QUOTE, self.csrf, action)
        action = self.reviewed()
        self.now = 1800
        self.assertEqual(self.approvals.decide(QUOTE, self.csrf, action), {"status": "expired"})
        self.assertEqual(self.broker.confirms, 0)

    def test_rejection_never_confirms_and_cannot_be_changed_by_a_retry(self):
        rejected = self.approvals.decide(QUOTE, self.csrf, self.reviewed("reject"))
        self.assertEqual(rejected, {"status": "rejected"})
        retried = {"decision": "approve", "fingerprint": "a" * 64}
        self.assertEqual(self.open_approvals().decide(QUOTE, self.csrf, retried), rejected)
        self.assertEqual(self.broker.confirms, 0)

    def test_concurrent_approval_and_uncertain_restart_only_poll_original_quote(self):
        entered = threading.Event()
        release = threading.Event()

        def confirm():
            entered.set()
            if not release.wait(5):
                raise RuntimeError("Expected test decision.")
            raise TimeoutError("Unknown provider outcome.")

        self.broker.results["confirm"] = confirm
        self.broker.results["status"] = {"status": "unknown"}
        action = self.reviewed()
        with ThreadPoolExecutor(max_workers=2) as pool:
            submitted = pool.submit(self.approvals.decide, QUOTE, self.csrf, action)
            try:
                self.assertTrue(entered.wait(3))
                rival = pool.submit(self.open_approvals().decide, QUOTE, self.csrf, action)
                self.assertEqual(rival.result(3), {"status": "processing"})
            finally:
                release.set()
            self.assertEqual(submitted.result(3), {"status": "unknown"})
        self.broker.results["status"] = {"status": "success"}
        reopened = self.open_approvals()
        self.assertEqual(reopened.decide(QUOTE, self.csrf, action), {"status": "success"})
        self.assertEqual(reopened.get(QUOTE, self.csrf), {"status": "success"})
        self.assertEqual(self.broker.confirms, 1)
        self.assertTrue(all(identifier == QUOTE for _, _, identifier in self.broker.calls))

    def test_provider_approval_link_is_returned_for_only_the_official_https_origin(self):
        self.broker.results["confirm"]["approval_url"] = "https://belo.app.evil.example/approve/FAKE"
        self.assertEqual(self.approvals.decide(QUOTE, self.csrf, self.reviewed()), {"status": "awaiting_approval"})
        self.broker.results["status"] = {"status": "awaiting_approval", "approval_url": "https://approval.belo.app/quote/0000"}
        self.assertEqual(self.approvals.get(QUOTE, self.csrf), self.broker.results["status"])
        self.assertEqual(self.broker.confirms, 1)

    def test_provider_rejection_finalizes_the_existing_approval(self):
        action = self.reviewed()
        self.assertEqual(self.approvals.decide(QUOTE, self.csrf, action)["status"], "awaiting_approval")
        self.broker.results["status"] = {"status": "rejected"}
        self.assertEqual(self.approvals.get(QUOTE, self.csrf), {"status": "rejected"})
        self.assertEqual(self.open_approvals().decide(QUOTE, self.csrf, action), {"status": "rejected"})
        self.assertEqual(self.broker.confirms, 1)

    def test_compose_review_uses_owner_auth_and_csrf_not_gateway_auth(self):
        server = create_server(0, owner_secret=OWNER, belo_approvals=self.approvals)
        worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(worker.join)
        self.addCleanup(server.shutdown)

        def call(path, data=None, headers=None):
            request_headers = {"Content-Type": "application/json", **(headers or {})}
            with closing(http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=4)) as conn:
                conn.request("GET" if data is None else "POST", path,
                             None if data is None else json.dumps(data), request_headers)
                response = conn.getresponse()
                raw = response.read()
                body = json.loads(raw) if response.getheader("Content-Type") == "application/json" else raw
                return response.status, body, response.getheader("Set-Cookie")

        service = {"Authorization": "Bearer " + GATEWAY}
        self.assertIn(b"Aprobaciones de belo", call("/")[1])
        for path in ("/api/state", "/api/proposals", "/api/budget", "/approve/retired"):
            self.assertEqual(call(path)[0], 404)
            self.assertEqual(call(path, {})[0], 404)
        self.assertIn(b"Revisa tu operaci", call("/belo/approve/" + QUOTE)[1])
        self.assertEqual(call(APPROVAL, headers=service)[0], 401)
        self.assertEqual(call(APPROVAL, {"decision": "approve"}, service)[0], 401)
        self.assertEqual(call(APPROVAL, headers={**service, "Host": f"payments:{server.server_port}"})[0], 403)
        self.assertEqual(call(APPROVAL, headers={"Host": "external.example"})[0], 403)
        _, session, jar = call("/api/login", {"key": OWNER})
        owner = {"Cookie": jar.split(";")[0]}
        details = call(APPROVAL, headers=owner)[1]
        self.assertEqual(details["quote"], self.broker.quote)
        data = {"decision": "approve", "fingerprint": details["fingerprint"]}
        self.assertEqual(call(APPROVAL, data, owner)[0], 403)
        self.assertEqual(self.broker.confirms, 0)
        status, dispatched, _ = call(APPROVAL, data, {**owner, "X-CSRF-Token": session["csrf"]})
        self.assertEqual((status, dispatched["status"]), (200, "awaiting_approval"))
        self.assertEqual(self.broker.confirms, 1)
