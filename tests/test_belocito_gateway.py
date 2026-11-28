import re
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from gateway.channel import Channel
from gateway.demo_tools import DemoReadWindow
from gateway.store import Ledger


class BelocitoGatewayTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "wallet.db"
        self.ledger = Ledger(self.path)
        self.agent, self.wa, self.bank = Mock(), Mock(), Mock()
        self.channel = Channel(self.ledger, self.bank, self.wa, None, "http://localhost", agent=self.agent)
        self.sender = "573000000111"
        self.send("vincula " + self.ledger.invite(self.sender), "link")

    def send(self, text, mid="turn", sender=None):
        self.channel.handle({"type": "text", "text": {"body": text}, "id": mid, "from": sender or self.sender})

    def test_private_agent_reply_redelivers_only_for_matching_request(self):
        secret = "private synthetic financial reply"
        self.agent.respond.return_value = secret
        self.wa.send.side_effect = OSError()
        with self.assertRaises(OSError):
            self.send("What are my obligations?")
        self.wa.send.side_effect = None
        self.assertNotIn(secret.encode(), self.path.read_bytes())
        self.assertNotIn(b"What are my obligations?", self.path.read_bytes())
        self.send("different input")
        self.send("What are my obligations?", sender="573000000222")
        self.agent.respond.assert_called_once()
        first = self.agent.respond.call_args
        args = first.args
        self.assertEqual(args[:2], ("What are my obligations?", ""))
        self.assertTrue(all(re.fullmatch("[0-9a-f]{64}", value) for value in args[2:]))
        self.assertRegex(first.kwargs["session"], r"^[a-f0-9]{64}$")
        self.assertNotIn("retry", first.kwargs)
        self.send("What are my obligations?")
        self.agent.respond.assert_called_with(*args, **first.kwargs, retry=True)
        self.wa.send.assert_called_with(self.sender, secret)
        self.send("What are my obligations?")
        self.assertEqual(self.agent.respond.call_count, 2)

    def test_session_rotates_with_binding_generation_and_profile_survives_connector_renewal(self):
        self.agent.respond.return_value = "BELOCITO"
        self.send("Hola", "one")
        profile = self.agent.respond.call_args.args[2]
        sessions = [self.agent.respond.call_args.kwargs["session"]]
        grant = "c" * 64
        self.send("conecta belo " + grant, "new")
        self.send("Hola", "two")
        self.assertEqual(self.agent.respond.call_args.args[1:3], (grant, profile))
        sessions.append(self.agent.respond.call_args.kwargs["session"])
        self.send("conecta belo " + grant, "same")
        self.send("Hola", "same-generation")
        self.assertEqual(self.agent.respond.call_args.kwargs["session"], sessions[-1])
        self.send("desconecta belo", "disconnect-connector")
        self.send("Hola", "three")
        self.assertEqual(self.agent.respond.call_args.args[1:3], ("", profile))
        sessions.append(self.agent.respond.call_args.kwargs["session"])
        self.send("conecta belo " + grant, "reconnect-same-grant")
        self.send("Hola", "four")
        self.assertEqual(self.agent.respond.call_args.args[1:3], (grant, profile))
        sessions.append(self.agent.respond.call_args.kwargs["session"])
        self.send("desvincula", "revoke")
        self.send("vincula " + self.ledger.invite(self.sender), "relink")
        self.send("Hola", "five")
        self.assertNotEqual(self.agent.respond.call_args.args[2], profile)
        sessions.append(self.agent.respond.call_args.kwargs["session"])
        self.assertEqual(len(set(sessions)), len(sessions))
        for session in sessions:
            self.assertRegex(session, r"^[a-f0-9]{64}$")

    def test_retry_from_previous_generation_does_not_deliver_or_run_agent(self):
        self.agent.respond.return_value = "private synthetic reply"
        self.wa.send.side_effect = OSError()
        with self.assertRaises(OSError):
            self.send("Hola", "prior")
        self.wa.send.side_effect = None
        self.send("conecta belo " + "c" * 64, "rotate")
        self.wa.send.reset_mock()
        self.send("Hola", "prior")
        self.agent.respond.assert_called_once()
        self.wa.send.assert_not_called()

    def test_followup_voice_note_uses_the_same_conversation_as_text(self):
        self.agent.respond.return_value = "Understood."
        self.send("I am comparing Cedar and Maple.", "chat-text")
        first = self.agent.respond.call_args
        self.channel.transcriber = Mock()
        self.channel.transcriber.transcribe.return_value = "What was the second one called?"
        self.wa.audio.return_value = b"synthetic voice"
        self.channel.handle({"type": "audio", "audio": {"id": "17", "mime_type": "audio/ogg"},
                             "id": "chat-voice", "from": self.sender})
        second = self.agent.respond.call_args
        self.channel.transcriber.transcribe.assert_called_once_with(b"synthetic voice")
        self.assertEqual(second.args[0], "What was the second one called?")
        self.assertEqual(second.args[1:3], first.args[1:3])
        self.assertNotEqual(second.args[3], first.args[3])
        self.assertEqual(second.kwargs["session"], first.kwargs["session"])

    def test_prior_phone_binding_gets_a_stable_private_profile(self):
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE binding SET agent_profile=NULL")
        with Ledger(self.path).transaction() as state:
            profile = state.binding["agent_profile"]
        self.assertRegex(profile, r"^[a-f0-9]{64}$")
        with Ledger(self.path).transaction() as state:
            self.assertEqual(profile, state.binding["agent_profile"])

    def test_only_the_preupgrade_connector_receives_the_migration_read(self):
        old, new = "e" * 64, "f" * 64
        with sqlite3.connect(self.path) as db:
            db.execute("ALTER TABLE binding DROP COLUMN legacy_connector")
            db.execute("UPDATE binding SET belo_connector=?", (old,))
        ledger = Ledger(self.path)
        with ledger.transaction() as state:
            self.assertEqual(state.binding["legacy_connector"], old)
            state.bind_connector(new)
        with Ledger(self.path).transaction() as state:
            self.assertIsNone(state.binding["legacy_connector"])
        relay = Mock()
        relay.read.return_value = [{"currency": "BTC", "amount": "0.1"}]
        reads = DemoReadWindow(self.bank, relay)
        query = {"name": "linked_connector_balances", "arguments": {}}
        with reads.open("turn", "saldo", None, True, (self.sender, old)):
            self.assertEqual(reads.read("turn", query), (200, {"balances": relay.read.return_value}))
        with reads.open("new-turn", "saldo", None, True):
            self.assertEqual(reads.read("new-turn", query)[0], 403)
        relay.read.assert_called_once_with(self.sender, old)

    def test_demo_reads_are_limited_to_the_active_verified_message(self):
        reads = DemoReadWindow(self.bank)
        self.bank.status.return_value = {"status":"pending"}
        payload = {"name": "demo_operation_status", "arguments": {"reference": "op-23"}}
        turn = "a" * 64
        self.assertEqual(reads.read(turn, payload)[0], 403)
        with reads.open(turn, "consulta op-23", None, True):
            self.assertEqual(reads.read(turn, payload), (200, {"source":"synthetic_demo_wallet", "status":"pending"}))
            self.assertEqual(reads.read(turn, {"name":"demo_operation_status", "arguments":{"reference":"op-2"}})[0], 403)
            self.assertEqual(reads.read(turn, {"name":"demo_wallet_balance", "arguments":{}})[0], 403)
            self.assertEqual(reads.read(turn, {"name":"approve", "arguments":{}})[0], 400)
        self.assertEqual(reads.read(turn, payload)[0], 403)
        self.bank.state.assert_not_called()
        self.bank.status.assert_called_once_with("op-23")
