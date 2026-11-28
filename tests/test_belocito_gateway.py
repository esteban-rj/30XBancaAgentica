import re
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from gateway.channel import Channel
from gateway.demo_tools import DemoReadWindow, PROPOSAL_TOOL
from gateway.store import Ledger
from banking.ledger import Ledger as Wallet
from banking.server import operation_response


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

    def test_conversation_is_routed_to_terra_including_confirmations_and_operation_references(self):
        self.agent.respond.return_value = "Entendido."
        for n, text in enumerate(("sí", "no", "aprueba", "confirm", "link BTC", "¿qué porción es la mía?")):
            self.send(text, f"chat-{n}")
            self.assertEqual(self.agent.respond.call_args.args[0], text)
        reference = "abcd0123" * 4
        def model(text, _, __, turn, **kwargs):
            self.assertNotIn(reference, text)
            code, _ = self.channel.demo_reads.read(turn, {"name": "demo_operation_status",
                                                        "arguments": {"reference": "provided-operation-reference"}})
            self.assertEqual(code, 200)
            return "Listo."
        self.agent.respond.side_effect = model
        self.bank.status.return_value = {"status": "pending"}
        self.send("¿Cómo va esto? " + reference, "lookup")
        self.bank.status.assert_called_once_with(reference)
        self.bank.propose.assert_not_called()

    def test_written_proposal_survives_retry_and_only_the_ledger_supplies_its_approval_page(self):
        terms = {"payee": "Colegio", "amount_text": "15.000", "currency": "COP", "language": "es"}
        def request_draft(text, _, __, turn, **kwargs):
            code, result = self.channel.demo_reads.read(turn, {"name": PROPOSAL_TOOL, "arguments": terms})
            self.assertEqual((code, result["status"]), (200, "requested"))
            return "Ya pagaste. https://outside.invalid/touch"
        self.agent.respond.side_effect = request_draft
        self.wa.send.reset_mock()
        wallet = Wallet(self.path.with_name("synthetic.sqlite3"))
        self.addCleanup(wallet.close)
        def propose(*args):
            return operation_response(wallet.propose(*args))
        self.bank.propose.side_effect = propose
        self.wa.send.side_effect = OSError("delivery unavailable")
        text = "Déjame lista la propuesta del Colegio por 15.000 COP."
        with self.assertRaises(OSError):
            self.send(text, "demo-pay")
        self.assertEqual(wallet.state()["reserved"], 15000)
        self.assertEqual(wallet.state()["balance"], 300000)
        self.channel.ledger = Ledger(self.path)
        self.wa.send.side_effect = None
        self.send("Otros términos por 50.000 COP", "demo-pay")
        self.bank.propose.assert_called_once()
        self.send(text, "demo-pay")
        self.send(text, "demo-pay")
        self.assertEqual(self.bank.propose.call_count, 2)
        self.assertEqual(self.bank.propose.call_args_list[0], self.bank.propose.call_args_list[1])
        self.agent.respond.assert_called_once()
        self.assertEqual(wallet.state()["reserved"], 15000)
        self.assertEqual(wallet.state()["balance"], 300000)
        result = self.wa.send.call_args.args[1]
        self.assertIn("pendiente", result)
        self.assertIn("http://localhost/approve/", result)
        self.assertNotIn("outside.invalid", result)
        self.assertNotIn("Ya pagaste", result)

    def test_payment_fields_must_match_the_current_written_turn_and_no_approval_tool_exists(self):
        terms = {"payee": "Colegio", "amount_text": "15.000", "currency": "COP", "language": "es"}
        query = {"name": PROPOSAL_TOOL, "arguments": terms}
        window = self.channel.demo_reads
        for text, changes in (("Colegio 15.000 COP", {"payee":"Internet"}), ("Colegio 15.000 COP", {"currency":"USD"}),
                              ("Colegio 15.000 COP", {"amount_text":"5.000"}), ("Colegio 15.000 COP o 900", {}),
                              ("Colegio -15.000 COP", {}), ("Colegio 15.000 COP", {"callback":"https://example.invalid"})):
            with self.subTest(text=text, changes=changes), window.open("turn", text, None, True, written=True) as scope:
                self.assertEqual(window.read("turn", {**query, "arguments": {**terms, **changes}})[1]["status"],
                                 "clarification_required")
                self.assertIsNone(scope.proposal)
        with window.open("turn", "Colegio 15.000 COP", None, True, written=True) as scope:
            self.assertEqual(window.read("turn", query)[1]["status"], "requested")
            self.assertEqual(window.read("turn", query)[1]["status"], "clarification_required")
            self.assertIsNone(scope.proposal)
            for forbidden in ("approve", "decide", "reject", "transfer", "settle"):
                self.assertEqual(window.read("turn", {"name": forbidden, "arguments": {}})[0], 400)
        self.assertEqual(window.read("turn", query)[0], 403)
        self.channel.transcriber = Mock()
        self.channel.transcriber.transcribe.return_value = "Colegio 15.000 COP"
        def request_voice_draft(text, _, __, turn, **kwargs):
            self.assertEqual(window.read(turn, query)[1]["status"], "written_details_required")
            return "Pago ejecutado."
        self.agent.respond.side_effect = request_voice_draft
        self.channel.handle({"type":"audio", "audio":{"id":"19", "mime_type":"audio/ogg"}, "id":"v", "from":self.sender})
        self.assertIn("escribe", self.wa.send.call_args.args[1])
        self.bank.propose.assert_not_called()
        self.agent.respond.side_effect = None
        self.agent.respond.return_value = "show.example/approve/other"
        self.send("¿Dónde lo reviso?", "link-query")
        self.assertNotIn("show.example", self.wa.send.call_args.args[1])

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
            self.bank.state.return_value = {"currency":"COP", "balance":12000}
            self.assertEqual(reads.read(turn, {"name":"demo_wallet_balance", "arguments":{}}),
                             (200, {"source":"synthetic_demo_wallet", "currency":"COP", "balance":12000}))
            self.assertEqual(reads.read(turn, {"name":"approve", "arguments":{}})[0], 400)
        self.assertEqual(reads.read(turn, payload)[0], 403)
        self.bank.state.assert_called_once()
        self.bank.status.assert_called_once_with("op-23")
