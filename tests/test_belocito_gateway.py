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
        args = self.agent.respond.call_args.args
        self.assertEqual(args[:2], ("What are my obligations?", ""))
        self.assertTrue(all(re.fullmatch("[0-9a-f]{64}", value) for value in args[2:]))
        self.send("What are my obligations?")
        self.assertEqual(self.agent.respond.call_args.args, args)
        self.wa.send.assert_called_with(self.sender, secret)
        self.send("What are my obligations?")
        self.assertEqual(self.agent.respond.call_count, 2)

    def test_pair_profile_survives_connector_renewal_and_rotates_on_phone_repair(self):
        self.agent.respond.return_value = "BELOCITO"
        self.send("Hola", "one")
        profile = self.agent.respond.call_args.args[2]
        grant = "c" * 64
        self.send("conecta belo " + grant, "new")
        self.send("Hola", "two")
        self.assertEqual(self.agent.respond.call_args.args[1:3], (grant, profile))
        self.send("desvincula", "revoke")
        self.send("vincula " + self.ledger.invite(self.sender), "relink")
        self.send("Hola", "three")
        self.assertNotEqual(self.agent.respond.call_args.args[2], profile)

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
