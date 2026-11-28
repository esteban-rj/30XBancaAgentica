import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from gateway.__main__ import main
from gateway.clients import Hermes


class OpenAITranscriptionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.env = {
            "GATEWAY_DB": str(self.root / "store.db"),
            "GATEWAY_STT_PROVIDER": "openai",
            "HERMES_PYTHON": sys.executable,
            "HERMES_SOURCE_ROOT": str(self.root),
            "HERMES_BEDROCK_MODEL": "synthetic-classifier",
            "OPENAI_TRANSCRIPTION_API_KEY": "synthetic-transcription",
            "OPENAI_API_KEY": "unrelated-general",
            "OPENAI_BASE_URL": "https://wrong.invalid",
            "VOICE_TOOLS_OPENAI_KEY": "unrelated-voice",
            "WHATSAPP_CLOUD_ACCESS_TOKEN": "synthetic-meta",
            "WHATSAPP_CLOUD_PHONE_NUMBER_ID": "123",
            "WHATSAPP_CLOUD_APP_SECRET": "synthetic-app",
            "WHATSAPP_CLOUD_VERIFY_TOKEN": "synthetic-verify",
            "WHATSAPP_GRAPH_VERSION": "v27.0",
            "BANK_SERVICE_TOKEN": "synthetic-bank",
            "BANK_API_URL": "http://bank.invalid",
            "BANK_PUBLIC_URL": "https://public.invalid",
        }

    def configured_channel(self):
        with patch("sys.argv", ["gateway", "serve"]), patch("gateway.__main__.ThreadingHTTPServer"), \
                patch("gateway.__main__.handler_for") as handler:
            main()
        return handler.call_args.args[0].channel

    def test_selected_key_reaches_only_transcription(self):
        with patch.dict(os.environ, self.env, clear=True):
            channel = self.configured_channel()
            self.assertEqual(channel.transcriber.stt_provider, "openai")
            with patch("gateway.clients.subprocess.run") as run:
                run.return_value.stdout = json.dumps("Saldo.")
                self.assertEqual(channel.transcriber.transcribe(b"synthetic"), "Saldo.")
                args, kwargs = run.call_args
                self.assertEqual(args[0][-1], "transcribe_openai")
                self.assertEqual(kwargs["env"], {"OPENAI_TRANSCRIPTION_API_KEY": "synthetic-transcription"})
                self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
                self.assertNotIn("synthetic-transcription", str(args) + kwargs["input"])
                self.assertFalse(Path(json.loads(kwargs["input"])["file"]).exists())
                channel.hermes.classify("balance")
                self.assertNotIn("OPENAI_TRANSCRIPTION_API_KEY", run.call_args.kwargs["env"])
            channel.bank.transport = Mock()
            channel.bank.state()
            channel.bank.transport.assert_called_once_with("http://bank.invalid/api/state", "synthetic-bank")
            os.environ.pop("GATEWAY_STT_PROVIDER")
            local = self.configured_channel()
            self.assertEqual(local.transcriber.stt_provider, "hermes")
            with patch("gateway.clients.subprocess.run") as run:
                run.return_value.stdout = '""'
                local.transcriber.transcribe(b"synthetic")
                self.assertEqual(run.call_args.args[0][-1], "transcribe")
                self.assertNotIn("OPENAI_TRANSCRIPTION_API_KEY", run.call_args.kwargs["env"])

    def test_openai_configuration_fails_closed(self):
        for missing, issue in (("OPENAI_TRANSCRIPTION_API_KEY", "OPENAI_TRANSCRIPTION_API_KEY"),
                               ("HERMES_PYTHON", "Hermes runtime")):
            with self.subTest(missing=missing), patch.dict(os.environ, self.env, clear=True):
                os.environ.pop(missing)
                with self.assertRaisesRegex(ValueError, issue):
                    self.configured_channel()

    def test_native_provider_pinned_settings_and_safe_errors(self):
        tools = self.root / "tools"
        tools.mkdir()
        (tools / "__init__.py").touch()
        (tools / "transcription_cloud.py").write_text(
            "from pathlib import Path\n"
            "def _transcribe_openai(path, model, *, api_key, base_url, language):\n"
            "    assert (model, base_url, language) == ('gpt-transcribe', 'https://api.openai.com/v1', 'es')\n"
            "    assert api_key == 'synthetic-transcription'\n"
            "    body = Path(path).read_bytes()\n"
            "    if body == b'failed':\n"
            "        return {'success': False, 'transcript': api_key, 'error': 'private content'}\n"
            "    if body == b'crashed':\n"
            "        raise RuntimeError(api_key + str(body))\n"
            "    if body == b'other-provider':\n"
            "        return {'success': True, 'provider': 'local', 'transcript': 'unexpected'}\n"
            "    return {'success': True, 'provider': 'openai', 'transcript': body.decode()}\n"
        )
        with patch.dict(os.environ, self.env, clear=True):
            adapter = Hermes(sys.executable, self.root, stt_provider="openai")
            self.assertEqual(adapter.transcribe(b"saldo"), "saldo")
            self.assertEqual(adapter.transcribe(b""), "")
            for audio in (b"failed", b"crashed", b"other-provider"):
                self.assertIsNone(adapter.transcribe(audio))
            with patch("gateway.clients.subprocess.run", side_effect=subprocess.TimeoutExpired("worker", 90)):
                self.assertIsNone(adapter.transcribe(b"synthetic audio"))
