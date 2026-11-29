import hashlib
import hmac
import io
import json
import os
import tempfile
import unittest
from contextlib import ExitStack, redirect_stdout
from email import policy
from email.parser import BytesParser
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from gateway.__main__ import configure_webhook
from gateway.clients import WhatsApp
from gateway.openai_speech import OpenAIDirectTranscriber
from gateway.sol import SolSpeaker
from gateway.store import Ledger
from gateway.telegram import run as run_telegram, setup_channel


META = {"WHATSAPP_CLOUD_PHONE_NUMBER_ID": "12345", "WHATSAPP_CLOUD_VERIFY_TOKEN": "private-verify",
        "WHATSAPP_CLOUD_APP_SECRET": "private-app", "WHATSAPP_CLOUD_ACCESS_TOKEN": "private-meta",
        "WHATSAPP_GRAPH_VERSION": "v27.0"}
LOCAL = {"GATEWAY_SETUP_MODE": "1"}


class ComposeGatewayTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.ledger = Ledger(str(Path(work.name) / "wallet"))
        self.resources = ExitStack()
        self.addCleanup(self.resources.close)
        self.sender = "573000000045"
        self.message = {"from": self.sender, "id": "private-wamid", "type": "text", "text": {"body": "saldo"}}

    def configured(self, settings):
        with patch.dict(os.environ, settings, clear=True):
            return configure_webhook(self.ledger, self.resources)

    def test_preflight_checks_phone_and_meta_proof_without_exposing_credentials(self):
        phone = META["WHATSAPP_CLOUD_PHONE_NUMBER_ID"]
        token = META["WHATSAPP_CLOUD_ACCESS_TOKEN"]
        secret = META["WHATSAPP_CLOUD_APP_SECRET"]
        rejected = HTTPError("https://example.invalid/private", 400, "private error", {}, None)
        graph = Mock(return_value={"id": phone})
        client = WhatsApp(phone, token, META["WHATSAPP_GRAPH_VERSION"], transport=graph)
        client.verify_credentials(secret)
        url = f"https://graph.facebook.com/v27.0/{phone}?fields=id"
        proof = hmac.new(secret.encode(), token.encode(), hashlib.sha256).hexdigest()
        self.assertEqual([call.args for call in graph.call_args_list], [(url, token), (url + "&appsecret_proof=" + proof, token)])
        graph.side_effect = [{"id": phone}, rejected]
        with self.assertRaisesRegex(ValueError, "^Meta could not verify the app secret for this token. HTTP 400.$"):
            client.verify_credentials(secret)
        graph.side_effect = [{"id": "other"}]
        with self.assertRaisesRegex(ValueError, "access token and phone ID"):
            client.verify_credentials(secret)

    def deliver(self, webhook, message=None, phone="12345", secret="private-app", statuses=()):
        value = {"metadata": {"phone_number_id": phone}, "messages": [message] if message else [],
                 "statuses": list(statuses)}
        content = {"object": "whatsapp_business_account", "entry": [{"changes": [{"field": "messages", "value": value}]}]}
        body = json.dumps(content).encode()
        signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        return webhook.receive(body, signature)

    def test_setup_verifies_get_and_signed_post_never_acknowledges_an_unprocessed_message(self):
        setup = {**LOCAL, "WHATSAPP_CLOUD_VERIFY_TOKEN": META["WHATSAPP_CLOUD_VERIFY_TOKEN"]}
        challenge = "hub.mode=subscribe&hub.challenge=private-challenge&hub.verify_token="
        with redirect_stdout(io.StringIO()) as logs:
            waiting = self.configured(setup)
            self.assertEqual(waiting.challenge(challenge + "wrong")[0], 403)
            self.assertEqual(waiting.challenge(challenge + "private-verify"), (200, "private-challenge"))
            self.assertEqual(self.deliver(waiting, self.message)[0], 503)
            signed = self.configured({**setup, "WHATSAPP_CLOUD_APP_SECRET": "private-app",
                                      "WHATSAPP_CLOUD_PHONE_NUMBER_ID": "12345"})
            self.assertEqual(self.deliver(signed, self.message, secret="wrong")[0], 403)
            self.assertEqual(self.deliver(signed, self.message)[0], 503)
            self.assertEqual(self.deliver(signed, self.message, phone="different-phone")[0], 200)
            statuses = [{"status": "delivered", "recipient_id": self.sender},
                        {"status": "failed", "errors": [{"code": 131030, "title": "private error"}]}]
            self.assertEqual(self.deliver(signed, statuses=statuses)[0], 200)
        events = [json.loads(line) for line in logs.getvalue().splitlines()]
        self.assertEqual([e["event"] for e in events],
                         ["meta_webhook_verified"] + ["meta_webhook_signed"] * 3 + ["meta_delivery_error"])
        self.assertEqual((events[1]["text"], events[2]["matching_changes"], events[3]["delivered"]), (1, 0, 1))
        self.assertEqual(events[4], {"event": "meta_delivery_error", "graph_code": 131030, "failures": 1})
        for private in ("private", self.sender, "12345", "saldo", "different-phone"):
            self.assertNotIn(private, logs.getvalue())
        with self.assertRaises(ValueError):
            self.configured(LOCAL)

    def test_active_local_gateway_routes_balance_and_logs_only_provider_outcomes(self):
        webhook = self.configured({**LOCAL, **META, "GATEWAY_STT_PROVIDER": "auto"})
        self.assertIsNone(webhook.channel.transcriber)
        accepted = {"messages": [{"id": "private-graph-id"}]}
        graph = Mock(return_value=accepted)
        webhook.channel.whatsapp.transport = graph
        code = self.ledger.invite(self.sender)
        with redirect_stdout(io.StringIO()) as logs:
            paired = dict(self.message, id="private-link-id", text={"body": "vincula " + code})
            self.assertEqual(self.deliver(webhook, paired)[0], 200)
            self.assertEqual(self.deliver(webhook, self.message)[0], 200)
            self.assertIn("vincula tu cuenta", graph.call_args.args[2]["text"]["body"])
            graph.side_effect = HTTPError("https://example.invalid", 401, "ignored", {},
                                          io.BytesIO(b'{"error":{"code":190,"message":"private error body"}}'))
            with self.assertRaises(OSError):
                self.deliver(webhook, dict(self.message, id="private-failure"))
        events = [json.loads(line) for line in logs.getvalue().splitlines()]
        self.assertEqual(sum(e["event"] == "meta_reply_accepted" for e in events), 2)
        self.assertEqual(events[-1], {"event": "meta_reply_error", "http_status": 401, "graph_code": 190})
        for private in ("private", self.sender, code, "8.765", "saldo", "4.321"):
            self.assertNotIn(private, logs.getvalue())

    def test_direct_transcription_uses_one_scoped_key_and_the_same_spanish_model(self):
        webhook = self.configured({**LOCAL, **META, "OPENAI_TRANSCRIPTION_API_KEY": "speech-key"})
        adapter = webhook.channel.transcriber
        self.assertIsInstance(adapter, OpenAIDirectTranscriber)
        audio = b"OggS synthetic audio"
        adapter.transport = Mock(return_value={"text": "Saldo."})
        self.assertEqual(adapter.transcribe(audio), "Saldo.")
        url, key, request = adapter.transport.call_args.args
        self.assertEqual((url, key), ("https://api.openai.com/v1/audio/transcriptions", "speech-key"))
        header = ("Content-Type: " + adapter.transport.call_args.kwargs["content_type"] + "\r\n\r\n").encode()
        envelope = BytesParser(policy=policy.default).parsebytes(header + request)
        fields = {p.get_param("name", header="Content-Disposition"): p.get_payload(decode=True) for p in envelope.iter_parts()}
        self.assertEqual(fields, {"file": audio, "model": b"gpt-transcribe", "languages[]": b"es", "response_format": b"json"})
        self.assertNotIn(b"speech-key", request)
        self.assertFalse(any(value.encode() in request for value in META.values()))
        error = HTTPError(url, 415, "ignored", {}, None)
        adapter.transport.side_effect = [error, {"text": "saldo"}]
        adapter.decode = Mock(return_value=b"RIFF synthetic WAV")
        self.assertEqual(adapter.transcribe(audio), "saldo")
        self.assertIn(b"voice.wav", adapter.transport.call_args.args[2])
        adapter.decode.reset_mock()
        adapter.transport.side_effect = HTTPError(url, 401, "ignored", {}, None)
        self.assertIsNone(adapter.transcribe(audio))
        adapter.decode.assert_not_called()
        self.assertIsNone(adapter.transcribe(b"invalid"))

    def test_both_channel_entry_points_enable_the_same_configured_sol_voice(self):
        settings = {**LOCAL, **META, "OPENAI_TRANSCRIPTION_API_KEY": "synthetic-transcription", "GATEWAY_TTS_PROVIDER": "sol",
                    "SOL_VOICE_ID": "synthetic-preset", "HERMES_AGENT_URL": "http://hermes:8090"}
        with patch.dict(os.environ, settings, clear=True):
            with patch("gateway.__main__.configure_sol") as whatsapp_sol, patch("gateway.telegram.configure_sol") as telegram_sol:
                whatsapp = configure_webhook(self.ledger, self.resources).channel
                telegram = setup_channel(self.ledger, Mock(), 42, self.resources)
                for channel, configured in ((whatsapp, whatsapp_sol), (telegram, telegram_sol)):
                    self.assertIsInstance(channel.transcriber, OpenAIDirectTranscriber)
                    self.assertIsInstance(channel.speaker, SolSpeaker)
                    self.assertIs(channel.speaker.client, configured.return_value)
                    self.assertEqual(channel.speaker.voice_id, "synthetic-preset")
            with self.assertRaisesRegex(ValueError, "SOL_API_KEY"):
                configure_webhook(self.ledger, self.resources)
            with self.assertRaisesRegex(ValueError, "SOL_API_KEY"):
                setup_channel(self.ledger, Mock(), 42, self.resources)

    def test_staging_telegram_checks_bot_username_before_configuring_speech(self):
        settings = {"TELEGRAM_EXPECTED_USERNAME": "BELOCITOSTGBOT", "GATEWAY_TTS_PROVIDER": "sol"}
        with patch.dict(os.environ, settings, clear=True):
            with patch("gateway.telegram.TelegramAPI") as api, patch("gateway.telegram.setup_channel") as setup:
                api.return_value.identify.return_value = {"id": 42, "username": "different_bot"}
                with self.assertRaisesRegex(ValueError, "configured environment"):
                    run_telegram(self.ledger, SimpleNamespace(action="serve"), self.resources)
                setup.assert_not_called()
