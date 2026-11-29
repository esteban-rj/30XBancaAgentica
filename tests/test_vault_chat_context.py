import json
import os
import tempfile
import unittest
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from unittest.mock import Mock, patch

from gateway.belocito import respond
from gateway.clients import BelocitoClient
from gateway.conversation import RecentConversation
from gateway.hermes_intent_service import handler_for
from gateway.store import Ledger
from gateway.telegram_channel import TelegramChannel
from gateway.telegram_transport import telegram_event
from tests.test_belocito_agent import tool_owner
from tests.test_hermes_intent_service import Stream, chunk


@patch.dict(os.environ, {"OPENAI_API_KEY": "synthetic"})
class TelegramVoiceContextTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        ledger = Ledger(Path(folder.name) / "gateway.sqlite3")
        owner = "573000000242"
        code = ledger.invite(owner)
        with ledger.transaction() as state:
            self.assertTrue(state.redeem(owner, code, ledger.clock()))
            state.bind_connector("a" * 64)

        self.model = Mock(side_effect=lambda **request: Stream(chunk("Entendido.", "stop")))
        self.belo = tool_owner("belo_list_vaults", "belo_get_vault")
        self.responder = Mock(wraps=partial(respond, call=self.model, history=RecentConversation(),
                                            belo=self.belo, memory=tool_owner()))
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler_for(responder=self.responder))
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(worker.join)
        self.addCleanup(server.shutdown)
        client = BelocitoClient("http://hermes:8090", channel="telegram")
        client.host = f"127.0.0.1:{server.server_port}"
        self.stt, self.telegram = Mock(), Mock()
        self.telegram.audio.return_value = b"synthetic Ogg note"
        self.bot, self.user = 4455, 99221
        self.channel = TelegramChannel(ledger, self.telegram, self.bot, self.stt, client)
        self.deliver(1, text="/start " + self.channel.invite(self.user))

    def deliver(self, number, **content):
        message = {"chat": {"id": self.user, "type": "private"}, "from": {"id": self.user, "is_bot": False},
                   "message_id": number, "date": 1801000000, **content}
        self.channel.handle(telegram_event(self.bot, {"update_id": number, "message": message}))

    def test_followup_text_receives_safe_voice_exchange(self):
        transcript = "Para mi viaje estoy comparando Cedro y Olivo."
        self.stt.transcribe.return_value = transcript
        self.deliver(2, voice={"file_id": "synthetic_ogg"})
        self.deliver(3, text="¿Cuál era el segundo?")

        self.stt.transcribe.assert_called_once_with(self.telegram.audio.return_value)
        first, second = [call.kwargs for call in self.responder.call_args_list]
        self.assertEqual(first["channel"], "telegram")
        self.assertEqual(first["profile"], second["profile"])
        self.assertEqual(first["session"], second["session"])
        self.assertNotEqual(first["turn"], second["turn"])
        self.assertEqual(self.model.call_args.kwargs["messages"][1:], [
            {"role": "user", "content": transcript}, {"role": "assistant", "content": "Entendido."},
            {"role": "user", "content": "¿Cuál era el segundo?"},
        ])

    def test_voice_amount_is_visible_only_on_current_turn_across_spoken_and_typed_yes(self):
        transcript = "Mi presupuesto para el viaje es COP 9.876."
        self.stt.transcribe.side_effect = [transcript, "Sí, está bien."]
        self.deliver(2, voice={"file_id": "budget_note"})
        self.deliver(3, voice={"file_id": "followup_note"})
        self.deliver(4, text="Si")

        turns = [call.kwargs["messages"][1:] for call in self.model.call_args_list]
        self.assertEqual([turn[-1]["content"] for turn in turns], [transcript, "Sí, está bien.", "Si"])
        for followup in turns[1:]:
            self.assertTrue(followup[:-1])
            self.assertNotIn("9.876", json.dumps(followup, ensure_ascii=False))
        self.assertIn({"role": "user", "content": "Sí, está bien."}, turns[-1][:-1])
        self.belo.call.assert_not_called()
