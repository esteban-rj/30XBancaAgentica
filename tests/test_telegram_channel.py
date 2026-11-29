import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

from gateway.channel import Channel, PROTECTED
from gateway.store import Ledger
from gateway.telegram_channel import AUDIO_UNAVAILABLE, INVALID_CODE, MAC_CONTROLS, PAIRED, TelegramChannel
from gateway.telegram_transport import TelegramError


class TelegramChannelTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "gateway.db"
        self.now = 2000000
        self.ledger = Ledger(self.path, clock=lambda: self.now)
        self.agent, self.api, self.stt, self.wa = Mock(), Mock(), Mock(), Mock()
        self.agent.respond.return_value = "Respuesta privada de prueba."
        self.gateway = Channel(self.ledger, self.wa, agent=self.agent)
        self.bot, self.user, self.owner = "4040", "90001", "573000000111"
        self.telegram = TelegramChannel(self.ledger, self.api, self.bot, self.stt, self.agent)
        self.connector = "a" * 64
        self.wa_text("link " + self.ledger.invite(self.owner), "wa-link")
        self.wa_text("conecta belo " + self.connector, "wa-connect")

    def wa_text(self, text, mid):
        self.gateway.handle({"id": mid, "from": self.owner, "type": "text", "text": {"body": text}})

    def event(self, number, *, text=None, voice=None, user=None, bot=None):
        user = user or self.user
        base = {"from": user, "id": f"telegram:{bot or self.bot}:{user}:{number}", "timestamp": str(self.now)}
        if voice:
            return {**base, "type": "audio", "audio": {"id": voice, "mime_type": "audio/ogg"}}
        return {**base, "type": "text", "text": {"body": text}}

    def text(self, text, number, **kwargs):
        self.telegram.handle(self.event(number, text=text, **kwargs))

    def pair(self, number=10):
        code = self.telegram.invite(self.user)
        self.text("/start " + code, number)
        self.api.send.assert_called_with(self.user, PAIRED)
        return code

    def test_start_reports_only_requesting_id_and_pairing_requires_exact_invited_user_bot_and_code(self):
        self.text("/start", 2)
        reply = self.api.send.call_args.args[1]
        self.assertIn(self.user, reply)
        self.assertNotIn(self.owner, reply)
        code = self.telegram.invite(self.user)
        other = TelegramChannel(self.ledger, self.api, "4041", self.stt, self.agent)
        other.handle(self.event(3, text="/start " + code, bot="4041"))
        self.api.send.assert_called_with(self.user, INVALID_CODE)
        self.text("/start " + code, 3, user=self.owner)
        self.api.send.assert_called_with(self.owner, INVALID_CODE)
        self.telegram.handle(self.event(4, voice="BAA_123-a", user=self.owner))
        self.telegram.handle({**self.event(5, text="consulta"), "from": self.owner})
        self.api.audio.assert_not_called()
        self.agent.respond.assert_not_called()
        self.text("/link " + code, 10)
        self.api.send.assert_called_with(self.user, PAIRED)
        self.text("/start " + code, 11)
        self.api.send.assert_called_with(self.user, INVALID_CODE)
        self.assertNotIn(code.encode(), self.path.read_bytes())
        with self.assertRaises(ValueError):
            self.telegram.invite(self.owner)

    def test_expired_replaced_and_unpaired_codes_do_not_authorize(self):
        old = self.telegram.invite(self.user)
        current = self.telegram.invite(self.user)
        self.text("/start " + old, 3)
        self.api.send.assert_called_with(self.user, INVALID_CODE)
        self.now += 600
        self.text("/start " + current, 4)
        self.api.send.assert_called_with(self.user, INVALID_CODE)
        code = self.telegram.invite(self.user)
        self.ledger.disconnect()
        with self.assertRaises(ValueError):
            self.telegram.invite(self.user)
        self.wa_text("link " + self.ledger.invite(self.owner), "owner-replacement")
        self.text("/start " + code, 10)
        self.api.send.assert_called_with(self.user, INVALID_CODE)
        self.text("mi saldo", 11)
        self.agent.respond.assert_not_called()

    def test_committed_whatsapp_pair_can_invite_while_meta_replies_fail(self):
        self.ledger.disconnect()
        code = self.ledger.invite(self.owner)
        self.wa.send.side_effect = OSError("synthetic provider outage")
        with self.assertRaises(OSError):
            self.wa_text("link " + code, "new-owner")
        self.pair()
        self.text("Hola", 11)
        self.agent.respond.assert_called_once()
        self.api.send.assert_called_with(self.user, self.agent.respond.return_value)

    def test_pairing_commits_before_ack_and_retries_without_consuming_again(self):
        code = self.telegram.invite(self.user)

        def unknown_delivery(user, text):
            with sqlite3.connect(self.path) as db:
                epoch, digest = db.execute("SELECT telegram_epoch, telegram_digest FROM binding").fetchone()
            self.assertTrue(epoch)
            self.assertIsNone(digest)
            raise OSError("synthetic lost acknowledgement")

        self.api.send.side_effect = unknown_delivery
        with self.assertRaises(OSError):
            self.text("/start " + code, 10)
        with self.ledger.transaction() as state:
            paired_epoch = state.binding["telegram_epoch"]
        self.api.send.side_effect = None
        self.api.send.reset_mock()
        self.text("/start", 10)
        self.api.send.assert_not_called()
        self.text("/start " + code, 10)
        self.text("/start " + code, 10)
        self.api.send.assert_called_once_with(self.user, PAIRED)
        with self.ledger.transaction() as state:
            self.assertEqual(state.binding["telegram_epoch"], paired_epoch)
        self.telegram.unlink()
        code = self.telegram.invite(self.user)
        self.api.send.side_effect = unknown_delivery
        with self.assertRaises(OSError):
            self.text("/start " + code, 11)
        self.telegram.unlink()
        self.api.send.side_effect = None
        self.api.send.reset_mock()
        self.text("/start " + code, 11)
        self.api.send.assert_not_called()

    def test_failed_invalid_code_acknowledgment_cannot_redeem_on_conflicting_replay(self):
        code = self.telegram.invite(self.user)
        self.api.send.side_effect = OSError()
        with self.assertRaises(OSError):
            self.text("/start wrong", 8)
        self.api.send.side_effect = None
        self.text("/start " + code, 8)
        self.api.send.assert_called_with(self.user, INVALID_CODE)
        self.text("/start " + code, 9)
        self.api.send.assert_called_with(self.user, PAIRED)

    def test_permanent_delivery_failure_consumes_receipt(self):
        self.pair()
        self.api.send.reset_mock()
        self.api.send.side_effect = TelegramError("sendMessage", status=403, permanent=True)
        self.text("Hola", 11)
        self.text("Hola", 11)
        self.api.send.assert_called_once()
        self.agent.respond.assert_called_once()

    def test_mascot_animation_delivers_once_and_only_to_paired_private_chat(self):
        self.text("/beli", 2)
        self.api.send_animation.assert_not_called()
        self.pair()
        self.text("/beli", 11, user=self.owner)
        self.api.send_animation.assert_not_called()
        self.text("/beli", 11)
        self.text("/beli", 11)
        self.api.send_animation.assert_called_once()
        user, gif = self.api.send_animation.call_args.args
        self.assertEqual(user, self.user)
        self.assertTrue(gif.startswith(b"GIF89a"))
        self.text("/ana", 12)
        self.text("/belocito", 13)
        self.assertEqual(self.api.send_animation.call_count, 3)
        self.api.send_animation.assert_called_with(self.user, gif)
        self.agent.respond.assert_not_called()

    def test_public_rate_limits_advance_while_owner_pairing_and_replies_retry(self):
        limit = TelegramError("sendMessage", status=429, retry_after=30)
        self.api.send.side_effect = limit
        for number, command in enumerate(("/start", "/link invalid"), start=1):
            self.text(command, number, user=self.owner)
            self.text(command, number, user=self.owner)
        self.assertEqual(self.api.send.call_count, 2)
        code = self.telegram.invite(self.user)
        with self.assertRaises(TelegramError):
            self.text("/start " + code, 10)
        self.api.send.side_effect = None
        self.text("/start " + code, 10)
        self.api.send.assert_called_with(self.user, PAIRED)
        self.api.send.side_effect = limit
        for number, body in ((11, "/link invalid"), (12, "Hola")):
            with self.assertRaises(TelegramError):
                self.text(body, number)
        self.api.send.side_effect = None
        self.text("/link invalid", 11)
        self.api.send.assert_called_with(self.user, INVALID_CODE)
        self.text("Hola", 12)
        self.api.send.assert_called_with(self.user, self.agent.respond.return_value)

    def test_private_voice_and_text_share_one_session_and_owner_profile(self):
        self.pair()
        self.wa_text("Hola", "wa-turn")
        whatsapp = self.agent.respond.call_args
        self.text("Mis obligaciones", 11)
        written = self.agent.respond.call_args
        self.assertEqual(written.args[:2], ("Mis obligaciones", self.connector))
        self.assertEqual(whatsapp.args[1:3], written.args[1:3])
        self.assertNotEqual(whatsapp.args[3], written.args[3])
        self.assertNotEqual(whatsapp.kwargs["session"], written.kwargs["session"])
        self.api.audio.return_value = b"synthetic telegram audio"
        self.stt.transcribe.return_value = "¿Qué obligaciones registré?"
        self.telegram.handle(self.event(12, voice="A123_FE-42"))
        self.stt.transcribe.assert_called_once_with(self.api.audio.return_value)
        spoken = self.agent.respond.call_args
        self.assertEqual(spoken.args[0], self.stt.transcribe.return_value)
        self.assertEqual(spoken.kwargs["session"], written.kwargs["session"])
        self.assertNotEqual(spoken.args[3], written.args[3])
        with self.ledger.transaction() as state:
            self.assertEqual(self.telegram.notification_target(state), (self.user, written.kwargs["session"]))
            self.assertEqual(state.binding["telegram_activity"], 2)
            self.assertIsNone(state.binding["user_message_at"])
        for item in (self.api.audio.return_value, self.stt.transcribe.return_value.encode(),
                     self.agent.respond.return_value.encode(), b"Mis obligaciones", b"A123_FE-42"):
            self.assertNotIn(item, self.path.read_bytes())

    def test_binding_controls_are_local_to_whatsapp_and_private_reference_filter_is_shared(self):
        self.pair()
        for index, command in enumerate(("disconnect", "desvincula", "desconecta belo", "conecta belo " + "b" * 64,
                                         "vincula " + "X" * 32, "link " + "X" * 32)):
            self.text(command, 12 + index)
            self.api.send.assert_called_with(self.user, MAC_CONTROLS)
            self.stt.transcribe.return_value = command
            self.telegram.handle(self.event(20 + index, voice="voice"))
            self.api.send.assert_called_with(self.user, MAC_CONTROLS)
        self.agent.respond.assert_not_called()
        with self.ledger.transaction() as state:
            self.assertEqual(state.binding["belo_connector"], self.connector)
            self.assertEqual(state.binding["sender"], self.owner)
        self.text("password: synthetic", 32)
        self.api.send.assert_called_with(self.user, PROTECTED)
        self.agent.respond.assert_not_called()
        self.agent.respond.return_value = "Go to https://synthetic.example/approve."
        self.text("¿Dónde reviso mi cotización?", 33)
        self.assertNotIn("synthetic.example", self.api.send.call_args.args[1])

    def test_retry_after_restart_only_for_same_request_and_current_pair(self):
        self.pair()
        self.api.send.side_effect = OSError("synthetic outage")
        with self.assertRaises(OSError):
            self.text("Mis obligaciones privadas", 11)
        first = self.agent.respond.call_args
        self.telegram = TelegramChannel(Ledger(self.path), self.api, self.bot, self.stt, self.agent)
        self.api.send.side_effect = None
        self.api.send.reset_mock()
        self.text("Un mensaje distinto", 11)
        self.text("Mis obligaciones privadas", 11, user=self.owner)
        self.api.send.assert_not_called()
        self.text("Mis obligaciones privadas", 11)
        self.agent.respond.assert_called_with(*first.args, **first.kwargs, retry=True)
        self.text("Mis obligaciones privadas", 11)
        self.api.send.assert_called_once_with(self.user, self.agent.respond.return_value)
        self.assertEqual(self.agent.respond.call_count, 2)

    def test_unlink_clears_only_telegram_and_blocks_old_messages_on_repair(self):
        self.pair()
        self.api.send.side_effect = OSError()
        with self.assertRaises(OSError):
            self.text("saldo", 11)
        first = self.agent.respond.call_args
        with self.ledger.transaction() as state:
            previous = dict(state.binding)
            state.binding.update(telegram_income_turn="x", telegram_next_income_poll=9999, income_turn="keep")
        self.telegram.unlink()
        with self.ledger.transaction() as state:
            self.assertIsNone(self.telegram.notification_target(state))
            self.assertIsNone(state.binding["telegram_income_turn"])
            self.assertIsNone(state.binding["telegram_next_income_poll"])
            self.assertEqual(state.binding["income_turn"], "keep")
            for field in ("generation", "agent_profile", "sender", "belo_connector"):
                self.assertEqual(state.binding[field], previous[field])
        self.api.send.side_effect = None
        self.pair(20)
        self.api.send.reset_mock()
        self.text("saldo", 11)
        self.telegram.handle(self.event(19, voice="undelivered-prior-message"))
        self.api.send.assert_not_called()
        self.api.audio.assert_not_called()
        self.text("hola", 21)
        self.assertEqual(self.agent.respond.call_count, 2)
        self.assertNotEqual(self.agent.respond.call_args.kwargs["session"], first.kwargs["session"])

    def test_legacy_owner_and_connector_changes_invalidate_pending_and_active_telegram(self):
        code = self.telegram.invite(self.user)
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE binding SET generation=generation+1, belo_connector=?", ("b" * 64,))
        self.text("/start " + code, 7)
        self.api.send.assert_called_with(self.user, INVALID_CODE)
        self.pair()
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE binding SET agent_profile=lower(hex(randomblob(32)))")
        self.api.send.reset_mock()
        self.text("consulta", 11)
        self.api.send.assert_not_called()
        with self.ledger.transaction() as state:
            self.assertIsNone(self.telegram.notification_target(state))
        self.pair(12)
        self.wa_text("desconecta belo", "wa-disconnect")
        self.text("consulta", 13)
        self.agent.respond.assert_not_called()

    def test_permanent_voice_failure_gives_text_without_agent_access(self):
        self.pair()
        self.api.audio.side_effect = TelegramError("getFile", permanent=True)
        self.telegram.handle(self.event(11, voice="missing"))
        self.api.send.assert_called_with(self.user, AUDIO_UNAVAILABLE)
        self.stt.transcribe.assert_not_called()
        self.agent.respond.assert_not_called()

    def test_paired_voice_defaults_to_text_and_explicit_requests_fall_back_to_text(self):
        self.telegram.speaker = speaker = Mock()
        speaker.synthesize.return_value = b"OggS demo"
        self.stt.transcribe.return_value = "¿Qué necesito pagar?"
        self.telegram.handle(self.event(9, voice="unpaired"))
        self.api.audio.assert_not_called()
        speaker.synthesize.assert_not_called()
        self.pair()
        self.api.send.reset_mock()
        message = self.event(11, voice="synthetic-note")
        self.telegram.handle(message)
        self.api.send.assert_called_once_with(self.user, self.agent.respond.return_value)
        self.assertNotIn("voice", self.agent.respond.call_args.kwargs)
        speaker.synthesize.assert_not_called()
        self.api.send.reset_mock()
        self.stt.transcribe.return_value = "¿Qué necesito pagar? Respóndeme con un audio."
        message = self.event(12, voice="synthetic-note")
        self.telegram.handle(message)
        self.telegram.handle(message)
        self.api.send_voice.assert_called_once_with(self.user, b"OggS demo")
        self.api.send.assert_not_called()
        speaker.synthesize.assert_called_once_with(self.agent.respond.return_value)
        self.assertTrue(self.agent.respond.call_args.kwargs["voice"])
        self.api.send_voice.side_effect = TelegramError("sendVoice", status=403, permanent=True)
        self.text("¿Qué necesito pagar? ¿Puedes responder en una nota de voz?", 13)
        self.api.send.assert_called_once_with(self.user, self.agent.respond.return_value)
        self.assertTrue(self.agent.respond.call_args.kwargs["voice"])
        self.assertEqual(self.api.send_voice.call_count, 2)
        self.telegram.unlink()
        self.telegram.handle(self.event(14, voice="unlinked"))
        self.assertEqual(self.stt.transcribe.call_count, 2)
        self.assertEqual(speaker.synthesize.call_count, 2)

    def test_staging_approval_and_collection_links_remain_text_for_voice_requests(self):
        self.pair()
        self.api.send.reset_mock()
        self.telegram.speaker = speaker = Mock()
        self.stt.transcribe.return_value = "Revisa la operación de prueba. Respóndeme por audio."
        operation = "12345678-1234-4234-8234-123456789abc"
        links = ("http://127.0.0.1:18080/belo/approve/" + operation, "belo-staging://collect/" + operation)
        with patch.dict("os.environ", {"BANK_ENVIRONMENT": "staging"}):
            for number, link in enumerate(links, 11):
                self.agent.respond.return_value = f"Aquí está el enlace de prueba.\n{link}"
                self.telegram.handle(self.event(number, voice="synthetic-note"))
                self.api.send.assert_called_with(self.user, self.agent.respond.return_value)
        speaker.synthesize.assert_not_called()
        self.api.send_voice.assert_not_called()

    def test_delivery_holds_binding_lock_until_send_and_duplicate_is_consumed_once(self):
        self.pair()
        entered, finish, unlink_started = threading.Event(), threading.Event(), threading.Event()

        def send(user, reply):
            entered.set()
            self.assertTrue(finish.wait(5))
            return True

        def revoke():
            unlink_started.set()
            self.telegram.unlink()

        self.api.send.reset_mock()
        self.api.send.side_effect = send
        with ThreadPoolExecutor(max_workers=3) as pool:
            sent = pool.submit(self.text, "consulta", 11)
            self.assertTrue(entered.wait(5))
            duplicate = pool.submit(self.text, "consulta", 11)
            unlink = pool.submit(revoke)
            self.assertTrue(unlink_started.wait(5))
            self.assertFalse(unlink.done())
            finish.set()
            for future in (sent, duplicate, unlink):
                future.result(timeout=5)
        self.api.send.assert_called_once()
        self.agent.respond.assert_called_once()
