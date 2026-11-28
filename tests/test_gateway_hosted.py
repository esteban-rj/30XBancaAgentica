import io
import json
import os
import shutil
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import Mock, patch

from gateway.channel import Channel
from gateway.clients import BankAPI, BedrockIntent, WhatsApp
from gateway.dynamo import DynamoLedger
from gateway.sol import SolSpeaker, SolTranscriber
from gateway.store import Ledger

try:
    import boto3
    from moto import mock_aws
except ImportError:
    mock_aws = None

try:
    import httpx
    from buildsol import Sol
except ImportError:
    Sol = None


SENDER = "573000000001"


def text_message(message_id, text):
    return {"from": SENDER, "id": message_id, "type": "text", "text": {"body": text}}


class HostedChannelTests(unittest.TestCase):
    def test_native_bedrock_labels_never_supply_proposal_arguments(self):
        client = Mock()
        model = BedrockIntent(client, "demo-model")
        result = {"stopReason": "end_turn", "output": {"message": {"content": [{"text": "payment"}]}}}
        client.converse.return_value = result
        self.assertEqual(model.classify("¿Puedo pagar internet?"), "payment")
        args = client.converse.call_args.kwargs
        self.assertNotIn("toolConfig", args)
        self.assertEqual(args["modelId"], "demo-model")
        result["output"]["message"]["content"] = [{"text": "pay internet COP 95000"}]
        self.assertEqual(model.classify("help"), "help")
        client.converse.side_effect = OSError()
        self.assertEqual(model.classify("help"), "help")

    def test_text_survives_optional_voice_delivery_failure_and_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Ledger(Path(tmp) / "state")
            bank = Mock(spec_set=BankAPI)
            bank.state.return_value = {"currency": "COP", "balance": 300000, "available_budget": 120000}
            wa = Mock(spec_set=WhatsApp)
            speech = Mock()
            speech.transcribe.return_value = "saldo"
            speaker = Mock()
            channel = Channel(store, bank, wa, None, "https://example.org", speech, speaker)
            voice = {"from": SENDER, "id": "voice", "type": "audio", "audio": {"id": "15", "mime_type": "audio/ogg"}}
            channel.handle(dict(voice, id="unlinked"))
            speaker.synthesize.assert_not_called()
            channel.handle(text_message("pair", "vincula " + store.invite(SENDER)))
            wa.send.reset_mock()
            wa.send_voice.side_effect = OSError("Meta unavailable")
            channel.handle(voice)
            channel.handle(voice)
            wa.send.assert_called_once()
            reply = wa.send.call_args.args[1]
            self.assertIn("Saldo de la billetera de prueba: COP 300.000", reply)
            speaker.synthesize.assert_called_once_with(reply)
            wa.send_voice.assert_called_once()
            bank.propose.assert_not_called()

    def test_meta_voice_upload_and_send_use_generated_audio_and_returned_id(self):
        transport = Mock(side_effect=[{"id": "456"}, {"messages": [{"id": "wamid.out"}]}])
        wa = WhatsApp("123", "synthetic", "v27.0", transport)
        wa.send_voice(SENDER, b"OggS synthetic")
        upload, send = transport.call_args_list
        self.assertTrue(upload.args[0].endswith("/123/media"))
        self.assertTrue(upload.kwargs["content_type"].startswith("multipart/form-data; boundary="))
        self.assertIn(b'name="messaging_product"\r\n\r\nwhatsapp', upload.args[2])
        self.assertIn(b'filename="reply.ogg"\r\nContent-Type: audio/ogg\r\n\r\nOggS synthetic', upload.args[2])
        self.assertTrue(send.args[0].endswith("/123/messages"))
        self.assertEqual(send.args[2]["audio"], {"id": "456", "voice": True})
        self.assertEqual(send.args[2]["to"], SENDER)

    @unittest.skipUnless(Sol is not None and shutil.which("ffmpeg"), "Install buildsol and ffmpeg to verify speech requests.")
    def test_sol_sdk_speech_and_transcription_exchange_on_mock_transport(self):
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as output:
            output.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            output.writeframes(bytes(3200))
        wav = buffer.getvalue()
        paths = []

        def exchange(req):
            paths.append(req.url.path)
            self.assertEqual(req.headers["authorization"], "Bearer synthetic")
            if req.url.path == "/v1/text-to-speech":
                data = json.loads(req.content)
                self.assertEqual(data, {"text": "Hola", "voice_id": "test", "output_format": "wav"})
                return httpx.Response(200, content=wav, headers={"Content-Type": "audio/wav"})
            self.assertIn(b"sol-transcribe-v1", req.content)
            self.assertIn(b'filename="voice.wav"', req.content)
            self.assertEqual(len(req.headers["idempotency-key"]), 64)
            return httpx.Response(200, json={"text": "Hola"})

        with httpx.Client(transport=httpx.MockTransport(exchange)) as http:
            with Sol(api_key="synthetic", http_client=http) as client:
                ogg = SolSpeaker(client, "test").synthesize("Hola")
                self.assertTrue(ogg.startswith(b"OggS"))
                self.assertIn(b"OpusHead", ogg)
                self.assertEqual(SolTranscriber(client).transcribe(ogg), "Hola")
        self.assertEqual(paths, ["/v1/text-to-speech", "/v1/audio/transcriptions"])


