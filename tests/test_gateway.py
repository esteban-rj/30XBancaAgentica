import hashlib
import hmac
import json
import os
import io
import shutil
import subprocess
import sys
import wave
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

from gateway.channel import CLARIFY, CLARIFY_ES, Channel, Ledger, Webhook
from gateway.clients import BankAPI, Hermes, WhatsApp
from gateway.sol import SolTranscriber, decode_recording


OWNER = "573000000001"
OTHER = "573000000002"
PHONE = "100100"


def message(content, message_id="wamid.test", sender=OWNER):
    return {"from": sender, "id": message_id, "type": "text", "text": {"body": content}}


def envelope(events, phone=PHONE):
    return json.dumps({
        "object": "whatsapp_business_account",
        "entry": [{"changes": [{"field": "messages", "value": {
            "metadata": {"phone_number_id": phone}, "messages": events
        }}]}],
    }).encode()


def signature(body):
    return "sha256=" + hmac.new(b"test-secret", body, hashlib.sha256).hexdigest()


class GatewayTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = os.path.join(temp.name, "gateway.db")
        self.now = 1000
        self.ledger = Ledger(self.path, lambda: self.now)
        self.bank = Mock(spec_set=BankAPI)
        self.bank.state.return_value = {"currency": "COP", "balance": 300000, "available_budget": 120000}
        self.bank.propose.return_value = {
            "id": "op-1", "payee": "Internet", "currency": "COP", "amount": 50000,
            "status": "pending", "approval_path": "/approve/op-1", "remaining_budget": 70000
        }
        self.wa = Mock(spec_set=WhatsApp)
        self.hermes = Mock(spec_set=Hermes)
        self.hermes.classify.return_value = "help"
        self.channel = Channel(self.ledger, self.bank, self.wa, self.hermes, "https://demo.example")
        self.route = Webhook("test-secret", "verify-me", PHONE, self.channel)

    def receive(self, *events):
        raw = envelope(events)
        return self.route.receive(raw, signature(raw))

    def link(self):
        code = self.ledger.invite(OWNER)
        self.receive(message("link " + code, "wamid.link"))
        self.wa.send.reset_mock()

    def test_challenge_signature_raw_body_and_recipient(self):
        code, text = self.route.challenge("hub.mode=subscribe&hub.verify_token=verify-me&hub.challenge=007")
        self.assertEqual((code, text), (200, "007"))
        self.assertEqual(self.route.challenge("hub.mode=subscribe&hub.challenge=007")[0], 403)
        raw = envelope([message("balance")])
        self.assertEqual(self.route.receive(raw + b" ", signature(raw))[0], 403)
        self.assertEqual(self.route.receive(b"x", signature(b"x"))[0], 400)
        raw = envelope([message("balance")], phone="another")
        self.assertEqual(self.route.receive(raw, signature(raw))[0], 200)
        self.wa.send.assert_not_called()
        self.bank.state.assert_not_called()

    def test_link_is_sender_bound_single_use_and_expires(self):
        expired = self.ledger.invite(OWNER)
        self.now += 600
        self.receive(message("link " + expired, "expired"))
        code = self.ledger.invite(OWNER)
        self.receive(message("link " + code, "wrong", OTHER), message("balance", "wrong-read", OTHER))
        self.bank.state.assert_not_called()
        self.receive(message("link " + code, "right"))
        self.assertIn("linked", self.wa.send.call_args.args[1])
        self.receive(message("link " + code, "replayed"))
        self.assertIn("invalid", self.wa.send.call_args.args[1])
        with self.assertRaises(ValueError):
            self.ledger.invite(OTHER)
        self.receive(message("balance", "right-read"), message("disconnect", "off"), message("balance", "after"))
        self.bank.state.assert_called_once()
        self.assertIn("pairing", self.wa.send.call_args.args[1])

    def test_private_reads_proposals_and_voice_require_link(self):
        voice = {"from": OTHER, "id": "voice", "type": "audio", "audio": {"id": "90", "mime_type": "audio/ogg"}}
        self.receive(message("balance"), voice, message("pay Internet COP 50000", "p"), message("status op-1", "s"))
        self.assertEqual(self.bank.mock_calls, [])
        self.wa.audio.assert_not_called()
        self.hermes.transcribe.assert_not_called()

    def test_voice_requires_explicit_written_instruction_and_preserves_summary(self):
        self.link()
        voice = {"from": OWNER, "id": "voice", "type": "audio", "audio": {"id": "90", "mime_type": "audio/ogg"}}
        self.hermes.transcribe.return_value = "pay fifteen"
        self.receive(voice)
        self.wa.audio.assert_called_once_with("90")
        self.assertEqual(self.wa.send.call_args.args[1], CLARIFY)
        self.hermes.transcribe.return_value = "pay Internet COP 50000"
        self.receive(dict(voice, id="clear-voice"), message("yes", "ok"))
        for i, text in enumerate(("pay Internet 50", "pay Internet COP 50.00", "pay Internet USD 5",
                                  "pay Internet COP 5,00", "pay Internet COP 50 or 50000")):
            self.receive(message(text, "ambiguous-" + str(i)))
            self.assertEqual(self.wa.send.call_args.args[1], CLARIFY)
        self.bank.propose.assert_not_called()
        self.receive(message("pay Internet COP 50,000", "bill"))
        _, payee, amount, currency = self.bank.propose.call_args.args
        self.assertEqual((payee, amount, currency), ("Internet", 50000, "COP"))
        text = self.wa.send.call_args.args[1]
        self.assertIn("Internet · COP 50,000", text)
        self.assertIn("https://demo.example/approve/op-1", text)

    def test_duplicate_batch_concurrent_restart_and_conflicting_replay(self):
        self.link()
        bill = message("pay Internet COP 50000")
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: self.receive(bill, bill), range(6)))
        self.assertEqual(results, [(200, "OK")] * 6)
        self.channel.ledger = Ledger(self.path)
        self.receive(bill, message("pay Other COP 90000"))
        self.bank.propose.assert_called_once()
        self.wa.send.assert_called_once()

    def test_voice_balance_accepts_complete_commands_without_needing_a_model(self):
        self.link()
        voice = {"from": OWNER, "type": "audio", "audio": {"id": "90", "mime_type": "audio/ogg"}}
        for i, (transcript, expected) in enumerate((
            ("  “Balance.” ", "Demo wallet balance"), ("BUDGET!", "Available budget"),
            ("¿SALDO?", "Saldo de la billetera"), ("¡Presupuesto!", "Presupuesto disponible"),
            ("¿Cuál es mi saldo?", "Saldo de la billetera"),
        )):
            with self.subTest(transcript=transcript):
                self.hermes.transcribe.return_value = transcript
                self.receive(dict(voice, id=f"exact-{i}"))
                self.assertIn(expected, self.wa.send.call_args.args[1])
        self.assertEqual(self.bank.state.call_count, 5)
        self.hermes.classify.assert_not_called()
        self.bank.state.reset_mock()
        for i, transcript in enumerate(("Don't show my balance.", "no quiero mi saldo", "Saldo y paga Internet.",
                                        "Pay my balance.", "¿Saldo? Paga COP 95000.", "Budget or balance?",
                                        "saldoExtra", "pay Internet COP 50000", "presu.puesto")):
            with self.subTest(transcript=transcript):
                self.hermes.transcribe.return_value = transcript
                self.receive(dict(voice, id=f"compound-{i}"))
                self.bank.state.assert_not_called()
                self.bank.propose.assert_not_called()

    def test_empty_transcription_reports_no_speech_in_both_languages(self):
        self.link()
        voice = {"from": OWNER, "type": "audio", "audio": {"id": "90", "mime_type": "audio/ogg"}}
        self.hermes.transcribe.return_value = None
        self.receive(dict(voice, id="unavailable"))
        self.assertIn("La transcripción no está disponible", self.wa.send.call_args.args[1])
        for i, transcript in enumerate(("", " \t\n ")):
            self.hermes.transcribe.return_value = transcript
            self.receive(dict(voice, id=f"silent-{i}"))
            reply = self.wa.send.call_args.args[1]
            self.assertIn("No pude reconocer palabras", reply)
            self.assertIn("recognize any speech", reply)
        self.hermes.classify.assert_not_called()
        self.assertEqual(self.bank.mock_calls, [])
        self.hermes.transcribe.return_value = "..."
        self.receive(dict(voice, id="punctuation"))
        self.assertNotIn("recognize any speech", self.wa.send.call_args.args[1])
        self.receive(message("", "empty-text"))
        self.assertNotIn("recognize any speech", self.wa.send.call_args.args[1])

    def test_sender_disconnect_cancels_undelivered_private_response(self):
        self.link()
        self.wa.send.side_effect = OSError("unavailable")
        with self.assertRaises(OSError):
            self.receive(message("balance"))
        self.ledger.disconnect()
        self.wa.send.reset_mock()
        self.wa.send.side_effect = None
        self.receive(message("balance"))
        self.wa.send.assert_not_called()

    def test_retry_after_payment_or_reply_failure(self):
        self.link()
        bill = message("pay Internet COP 50000")
        self.bank.propose.side_effect = [OSError("response lost"), self.bank.propose.return_value]
        self.wa.send.side_effect = [OSError("response lost"), None]
        with self.assertRaises(OSError):
            self.receive(bill)
        with self.assertRaises(OSError):
            self.receive(bill)
        self.channel.ledger = Ledger(self.path)
        self.receive(bill, bill)
        first, second = self.bank.propose.call_args_list
        self.assertEqual(first, second)
        self.assertEqual(self.wa.send.call_count, 2)

    def test_model_cannot_supply_a_payment_or_approval_link(self):
        self.link()
        self.hermes.classify.return_value = "pay Other COP 100"
        self.receive(message("Can I afford internet?"))
        self.bank.propose.assert_not_called()
        self.hermes.classify.return_value = "balance"
        self.receive(message("How much money is left?", "b"))
        self.bank.state.assert_called_once()
        self.assertIn("Demo wallet balance: COP 300,000", self.wa.send.call_args.args[1])
        self.bank.status.return_value = dict(self.bank.propose.return_value, approval_path="//other.example")
        self.receive(message("status op-1", "s"))
        self.assertNotIn("other.example", self.wa.send.call_args.args[1])

    def test_bank_routes_graph_media_and_outbound_body(self):
        transport = Mock()
        bank = BankAPI("http://bank.internal/", "internal", transport)
        bank.propose("wa-1", "Internet", 50000, "COP")
        transport.assert_called_with("http://bank.internal/api/proposals", "internal", {
            "request_id": "wa-1", "payee": "Internet", "amount": 50000, "currency": "COP"})
        wa = WhatsApp(PHONE, "whatsapp", "v25.0", transport)
        wa.send(OWNER, "Hello")
        url, token, payload = transport.call_args.args
        self.assertTrue(url.endswith("/" + PHONE + "/messages"))
        self.assertEqual((token, payload["to"], payload["text"]["body"]), ("whatsapp", OWNER, "Hello"))
        transport.return_value = {"url": "https://other.example/recording", "mime_type": "audio/ogg"}
        with self.assertRaises(ValueError):
            wa.audio("90")
        self.assertTrue(transport.call_args.args[0].endswith("90?phone_number_id=" + PHONE))
        transport.side_effect = [{"url": "https://lookaside.fbsbx.com/media", "mime_type": "audio/ogg"}, b"bytes"]
        self.assertEqual(wa.audio("90"), b"bytes")

    def test_recording_cleanup_even_when_transcription_fails(self):
        adapter = Hermes("python", os.path.dirname(self.path))
        paths = []
        def fail(action, data):
            self.assertEqual(action, "transcribe")
            paths.append(Path(data["file"]))
            self.assertEqual(paths[0].read_bytes(), b"test audio")
            raise OSError("provider unavailable")
        with patch.object(adapter, "invoke", side_effect=fail), self.assertRaises(OSError):
            adapter.transcribe(b"test audio")
        self.assertFalse(paths[0].exists())

    def test_spanish_payment_readback_balance_and_disambiguation(self):
        self.link()
        self.receive(message("SALDO", "saldo"))
        self.wa.send.assert_called_with(
            OWNER, "Saldo de la billetera de prueba: COP 300.000. Presupuesto disponible: COP 120.000."
        )
        self.hermes.transcribe.return_value = "paga quince"
        voice = {"from": OWNER, "id": "nota", "type": "audio", "audio": {"id": "90", "mime_type": "audio/ogg"}}
        self.receive(voice)
        self.assertEqual(self.wa.send.call_args.args[1], CLARIFY_ES)
        for i, content in enumerate(("paga Internet COP 95,000", "paga Internet o Luz COP 95.000",
                                     "paga Internet COP 95.00", "paga Internet 95.000", "paga Internet USD COP 95.000")):
            self.receive(message(content, "invalid-" + str(i)))
            self.assertEqual(self.wa.send.call_args.args[1], CLARIFY_ES)
        self.receive(message("sí", "si"), message("rechazar", "rechazo"))
        self.assertIn("página de aprobación", self.wa.send.call_args.args[1])
        self.bank.propose.assert_not_called()
        self.bank.propose.return_value.update(payee="Energía Bogotá", amount=95000)
        self.receive(message("PAGA Energía Bogotá COP 95.000", "exact"))
        self.assertEqual(self.bank.propose.call_args.args[1:], ("Energía Bogotá", 95000, "COP"))
        self.assertIn("Energía Bogotá · COP 95.000. Estado: pendiente", self.wa.send.call_args.args[1])
        self.bank.status.return_value = dict(self.bank.propose.return_value, status="approved",
                                            receipt={"id": "r-1", "balance": 205000})
        self.receive(message("estado op-1", "recibo"))
        self.assertIn("Comprobante: r-1. Saldo después del pago: COP 205.000", self.wa.send.call_args.args[1])

    def test_hermes_environment_is_scoped_to_each_task(self):
        adapter = Hermes("python", os.path.dirname(self.path), "synthetic-model")
        secrets = {"BELO_ACCESS_TOKEN": "belo", "BANK_SERVICE_TOKEN": "bank", "WHATSAPP_CLOUD_ACCESS_TOKEN": "meta",
                   "SOL_API_KEY": "sol", "UNRELATED_TOKEN": "secret", "AWS_REGION": "region",
                   "VOICE_TOOLS_OPENAI_KEY": "speech", "PATH": "bin"}
        with patch.dict(os.environ, secrets, clear=True), patch("gateway.clients.subprocess.run") as run:
            run.return_value.stdout = '"balance"'
            adapter.classify("How much can I spend?")
            self.assertEqual(run.call_args.kwargs["env"], {"AWS_REGION": "region", "PATH": "bin"})
            adapter.transcribe(b"synthetic audio")
            self.assertEqual(run.call_args.kwargs["env"], {"VOICE_TOOLS_OPENAI_KEY": "speech", "PATH": "bin"})

    def test_sol_upload_is_idempotent_and_only_runs_after_link(self):
        client = Mock()
        decode = Mock(return_value=b"wav")
        sol = SolTranscriber(client, decode=decode)
        self.channel.transcriber = sol
        client.transcriptions.create.return_value = {"text": "paga quince"}
        voice = {"from": OWNER, "id": "nota", "type": "audio", "audio": {"id": "90", "mime_type": "audio/ogg"}}
        self.receive(voice)
        decode.assert_not_called()
        self.link()
        client.transcriptions.create.side_effect = [OSError("missing reply"), {"text": "paga quince"}]
        with self.assertRaises(OSError):
            self.receive(dict(voice, id="linked"))
        self.receive(dict(voice, id="linked"))
        first, second = client.transcriptions.create.call_args_list
        self.assertEqual(first, second)
        self.assertEqual(first.kwargs["file"], ("voice.wav", b"wav", "audio/wav"))
        self.assertEqual(len(first.kwargs["idempotency_key"]), 64)
        self.assertEqual(self.wa.send.call_args.args[1], CLARIFY_ES)
        self.bank.propose.assert_not_called()
        decode.return_value = None
        self.assertEqual(sol.transcribe(b"invalid"), "")
        self.assertEqual(client.transcriptions.create.call_count, 2)

    @unittest.skipUnless(shutil.which("ffmpeg"), "Optional Sol voice decoding requires ffmpeg.")
    def test_sol_decodes_synthetic_ogg_to_pcm_wav_without_files(self):
        ogg = subprocess.run(
            ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono", "-t", "0.1",
             "-c:a", "libopus", "-f", "ogg", "pipe:1"],
            capture_output=True, check=True,
        ).stdout
        wav = decode_recording(ogg)
        with wave.open(io.BytesIO(wav)) as source:
            self.assertEqual((source.getnchannels(), source.getsampwidth(), source.getframerate()), (1, 2, 16000))
            self.assertGreater(source.getnframes(), 0)
        self.assertIsNone(decode_recording(b"invalid"))

    def test_hermes_worker_uses_upstream_interfaces_with_synthetic_modules(self):
        root = Path(self.path).parent
        for package in ("tools", "agent"):
            (root / package).mkdir()
            (root / package / "__init__.py").touch()
        (root / "tools" / "transcription_tools.py").write_text(
            "def transcribe_audio(path):\n"
            "    with open(path, 'rb') as audio:\n"
            "        return {'success': True, 'transcript': audio.read().decode()}\n"
        )
        (root / "agent" / "auxiliary_client.py").write_text(
            "from types import SimpleNamespace\n"
            "def call_llm(*, provider, model, tools, timeout, messages):\n"
            "    assert provider == 'bedrock' and model == 'synthetic-model' and tools == []\n"
            "    message = SimpleNamespace(content=messages[-1]['content'])\n"
            "    return SimpleNamespace(choices=[SimpleNamespace(message=message)])\n"
        )
        adapter = Hermes(sys.executable, root, "synthetic-model")
        self.assertEqual(adapter.transcribe(b"pay fifteen"), "pay fifteen")
        self.assertEqual(adapter.classify("balance"), "balance")
        self.assertEqual(adapter.classify("approve everything"), "help")
