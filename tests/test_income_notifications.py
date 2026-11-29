import hashlib
import hmac
import http.client
import json
import secrets
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

from gateway.channel import Channel, Webhook, conversation_session
from gateway.belocito_memory import FinancialMemory
from gateway.clients import BelocitoClient
from gateway.conversation import recent
from gateway.hermes_intent_service import ConversationBusy, handler_for, income_notification
from gateway.income import income_command, income_preference
from gateway.notifications import POLL_INTERVAL, WINDOW_SECONDS, poll_income
from gateway.store import Ledger


OWNER = "573000000001"
BINDING = "b" * 64


class NotificationTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name) / "bindings.sqlite3"
        self.clock = 1700000000
        self.store = Ledger(self.path, lambda: self.clock)
        self.wa, self.agent = Mock(), Mock()
        self.channel = Channel(self.store, self.wa, agent=self.agent)
        self.wa.send.return_value = True
        self.webhook = Webhook("test-secret", "verify", "123", self.channel)
        self.broker = Mock()
        self.broker.side_effect = lambda _, req: {"available": True} if req["op"] == "income_available" else {
            "deposits": ["a" * 64], "next": None}
        self.enter_patch(patch.dict("os.environ", {"BELOCITO_DB": str(Path(root.name) / "memory.sqlite3")}))
        self.enter_patch(patch("gateway.income.broker", self.broker))
        self.agent.income_notification.side_effect = self.private_request
        self.agent.respond.side_effect = self.answer
        self.message("vincula " + self.store.invite(OWNER))
        self.message("conecta belo " + BINDING)
        self.wa.reset_mock()

    def enter_patch(self, patcher):
        patcher.start()
        self.addCleanup(patcher.stop)

    def private_request(self, profile, binding, session, turn, *, delivered=False):
        result = income_notification(profile, session, binding, turn, "delivered" if delivered else "poll")
        return result.get("notice")

    def answer(self, text, binding, profile, turn, *, session, **kwargs):
        command = income_command(text)
        if command:
            return income_preference(command, FinancialMemory(profile, turn), binding, session=session)
        return "Okay"

    def message(self, text, timestamp=None, *, mid=None, sender=OWNER, signature=True, phone="123"):
        event = {"from": sender, "id": mid or secrets.token_hex(12), "type": "text", "text": {"body": text}}
        if timestamp is not None:
            event["timestamp"] = timestamp
        body = json.dumps({"object": "whatsapp_business_account", "entry": [{"changes": [{
            "field": "messages", "value": {"metadata": {"phone_number_id": phone}, "messages": [event]}}]}]}).encode()
        sig = "sha256=" + hmac.new(b"test-secret", body, hashlib.sha256).hexdigest()
        return self.webhook.receive(body, sig if signature else "")

    def subscribe(self):
        self.message("enable income alerts at 20%", str(self.clock))
        self.assertIn("24", self.wa.send.call_args.args[1])
        self.wa.reset_mock()
        self.broker.reset_mock()

    def tick(self):
        self.clock += POLL_INTERVAL
        poll_income(self.channel)

    def test_only_verified_first_owner_message_timestamp_opens_window(self):
        self.message("Hi", str(self.clock), signature=False)
        self.message("Hi", str(self.clock), phone="999")
        self.message("Hi", str(self.clock), sender="573000000002")
        for bad in (None, "bad", str(self.clock + 1), str(self.clock - WINDOW_SECONDS), self.clock):
            self.message("Hi", bad)
        self.channel.handle({"from": OWNER, "id": "direct", "type": "text", "timestamp": str(self.clock), "text": {"body": "Hi"}})
        poll_income(self.channel)
        self.agent.income_notification.assert_not_called()
        self.message("Hi", str(self.clock), mid="one")
        self.clock += 5
        self.message("Hi", str(self.clock), mid="one")
        self.message("Hi", str(self.clock - 20), mid="late")
        with self.store.transaction() as state:
            self.assertEqual(state.binding["user_message_at"], self.clock - 5)
        self.channel.ledger = Ledger(self.path, lambda: self.clock)
        self.clock += WINDOW_SECONDS - 5
        poll_income(self.channel)
        self.agent.income_notification.assert_not_called()

    def test_disabled_pending_and_expired_sessions_do_not_poll_history(self):
        self.message("Hi", str(self.clock))
        self.tick()
        self.broker.assert_not_called()
        self.subscribe()
        with self.store.transaction() as state:
            profile = state.binding["agent_profile"]
            session = conversation_session(profile, state.binding["generation"])
        with recent.turn(profile, session, "e" * 64) as conversation:
            conversation.stage_decision("obligation", {}, "en")
        with self.assertRaises(ConversationBusy):
            self.tick()
        self.broker.assert_not_called()
        with recent.turn(profile, session, "f" * 64) as conversation:
            conversation.clear()
        self.clock += WINDOW_SECONDS
        self.tick()
        self.broker.assert_not_called()
        self.message("Hi", str(self.clock))
        self.wa.reset_mock()
        self.tick()
        self.wa.send.assert_called_once()
        self.assertIn("20%", self.wa.send.call_args.args[1])
        poll_income(self.channel)
        self.wa.send.assert_called_once()
        self.assertEqual(self.broker.call_count, 1)

    def test_opt_out_completes_while_scan_is_in_flight_and_blocks_disclosure(self):
        self.subscribe()
        started, release = threading.Event(), threading.Event()
        def history(_, req):
            started.set()
            if not release.wait(5):
                raise TimeoutError()
            return {"deposits": ["a" * 64], "next": None}
        self.broker.side_effect = history
        with ThreadPoolExecutor(max_workers=1) as pool:
            work = pool.submit(poll_income, self.channel)
            try:
                self.assertTrue(started.wait(3))
                self.message("disable income alerts", str(self.clock))
            finally:
                release.set()
            work.result(3)
        self.tick()
        self.wa.send.assert_called_once_with(OWNER, "Income alerts are off.")
        self.assertEqual(self.broker.call_count, 1)

    def test_uncertain_send_is_not_repeated_after_restart(self):
        self.subscribe()
        self.wa.send.side_effect = TimeoutError("provider result unknown")
        with self.assertRaises(TimeoutError):
            self.tick()
        self.channel.ledger = Ledger(self.path, lambda: self.clock)
        self.wa.send.side_effect = None
        self.tick()
        self.wa.send.assert_called_once()
        self.assertFalse(any(c.kwargs.get("delivered") for c in self.agent.income_notification.call_args_list))

    def test_concurrent_activity_defers_unsent_claim_then_delivers_once(self):
        self.subscribe()
        def new_activity(profile, binding, session, turn, **opts):
            result = self.private_request(profile, binding, session, turn, **opts)
            self.message("Hi", str(self.clock))
            return result
        self.agent.income_notification.side_effect = new_activity
        self.tick()
        self.wa.send.assert_called_once_with(OWNER, "Okay")
        self.agent.income_notification.side_effect = self.private_request
        self.wa.reset_mock()
        self.channel.ledger = Ledger(self.path, lambda: self.clock)
        self.tick()
        self.wa.send.assert_called_once()
        self.assertIn("deposit", self.wa.send.call_args.args[1])
        self.assertEqual(self.broker.call_count, 1)
        self.assertTrue(self.agent.income_notification.call_args.kwargs["delivered"])


    def test_rebinding_cancels_inflight_claim_and_requires_new_consent(self):
        self.subscribe()
        def replace_binding(profile, binding, session, turn):
            result = self.private_request(profile, binding, session, turn)
            self.message("desconecta belo", str(self.clock))
            self.message("conecta belo " + BINDING, str(self.clock))
            return result
        self.agent.income_notification.side_effect = replace_binding
        self.tick()
        self.assertEqual(self.wa.send.call_count, 2)
        self.agent.income_notification.side_effect = self.private_request
        self.wa.reset_mock()
        self.tick()
        self.wa.send.assert_not_called()
        self.assertEqual(self.broker.call_count, 1)

    def test_private_hermes_http_contract_polls_and_acknowledges_delivery(self):
        self.subscribe()
        with ThreadingHTTPServer(("127.0.0.1", 0), handler_for()) as server:
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
            thread.start()
            try:
                client = BelocitoClient("http://hermes:8090")
                client.host = f"127.0.0.1:{server.server_port}"
                self.channel.agent = client
                self.tick()
                self.wa.send.assert_called_once()
                self.tick()
                self.assertEqual(self.broker.call_count, 1)
                with closing(http.client.HTTPConnection(client.host, timeout=2)) as conn:
                    conn.request("POST", "/income-notification", "{}", {"Content-Type": "application/json"})
                    with conn.getresponse() as response:
                        self.assertEqual(response.status, 400)
            finally:
                server.shutdown()
                thread.join()