@unittest.skipUnless(mock_aws, "Install moto[dynamodb] and boto3 to verify the DynamoDB adapter.")
class DynamoGatewayTests(unittest.TestCase):
    def setUp(self):
        emulator = mock_aws()
        emulator.start()
        self.addCleanup(emulator.stop)
        self.client = boto3.client("dynamodb", region_name="us-east-1")
        self.client.create_table(TableName="Gateway", KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}],
                                 AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}],
                                 BillingMode="PAY_PER_REQUEST")
        self.now = 10000
        self.store = self.restart()
        self.bank = Mock(spec_set=BankAPI)
        self.bank.state.return_value = {"currency": "COP", "balance": 300000, "available_budget": 120000}
        self.bank.propose.return_value = {"id": "p1", "status": "pending", "currency": "COP", "payee": "Internet",
                                          "amount": 95000, "approval_path": "/approve/p1"}
        self.wa = Mock(spec_set=WhatsApp)
        self.channel = Channel(self.store, self.bank, self.wa, None, "https://example.org")

    def restart(self):
        return DynamoLedger("Gateway", self.client, lambda: self.now)

    def test_backing_lease_expiration_recovery_and_stale_writer_fencing(self):
        with self.assertRaises(OSError):
            with self.store.transaction("old") as stale:
                with self.assertRaises(OSError):
                    self.restart().invite(SENDER)
                self.now += 121
                self.restart().invite(SENDER)
                stale.delivery = {"sender": SENDER, "reply": "stale", "generation": 0}
                with self.assertRaises(OSError):
                    stale.check()
        with self.restart().transaction("old") as state:
            self.assertEqual(state.binding["invite"], SENDER)
            self.assertIsNone(state.delivery)

    def test_restart_pairs_only_intended_sender_and_reuses_persisted_proposal(self):
        code = self.store.invite(SENDER)
        self.channel.ledger = self.restart()
        self.channel.handle(dict(text_message("wrong", "vincula " + code), **{"from": "571111111111"}))
        self.channel.handle(text_message("pair", "vincula " + code))
        event = text_message("bill", "paga Internet COP 95.000")
        self.wa.send.side_effect = OSError("lost")
        with self.assertRaises(OSError):
            self.channel.handle(event)
        self.channel.ledger = self.restart()
        self.wa.send.side_effect = None
        self.wa.send.reset_mock()
        self.channel.handle(event)
        self.channel.handle(event)
        self.bank.propose.assert_called_once()
        self.wa.send.assert_called_once()
        self.assertIn("/approve/p1", self.wa.send.call_args.args[1])
        self.wa.send.side_effect = OSError("lost")
        with self.assertRaises(OSError):
            self.channel.handle(text_message("private", "saldo"))
        self.restart().disconnect()
        new_code = self.restart().invite(SENDER)
        self.wa.send.side_effect = None
        self.channel.handle(text_message("reconnect", "vincula " + new_code))
        self.wa.send.reset_mock()
        self.channel.handle(text_message("private", "saldo"))
        self.wa.send.assert_not_called()

    def test_hosted_owner_cli_keeps_code_out_of_piped_output(self):
        from gateway.__main__ import main

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"GATEWAY_TABLE": "Gateway"}), \
                patch("boto3.client", return_value=self.client), patch("sys.stdout", new_callable=io.StringIO) as out:
            with patch("sys.argv", ["gateway", "link", SENDER]), patch("sys.stderr", new_callable=io.StringIO):
                with self.assertRaises(SystemExit):
                    main()
            secret_file = Path(tmp) / "owner-code"
            with patch("sys.argv", ["gateway", "link", SENDER, "--code-file", str(secret_file)]):
                main()
            self.assertEqual(out.getvalue(), "")
            self.assertEqual(secret_file.stat().st_mode & 0o777, 0o600)
            self.channel.handle(text_message("pair", "link " + secret_file.read_text().strip()))
            self.channel.handle(text_message("read", "balance"))
            self.bank.state.assert_called_once()
