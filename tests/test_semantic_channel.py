import secrets
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from banking.balance_data import pairing_digest
from gateway.channel import Channel
from gateway.store import Ledger


OWNER = "573000000112"
OTHER = "573000000113"
ROWS = [{"currency": "LINK", "amount": "0.0000012300"}, {"currency": "USDC", "amount": "12.31"}]


def intent(action, currency=None, reference=None, language="es"):
    return {"action": action, "currency": currency, "reference": reference, "language": language}


class SemanticChannelTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "gateway"
        self.ledger = Ledger(self.path)
        self.bank = Mock()
        self.bank.state.return_value = {"currency": "COP", "balance": 12000, "available_budget": 1800}
        self.wa, self.speech, self.speaker, self.relay, self.model = (Mock() for i in range(5))
        self.channel = Channel(self.ledger, self.bank, self.wa, self.speech, "https://bank.invalid",
                               speaker=self.speaker, connector=self.relay, interpreter=self.model)
        self.digest = pairing_digest(OWNER, secrets.token_urlsafe(32))
        self.relay.read.return_value = ROWS
        self.text("vincula " + self.ledger.invite(OWNER), "pair")

    def text(self, content, mid, sender=OWNER):
        self.channel.handle({"id": mid, "from": sender, "type": "text", "text": {"body": content}})
        return self.wa.send.call_args.args[1]

    def voice(self, content, mid):
        self.speech.transcribe.return_value = content
        self.channel.handle({"id": mid, "from": OWNER, "type": "audio", "audio": {"id": "17", "mime_type": "audio/ogg"}})
        return self.wa.send.call_args.args[1]

    def connect(self):
        self.text("conecta belo " + self.digest, "connect")

    def test_help_introduces_the_agent_in_the_language_of_text_or_voice(self):
        self.connect()
        cases = (
            ("es", self.text, "¡Hola! ¿Me cuentas quién eres y qué haces?", r"(?i)\b(?:soy|me llamo)\b"),
            ("en", self.voice, "Hey there, could you introduce yourself?", r"(?i)\b(?:I am|I['’]m|my name is)\b"),
        )
        for language, deliver, original, introduction in cases:
            with self.subTest(language=language):
                self.model.interpret.reset_mock()
                self.model.interpret.return_value = intent("help", language=language)
                reply = deliver(original, "intro-" + language)
                self.model.interpret.assert_called_once_with(original)
                self.assertRegex(reply, introduction)
                self.assertIn("30X Agentic Banking", reply)
                self.assertRegex(reply, r"(?i)\bbelo\b")
                self.wa.send.assert_called_with(OWNER, reply)
        self.speech.transcribe.assert_called_once()
        self.speech.classify.assert_not_called()
        self.assertFalse(self.bank.mock_calls)
        self.assertFalse(self.relay.mock_calls)

    def test_text_and_transcript_use_one_interpreter_and_exact_denomination(self):
        self.connect()
        self.model.interpret.return_value = intent("asset_balance", "LINK", language="en")
        for i, phrase in enumerate(("How much LINK do I have?", "LINK balance", "Tengo algo guardado en Chainlink",
                                    "How much extremelylongcurrencydenomination do I have?")):
            with self.subTest(phrase=phrase):
                deliver = self.voice if i == 2 else self.text
                reply = deliver(phrase, str(i))
                self.model.interpret.assert_called_with(phrase)
                self.assertIn("LINK 0.0000012300", reply)
                self.assertNotIn("USDC", reply)
                self.assertNotIn("12.31", reply)
                deliver(phrase, str(i))
        self.assertEqual(self.relay.read.call_count, 4)
        self.assertEqual(self.model.interpret.call_count, 4)
        self.speech.classify.assert_not_called()
        self.speaker.synthesize.assert_not_called()
        self.bank.state.assert_not_called()
        self.model.interpret.return_value = intent("list_balances")
        self.assertIn("USDC 12.31", self.text("saldo", "all"))
        self.model.interpret.assert_called_with("saldo")
        self.model.interpret.return_value = intent("clarify")
        self.assertNotIn("LINK", self.voice("¿Cuál es mi saldo en BTC?", "model-first"))
        self.model.interpret.assert_called_with("¿Cuál es mi saldo en BTC?")
        self.assertEqual(self.relay.read.call_count, 5)

    def test_invalid_output_or_provider_failure_does_not_read_or_write(self):
        self.connect()
        invalid = [None, "balance", {"action": "list_balances"}, intent(["status"]), intent("settle"),
                   intent("asset_balance", "link"), intent("asset_balance", "123"), intent("asset_balance", "ETH/LINK"),
                   intent("budget", "USD"), intent("list_balances", reference="op-1"), intent("help", language="fr"),
                   dict(intent("payment"), amount=100), dict(intent("asset_balance", "LINK"), text="USD 99"),
                   intent("status", reference="op-1")]
        for i, value in enumerate(invalid):
            self.model.interpret.return_value = value
            self.text("Dime qué puedo hacer con mi cuenta", str(i))
        self.model.interpret.side_effect = TimeoutError()
        self.assertIn("Vuelve a intentarlo", self.text("saldo", "timeout"))
        self.assertFalse(self.bank.mock_calls)
        self.relay.read.assert_not_called()
        self.speech.classify.assert_not_called()

    def test_controls_credentials_and_explicit_written_proposal_are_local(self):
        self.connect()
        for i, command in enumerate(("vincula", "link abc123", "envié vincula codigo-654321", "conecta-belo: una-clave",
                                     "te copio " + self.digest, "000 123", "mi contraseña es privada",
                                     "https://example.invalid/callback?code=private", "confirmo", "please approve it")):
            self.text(command, str(i))
        self.voice("desvincula", "spoken-control")
        self.text("saldo", "foreign", OTHER)
        self.model.interpret.assert_not_called()
        self.relay.read.assert_not_called()
        self.bank.propose.return_value = {"id": "op-1", "payee": "Luz", "currency": "COP", "amount": 95000, "status": "pending"}
        self.text("paga Luz COP 95.000", "exact")
        self.bank.propose.assert_called_once()
        self.model.interpret.assert_not_called()
        self.model.interpret.return_value = intent("payment")
        self.assertIn("beneficiario", self.voice("paga Luz COP 95.000", "spoken-payment"))
        self.assertIn("beneficiario", self.text("¿Podrías encargarte del recibo?", "natural-payment"))
        self.bank.propose.assert_called_once()

    def test_status_uses_only_a_literal_reference_in_the_current_request(self):
        self.bank.status.return_value = None
        self.model.interpret.return_value = intent("status", reference="op-12")
        self.text("¿Cómo va el trámite op-120?", "substring")
        self.bank.status.assert_not_called()
        self.text("¿Cómo va el trámite op-12?", "matched")
        self.bank.status.assert_called_once_with("op-12")
        ref = "3456abcd" * 4
        self.model.interpret.return_value = intent("status", reference="provided-operation-reference")
        self.text("Consulta el estado de " + ref, "opaque")
        self.bank.status.assert_called_with(ref)
        self.assertNotIn(ref, self.model.interpret.call_args.args[0])

    def test_unconnected_budget_and_gated_unsupported_requests(self):
        self.model.interpret.return_value = intent("asset_balance", "1INCH")
        self.assertIn("vincula", self.text("¿Tengo algo de este activo?", "connect-first"))
        self.relay.read.assert_not_called()
        self.bank.state.assert_not_called()
        self.connect()
        self.model.interpret.return_value = intent("asset_balance", "ETH")
        self.text("Convierte todo mi saldo a euros", "quote")
        self.text("How much is Ethereum worth in dollars?", "quote-en")
        self.text("No me muestres mi saldo de ether", "deny")
        self.relay.read.assert_not_called()
        self.model.interpret.return_value = intent("budget")
        reply = self.voice("Ya no recuerdo cuánto puedo pagar este mes", "budget")
        self.assertIn("Presupuesto de prueba", reply)
        self.assertNotIn("12.000", reply)

    def test_retry_and_legacy_pending_markers_never_persist_real_amounts(self):
        self.connect()
        self.model.interpret.return_value = intent("asset_balance", "USDC")
        self.wa.send.side_effect = OSError("synthetic lost delivery")
        with self.assertRaises(OSError):
            self.text("Muéstrame mi posición en USD Coin", "private")
        self.assertNotIn(b"12.31", self.path.read_bytes())
        self.channel.ledger = Ledger(self.path)
        self.wa.send.side_effect = None
        self.assertIn("USDC 12.31", self.text("retry", "private"))
        self.model.interpret.assert_called_once()
        self.assertEqual(self.relay.read.call_count, 2)
        with self.ledger.transaction("old") as state:
            state.delivery = {"sender": OWNER, "generation": state.binding["generation"], "reply": "\0belo.balance.btc.es"}
        reply = self.text("retry", "old")
        self.assertIn("no devolvió", reply)
        self.assertNotIn("USDC", reply)
        self.relay.read.return_value = None
        self.assertIn("No pude consultar", self.text("Mis USD Coin", "offline"))
