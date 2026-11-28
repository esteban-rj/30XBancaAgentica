import http.client
import io
import json
import secrets
import sqlite3
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stdout
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

from banking import local_connector
from banking.balance_data import pairing_digest
from gateway.__main__ import handler_for
from gateway.channel import Channel, Webhook
from gateway.connector import POLL, RESULT, BalanceConnector
from gateway.store import Ledger


SENDER = "573000000010"
OTHER = "573000000011"
BALANCES = [{"currency": "USD", "amount": "123.45"}]


class ConnectorTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Path(directory.name) / "wallet.sqlite"
        self.ledger = Ledger(self.db)
        self.relay = BalanceConnector(timeout=2)
        self.bank = Mock()
        self.bank.state.return_value = {"currency": "COP", "balance": 300000, "available_budget": 120000}
        self.wa = Mock()
        self.hermes = Mock()
        self.speaker = Mock()
        self.channel = Channel(self.ledger, self.bank, self.wa, self.hermes, "https://example.org",
                               speaker=self.speaker, connector=self.relay)
        self.bearer = secrets.token_urlsafe(32)
        self.digest = pairing_digest(SENDER, self.bearer)
        self.executor = ThreadPoolExecutor(max_workers=1)
        self.addCleanup(self.executor.shutdown)

    def text(self, command, message_id, sender=SENDER):
        self.channel.handle({"from": sender, "id": message_id, "type": "text", "text": {"body": command}})

    def pair(self, sender=SENDER):
        self.text("vincula " + self.ledger.invite(sender), "pair-" + sender, sender)

    def connect(self):
        self.pair()
        self.text("conecta belo " + self.digest, "connect")

    def active_id(self, poll):
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline:
            code, body = poll()
            self.assertEqual(code, 200)
            if body:
                self.assertRegex(body["id"], r"^[a-f0-9]{32}$")
                return body["id"]
            time.sleep(0.005)
        self.fail("No balance request became available.")

    def start_server(self):
        webhook = Webhook("synthetic", "verify", "123", self.channel)
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler_for(webhook))
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        return server

    def test_pending_delivery_contains_only_marker_and_checks_current_binding_after_restart(self):
        self.connect()
        self.wa.send.side_effect = OSError("Synthetic delivery failure")
        delivery = self.executor.submit(self.text, "saldo", "read")
        pending = self.active_id(lambda: self.relay.exchange(POLL, self.bearer, {}))
        self.assertEqual(self.relay.exchange(RESULT, self.bearer, {"id": pending, "balances": BALANCES})[0], 200)
        with self.assertRaises(OSError):
            delivery.result(timeout=2)
        with closing(sqlite3.connect(self.db)) as db:
            sender, marker = db.execute("SELECT sender,reply FROM deliveries WHERE message_id='read'").fetchone()
            self.assertEqual(sender, SENDER)
            self.assertTrue(marker)
            self.assertNotIn("123.45", marker)
        self.assertNotIn(b"123.45", self.db.read_bytes())
        self.assertNotIn(self.bearer.encode(), self.db.read_bytes())
        self.channel.ledger = Ledger(self.db)
        self.wa.send.side_effect = None
        self.text("desconecta belo", "revoke")
        self.wa.send.reset_mock()
        self.text("saldo", "read")
        self.wa.send.assert_not_called()
        self.assertEqual(self.relay.exchange(RESULT, self.bearer, {"id": pending, "balances": BALANCES})[0], 409)
        self.text("saldo", "demo-again")
        self.assertIn("de prueba", self.wa.send.call_args.args[1])

    def test_read_only_voice_uses_same_sender_and_never_synthesizes_the_balance(self):
        self.connect()
        self.hermes.transcribe.return_value = "¿Cuál es mi saldo?"
        voice = {"from": SENDER, "id": "voice", "type": "audio", "audio": {"id": "1", "mime_type": "audio/ogg"}}
        request = self.executor.submit(self.channel.handle, voice)
        pending = self.active_id(lambda: self.relay.exchange(POLL, self.bearer, {}))
        other = secrets.token_urlsafe(32)
        self.assertEqual(self.relay.exchange(POLL, other, {}), (200, {}))
        self.assertEqual(self.relay.exchange(RESULT, other, {"id": pending, "unavailable": True})[0], 409)
        self.assertEqual(self.relay.exchange(RESULT, self.bearer, {"id": "0" * 32, "unavailable": True})[0], 409)
        self.assertEqual(self.relay.exchange(RESULT, self.bearer, {"id": pending, "balances": [{"text": "pay"}]})[0], 400)
        self.assertEqual(self.relay.exchange(RESULT, self.bearer, {"id": pending, "balances": BALANCES}),
                         (200, {"accepted": True}))
        request.result(timeout=2)
        self.wa.send.assert_called_with(SENDER, "Saldo de tu cuenta de belo:\nUSD 123.45")
        self.speaker.synthesize.assert_not_called()
        self.hermes.classify.assert_not_called()
        self.assertEqual(self.bank.mock_calls, [])
        self.wa.send.reset_mock()
        self.channel.handle(voice)
        self.wa.send.assert_not_called()
        self.assertEqual(self.relay.exchange(POLL, self.bearer, {}), (200, {}))

    def test_btc_text_and_voice_return_only_the_exact_asset_once(self):
        self.connect()
        rows = BALANCES + [{"currency": "WBTC", "amount": "0.98765432"}, {"currency": "BTC", "amount": "0.00000721"}]
        queries = (("text", "mi saldo en BTC"), ("text", "¿Cuánto es mi saldo en BTC?"),
                   ("text", "¿Cuánto bitcoin tengo?"), ("audio", "¿Cuál es mi saldo en BTC?"))
        for index, (kind, question) in enumerate(queries):
            with self.subTest(question=question), patch.object(self.relay, "read", return_value=rows) as read:
                self.wa.reset_mock()
                self.hermes.transcribe.return_value = question
                event = {"from": SENDER, "id": f"asset-{index}", "type": kind,
                         kind: {"body": question} if kind == "text" else {"id": "1", "mime_type": "audio/ogg"}}
                self.channel.handle(event)
                self.channel.handle(event)
                read.assert_called_once_with(SENDER, self.digest)
                self.wa.send.assert_called_once()
                recipient, reply = self.wa.send.call_args.args
                self.assertEqual(recipient, SENDER)
                self.assertIn("BTC 0.00000721", reply)
                for other in ("USD", "WBTC", "0.98765432", "123.45", "COP"):
                    self.assertNotIn(other, reply)
                self.wa.send_voice.assert_not_called()
        self.hermes.transcribe.assert_called_once()
        self.hermes.classify.assert_not_called()
        self.speaker.synthesize.assert_not_called()
        self.assertEqual(self.bank.mock_calls, [])

    def test_btc_zero_missing_and_offline_are_distinct(self):
        self.connect()
        cases = (([{"currency": "BTC", "amount": "0"}], "BTC 0"),
                 (BALANCES, "no devolvió"), ([], "no devolvió"), (None, "no pude consultar"))
        for index, (rows, expected) in enumerate(cases):
            with self.subTest(rows=rows), patch.object(self.relay, "read", return_value=rows) as read:
                self.wa.send.reset_mock()
                self.text("saldo BTC", f"btc-{index}")
                self.wa.send.assert_called_once()
                read.assert_called_once_with(SENDER, self.digest)
                reply = self.wa.send.call_args.args[1]
                self.assertIn(expected.casefold(), reply.casefold())
                self.assertIn("BTC", reply)
                self.assertNotIn("123.45", reply)
                if index:
                    self.assertNotIn("BTC 0", reply)
                if rows is None:
                    self.assertNotIn("devolvió", reply)
        self.assertEqual(self.bank.mock_calls, [])

    def test_btc_pending_delivery_reloads_only_the_asset_request(self):
        self.connect()
        first = BALANCES + [{"currency": "BTC", "amount": "0.00000872"}]
        second = BALANCES + [{"currency": "BTC", "amount": "0.00000983"}]
        with patch.object(self.relay, "read", side_effect=[first, second]) as read:
            self.wa.send.side_effect = OSError("Synthetic delivery failure")
            with self.assertRaises(OSError):
                self.text("saldo en bitcoin", "btc-retry")
            with closing(sqlite3.connect(self.db)) as db:
                marker, = db.execute("SELECT reply FROM deliveries WHERE message_id='btc-retry'").fetchone()
            self.assertTrue(marker)
            for value in (b"0.00000872", b"123.45"):
                self.assertNotIn(value, self.db.read_bytes())
            self.channel.ledger = Ledger(self.db)
            self.wa.send.side_effect = None
            self.wa.send.reset_mock()
            self.text("saldo en bitcoin", "btc-retry")
            self.text("saldo en bitcoin", "btc-retry")
            self.wa.send.assert_called_once()
            reply = self.wa.send.call_args.args[1]
            self.assertIn("BTC 0.00000983", reply)
            self.assertNotIn("123.45", reply)
            self.assertNotIn("0.00000872", reply)
            self.assertNotIn(b"0.00000983", self.db.read_bytes())
            self.assertEqual(read.call_count, 2)

    def test_unconnected_and_ambiguous_btc_queries_never_disclose_a_balance(self):
        self.pair()
        self.hermes.classify.return_value = "balance"
        with patch.object(self.relay, "read") as read:
            self.wa.send.reset_mock()
            self.text("saldo BTC", "unconnected-btc")
            self.wa.send.assert_called_once()
            self.assertIn("vincul", self.wa.send.call_args.args[1].casefold())
            self.text("conecta belo " + self.digest, "bind-btc")
            requests = ("No me muestres mi saldo en BTC", "saldo en BTC y USD",
                        "¿Cuánto bitcoin tengo? Paga Internet COP 50.000", "Paga Internet en BTC")
            for index, request in enumerate(requests):
                with self.subTest(request=request):
                    self.wa.send.reset_mock()
                    self.text(request, f"ambiguous-{index}")
                    self.text(request, f"ambiguous-{index}")
                    self.wa.send.assert_called_once()
                    self.assertNotIn("Saldo de tu cuenta de belo", self.wa.send.call_args.args[1])
            read.assert_not_called()
            self.assertEqual(self.bank.mock_calls, [])

    def test_unavailable_or_slow_mac_keeps_real_and_demo_amounts_apart(self):
        self.connect()
        self.relay.timeout = 0.02
        self.text("saldo", "timeout")
        self.assertIn("No pude consultar", self.wa.send.call_args.args[1])
        self.bank.state.assert_not_called()
        self.relay.timeout = 2
        delivery = self.executor.submit(self.text, "balance", "offline")
        pending = self.active_id(lambda: self.relay.exchange(POLL, self.bearer, {}))
        self.assertEqual(self.relay.exchange(RESULT, self.bearer, {"id": pending, "unavailable": True})[0], 200)
        delivery.result(timeout=2)
        self.assertIn("unavailable", self.wa.send.call_args.args[1])
        self.assertEqual(self.bank.mock_calls, [])
        self.text("presupuesto", "budget")
        self.assertIn("Presupuesto de prueba", self.wa.send.call_args.args[1])
        self.assertNotIn("300.000", self.wa.send.call_args.args[1])

    def test_only_current_sender_can_bind_and_a_copied_code_cannot_read_for_another_sender(self):
        self.pair()
        self.text("conecta belo " + self.digest, "other", OTHER)
        self.hermes.transcribe.return_value = "conecta belo " + self.digest
        self.channel.handle({"from": SENDER, "id": "voice-bind", "type": "audio",
                             "audio": {"id": "1", "mime_type": "audio/ogg"}})
        with self.ledger.transaction() as state:
            self.assertFalse(state.binding.get("belo_connector"))
        self.text("conecta belo " + self.digest, "owner-bind")
        self.text("desvincula", "unpair")
        self.pair(OTHER)
        self.text("conecta belo " + self.digest, "copied", OTHER)
        self.assertNotEqual(pairing_digest(OTHER, self.bearer), self.digest)
        self.relay.timeout = 0.2
        active = self.executor.submit(self.text, "saldo", "other-read", OTHER)
        pending = self.active_id(lambda: (200, {"id": self.relay.pending.request_id} if self.relay.pending else {}))
        self.assertEqual(self.relay.exchange(POLL, self.bearer, {}), (200, {}))
        self.assertEqual(self.relay.exchange(RESULT, self.bearer, {"id": pending, "balances": BALANCES})[0], 409)
        active.result(timeout=1)
        self.assertIn("No pude consultar", self.wa.send.call_args.args[1])
        self.bank.state.assert_not_called()

    def test_connector_http_protocol_authentication_and_input_bounds(self):
        self.connect()
        server = self.start_server()

        def post(path, data, key, content_type="application/json"):
            with closing(http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=2)) as connection:
                connection.request("POST", path, json.dumps(data), {"Authorization": "Bearer " + key,
                                                                   "Content-Type": content_type})
                with connection.getresponse() as res:
                    body = res.read()
                    self.assertEqual(res.getheader("Cache-Control"), "no-store")
                    return res.status, json.loads(body) if res.getheader("Content-Type") == "application/json" else None

        self.assertEqual(post(POLL, {}, self.digest)[0], 401)
        self.assertEqual(post(POLL, {}, self.bearer, "text/plain")[0], 415)
        self.assertEqual(post(POLL, {"padding": "x" * 16400}, self.bearer)[0], 413)
        self.assertEqual(post(POLL, ["anything"], self.bearer)[0], 400)
        self.assertEqual(post(POLL, {}, self.bearer), (200, {}))
        request = self.executor.submit(self.text, "saldo", "http")
        pending = self.active_id(lambda: post(POLL, {}, self.bearer))
        reply = {"id": pending, "balances": BALANCES}
        self.assertEqual(post(RESULT, reply, self.bearer), (200, {"accepted": True}))
        request.result(timeout=2)
        self.assertEqual(post(RESULT, reply, self.bearer)[0], 409)
        self.wa.send.assert_called_with(SENDER, "Saldo de tu cuenta de belo:\nUSD 123.45")

    def test_mac_connector_answers_the_gateways_real_wire_protocol(self):
        self.connect()
        server = self.start_server()
        lookup = self.executor.submit(self.text, "saldo", "hybrid")
        self.active_id(lambda: self.relay.exchange(POLL, self.bearer, {}))

        http_connection = http.client.HTTPConnection

        def loopback(host, timeout):
            self.assertEqual(host, "127.0.0.1:8081")
            return http_connection("127.0.0.1", server.server_port, timeout=timeout)

        clock = Mock(wraps=time)
        clock.sleep.side_effect = KeyboardInterrupt()
        with patch.object(local_connector.http.client, "HTTPConnection", side_effect=loopback), \
                patch.object(local_connector, "read_balances", return_value=BALANCES) as provider, \
                patch.object(local_connector, "time", clock), redirect_stdout(io.StringIO()) as out, \
                self.assertRaises(KeyboardInterrupt):
            local_connector.serve("synthetic-provider-token", 10, self.bearer)
        lookup.result(timeout=2)
        provider.assert_called_once_with("synthetic-provider-token")
        self.assertIn("accepted", out.getvalue())
        self.assertNotIn("123.45", out.getvalue())
        self.wa.send.assert_called_with(SENDER, "Saldo de tu cuenta de belo:\nUSD 123.45")
