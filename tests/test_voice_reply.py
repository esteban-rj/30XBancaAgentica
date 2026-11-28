import io
import json
import shutil
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import Mock, patch

from gateway.channel import Channel
from gateway.clients import BankAPI, WhatsApp
from gateway.sol import SolSpeaker, SolTranscriber
from gateway.store import Ledger

try:
    import httpx
    from buildsol import Sol
except ImportError:
    Sol = None


SENDER = "573000000001"


def text_message(message_id, text):
    return {"from": SENDER, "id": message_id, "type": "text", "text": {"body": text}}


class VoiceReplyTests(unittest.TestCase):
    def test_text_survives_optional_voice_delivery_failure_and_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Ledger(Path(tmp) / "state")
            bank = Mock(spec_set=BankAPI)
            bank.state.return_value = {"currency": "COP", "balance": 300000, "available_budget": 120000}
            wa = Mock(spec_set=WhatsApp)
            speech = Mock()
            speech.transcribe.return_value = "saldo"
            speaker = Mock()
            channel = Channel(store, bank, wa, "http://127.0.0.1:8080", speech, speaker)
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
