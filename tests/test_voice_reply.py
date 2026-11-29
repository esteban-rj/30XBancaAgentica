import io
import json
import shutil
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import Mock, patch

from gateway.channel import Channel, VOICE_TOPIC_ES
from gateway.clients import WhatsApp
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
            wa = Mock(spec_set=WhatsApp)
            speech = Mock()
            speech.transcribe.return_value = "Saldo. Respóndeme en voz."
            speaker = Mock()
            channel = Channel(store, wa, speech, speaker)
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
            self.assertIn("vincula tu cuenta", reply)
            speaker.synthesize.assert_called_once_with(reply)
            wa.send_voice.assert_called_once()

            wa.send.side_effect = [OSError("Meta unavailable"), None]
            retry = dict(voice, id="retry")
            with self.assertRaises(OSError):
                channel.handle(retry)
            channel.handle(retry)
            self.assertEqual(wa.send.call_count, 3)
            self.assertEqual(speaker.synthesize.call_count, 2)
            self.assertEqual(wa.send_voice.call_count, 2)

    def test_paired_whatsapp_defaults_to_text_and_honors_voice_requests_from_text_and_transcripts(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Ledger(Path(tmp) / "state")
            wa, speech, speaker, agent = (Mock() for _ in range(4))
            question = "¿Cómo cambió mi gasto esta semana?"
            speech.transcribe.return_value = question
            speaker.synthesize.return_value = b"OggS demo"
            agent.respond.return_value = "✅ **Gastaste un 18,4 % menos.**"
            channel = Channel(store, wa, speech, speaker, agent=agent)
            channel.handle(text_message("pair", "vincula " + store.invite(SENDER)))
            wa.send.reset_mock()
            voice = {"from": SENDER, "id": "voice", "type": "audio", "audio": {"id": "15", "mime_type": "audio/ogg"}}
            channel.handle(voice)
            wa.send.assert_called_once_with(SENDER, agent.respond.return_value)
            wa.send_voice.assert_not_called()
            self.assertNotIn("voice", agent.respond.call_args.kwargs)
            wa.send.reset_mock()
            requested = question + " Respóndeme en voz si puedes."
            speech.transcribe.return_value = requested
            for event in (dict(voice, id="requested"), text_message("typed", requested)):
                with self.subTest(kind=event["type"]):
                    wa.send_voice.reset_mock()
                    speaker.synthesize.reset_mock()
                    channel.handle(event)
                    channel.handle(event)
                    wa.send.assert_not_called()
                    wa.send_voice.assert_called_once_with(SENDER, b"OggS demo")
                    speaker.synthesize.assert_called_once_with("Gastaste un 18,4 % menos.")
                    self.assertEqual(agent.respond.call_args.args[0], question)
                    self.assertTrue(agent.respond.call_args.kwargs["voice"])
            self.assertNotIn(b"Gastaste", store.path.read_bytes())
            agent.respond.return_value = "Revisa la cotización en la Mac.\nhttp://127.0.0.1:8080/belo/approve/12345678-1234-1234-1234-123456789abc"
            channel.handle(dict(voice, id="owner-link"))
            wa.send.assert_called_once_with(SENDER, agent.respond.return_value)
            speaker.synthesize.assert_called_once()
            wa.send_voice.assert_called_once()

    def test_reply_format_keeps_meaning_and_standalone_request_does_not_reuse_private_reply(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Ledger(Path(tmp) / "state")
            wa, speaker, agent = (Mock() for _ in range(3))
            agent.respond.return_value = "Saldo USD 100."
            channel = Channel(store, wa, speaker=speaker, agent=agent)
            channel.handle(text_message("pair", "vincula " + store.invite(SENDER)))
            cases = (
                ("¿Escuchaste mi voz?", "¿Escuchaste mi voz?", False),
                ("No apruebes ese pago. Respóndeme en voz.", "No apruebes ese pago.", True),
                ("What is my balance? Please reply by voice if you can.", "What is my balance?", True),
                ("¿Cuál es mi saldo? No me respondas en audio.", "¿Cuál es mi saldo?", False),
                ("¿Cuál es mi saldo? Respóndeme por escrito, no en audio.", "¿Cuál es mi saldo?", False),
                ("What is my balance? Please respond in text, not by voice.", "What is my balance?", False),
                ("¿Cuál es mi saldo? Respóndeme en voz, no por escrito.", "¿Cuál es mi saldo?", True),
            )
            for index, (original, request, voice) in enumerate(cases):
                with self.subTest(original=original):
                    channel.handle(text_message(str(index), original))
                    self.assertEqual(agent.respond.call_args.args[0], request)
                    self.assertEqual(agent.respond.call_args.kwargs.get("voice", False), voice)

            agent.respond.reset_mock()
            speaker.synthesize.reset_mock()
            channel.handle(text_message("format-only", "Beli, ¿me puedes contestar con una nota de voz?"))
            agent.respond.assert_not_called()
            speaker.synthesize.assert_called_once_with(VOICE_TOPIC_ES)
            channel.speaker = None
            channel.handle(text_message("no-speaker", "What is my balance? Send me a voice note."))
            self.assertNotIn("voice", agent.respond.call_args.kwargs)
            wa.send.assert_called_with(SENDER, agent.respond.return_value)

    def test_voice_selection_validates_demographics_and_respects_an_explicit_preset(self):
        client = Mock()
        preset = {"id": "CO-preset", "country": "CO", "gender": "female", "age_group": "middle_aged", "kind": "preset"}
        client.voices.list.return_value = {"voices": [dict(preset, id="foreign", country="PE"),
                                                        dict(preset, id="young", age_group="young"), preset,
                                                        dict(preset, id="other")]}
        speaker = SolSpeaker(client)
        self.assertEqual(speaker.select_voice(), "CO-preset")
        self.assertEqual(speaker.select_voice(), "CO-preset")
        client.voices.list.assert_called_once_with(country="CO", gender="female", age="middle_aged", timeout=10)
        self.assertEqual(SolSpeaker(client, "other").select_voice(), "other")
        with self.assertRaises(OSError):
            SolSpeaker(client, "foreign").synthesize("Hola")
        client.speech.create.assert_not_called()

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
            if req.url.path == "/v1/voices":
                self.assertEqual(dict(req.url.params), {"country": "CO", "gender": "female", "age": "middle_aged"})
                return httpx.Response(200, json={"voices": [{"id": "test", "country": "CO", "gender": "female",
                                                             "age_group": "middle_aged", "kind": "preset"}]})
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
        self.assertEqual(paths, ["/v1/voices", "/v1/text-to-speech", "/v1/audio/transcriptions"])
