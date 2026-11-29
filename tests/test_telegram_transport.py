import json
import tempfile
import threading
import unittest
from email import policy
from email.parser import BytesParser
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from gateway.telegram_transport import (
    HOST, POLL_TIMEOUT, UPDATE_RETENTION, TelegramAPI, TelegramError, poller_lock, run_poll, telegram_event,
)


TOKEN = "12:synthetic_test_token"
BOT = 12
USER = 3456789012345


def private_update(update_id=70, **message):
    return {
        "update_id": update_id,
        "message": {"message_id": update_id + 100, "date": 1700000000,
                    "chat": {"id": USER, "type": "private", "username": "synthetic_name"},
                    "from": {"id": USER, "is_bot": False}, **message},
    }


def http_response(value, *, status=200, length=-1):
    raw = value if isinstance(value, bytes) else json.dumps(value).encode()
    response = Mock(status=status, length=len(raw) if length == -1 else length)
    response.read.side_effect = lambda size: raw[:size]
    response.__enter__ = Mock(return_value=response)
    response.__exit__ = Mock(return_value=False)
    return response


def ok(value):
    return http_response({"ok": True, "result": value})


class TelegramAPITests(unittest.TestCase):
    def setUp(self):
        self.connection = Mock()
        http = patch("gateway.telegram_transport.http.client.HTTPSConnection", return_value=self.connection)
        self.constructor = http.start()
        self.addCleanup(http.stop)
        self.api = TelegramAPI(TOKEN)

    def test_api_uses_bot_id_plain_text_and_outbound_long_poll(self):
        self.connection.getresponse.side_effect = [
            ok({"id": BOT, "is_bot": True, "username": "synthetic_bot"}),
            ok([private_update(text="saldo")]),
            ok({"message_id": 1, "chat": {"id": USER, "type": "private"}}),
        ]
        self.assertEqual(self.api.identify(), {"id": BOT, "username": "synthetic_bot"})
        self.assertEqual(self.api.updates(70), [private_update(text="saldo")])
        self.assertTrue(self.api.send(str(USER), "Hola <b>vida</b>"))
        self.assertEqual(self.constructor.call_args_list, [call(HOST, timeout=12), call(HOST, timeout=POLL_TIMEOUT + 10),
                                                           call(HOST, timeout=12)])
        requests = [item.args for item in self.connection.request.call_args_list]
        self.assertEqual([(method, path) for method, path, _, _ in requests],
                         [("POST", f"/bot{TOKEN}/{name}") for name in ("getMe", "getUpdates", "sendMessage")])
        self.assertEqual(json.loads(requests[1][2]), {"offset": 70, "timeout": POLL_TIMEOUT, "limit": 20,
                                                     "allowed_updates": ["message"]})
        self.assertEqual(json.loads(requests[2][2]), {"chat_id": USER, "text": "Hola <b>vida</b>", "protect_content": True,
                                                     "link_preview_options": {"is_disabled": True}})

    def test_api_errors_retain_safe_status_and_backoff(self):
        self.connection.getresponse.side_effect = [
            http_response({"ok": False, "error_code": 429, "description": TOKEN,
                           "parameters": {"retry_after": 8}}, status=429),
            http_response({"ok": False, "description": TOKEN}, status=403),
            OSError(TOKEN),
        ]
        with self.assertRaises(TelegramError) as flood:
            self.api.updates(70)
        self.assertEqual((flood.exception.status, flood.exception.retry_after, flood.exception.permanent), (429, 8, False))
        with self.assertRaises(TelegramError) as blocked:
            self.api.send(USER, "Hola")
        self.assertEqual((blocked.exception.status, blocked.exception.permanent), (403, True))
        with self.assertRaises(TelegramError) as network:
            self.api.identify()
        for captured in (flood, blocked, network):
            self.assertNotIn(TOKEN, str(captured.exception))
            self.assertIsNone(captured.exception.__context__)

    def test_send_rejects_non_private_destination_and_uncertain_receipt(self):
        for destination in ("@public", 0, -USER, True, "0345", 2 ** 52):
            with self.subTest(destination=destination), self.assertRaises(TelegramError) as invalid:
                self.api.send(destination, "Hola")
            self.assertTrue(invalid.exception.permanent)
        self.connection.request.assert_not_called()
        self.connection.getresponse.return_value = ok({"message_id": 3, "chat": {"id": USER + 1, "type": "private"}})
        with self.assertRaises(TelegramError) as wrong_chat:
            self.api.send(USER, "Hola")
        self.assertFalse(wrong_chat.exception.permanent)

    def test_send_voice_posts_protected_ogg_as_multipart_to_the_paired_destination(self):
        audio = b"OggS synthetic"
        for destination, data in (("@public", audio), (USER, b"invalid"), (-USER, audio)):
            with self.subTest(destination=destination), self.assertRaises(TelegramError):
                self.api.send_voice(destination, data)
        self.connection.request.assert_not_called()
        self.connection.getresponse.return_value = ok({"message_id": 3, "chat": {"id": USER, "type": "private"}})
        self.assertTrue(self.api.send_voice(str(USER), audio))
        method, path, body, headers = self.connection.request.call_args.args
        self.assertEqual((method, path), ("POST", f"/bot{TOKEN}/sendVoice"))
        header = ("Content-Type: " + headers["Content-Type"] + "\r\n\r\n").encode()
        envelope = BytesParser(policy=policy.default).parsebytes(header + body)
        fields = {part.get_param("name", header="Content-Disposition"): part for part in envelope.iter_parts()}
        self.assertEqual(fields["chat_id"].get_payload(decode=True), str(USER).encode())
        self.assertEqual(fields["protect_content"].get_payload(decode=True), b"true")
        self.assertEqual(fields["voice"].get_filename(), "reply.ogg")
        self.assertEqual(fields["voice"].get_content_type(), "audio/ogg")
        self.assertEqual(fields["voice"].get_payload(decode=True), audio)
        self.connection.getresponse.return_value = ok({"message_id": 4, "chat": {"id": USER + 1, "type": "private"}})
        with self.assertRaises(TelegramError):
            self.api.send_voice(USER, audio)

    def test_animation_upload_is_protected_and_confirms_the_private_chat(self):
        self.connection.getresponse.return_value = ok({"message_id": 9, "chat": {"id": USER, "type": "private"}})
        gif = b"GIF89a synthetic animation"
        self.assertTrue(self.api.send_animation(USER, gif))
        method, path, payload, headers = self.connection.request.call_args.args
        self.assertEqual((method, path), ("POST", f"/bot{TOKEN}/sendAnimation"))
        self.assertTrue(headers["Content-Type"].startswith("multipart/form-data; boundary="))
        self.assertIn(b'name="animation"; filename="ana-de-belo.gif"', payload)
        self.assertIn(b'name="protect_content"\r\n\r\ntrue', payload)
        self.assertIn(gif, payload)

    def test_voice_download_uses_fixed_origin_and_a_bounded_ogg_read(self):
        audio = b"OggS synthetic"
        download = http_response(audio, length=None)
        self.connection.getresponse.side_effect = [ok({"file_path": "voice/file_001.oga", "file_size": len(audio)}), download]
        with patch("gateway.telegram_transport.MAX_VOICE_BODY", 16):
            self.assertEqual(self.api.audio("Synthetic_file-id"), audio)
        self.assertEqual(json.loads(self.connection.request.call_args_list[0].args[2]), {"file_id": "Synthetic_file-id"})
        self.connection.request.assert_called_with("GET", f"/file/bot{TOKEN}/voice/file_001.oga", None, {})
        download.read.assert_called_once_with(17)

    def test_voice_rejects_paths_redirects_and_oversize_downloads(self):
        for path in ("https://unsafe.example/file.ogg", "../voice.ogg", "voice/%2Ffile.ogg", "/voice.ogg", "voice.ogg?q=x"):
            with self.subTest(path=path):
                self.connection.reset_mock()
                self.connection.getresponse.return_value = ok({"file_path": path})
                with self.assertRaises(TelegramError) as invalid:
                    self.api.audio("file")
                self.assertTrue(invalid.exception.permanent)
                self.connection.request.assert_called_once()
        self.connection.reset_mock()
        self.connection.getresponse.side_effect = [ok({"file_path": "voice.ogg"}),
                                                   http_response(b"https://unsafe.example/voice.ogg", status=302)]
        with self.assertRaises(TelegramError) as redirect:
            self.api.audio("file")
        self.assertEqual(redirect.exception.status, 302)
        self.assertTrue(redirect.exception.permanent)
        self.assertEqual(self.connection.request.call_count, 2)
        with patch("gateway.telegram_transport.MAX_VOICE_BODY", 16):
            self.connection.getresponse.side_effect = [ok({"file_path": "voice.ogg"}),
                                                       http_response(b"OggS" + bytes(20), length=None)]
            with self.assertRaises(TelegramError) as oversized:
                self.api.audio("file")
            self.assertTrue(oversized.exception.permanent)


class TelegramEventTests(unittest.TestCase):
    def test_normalizes_text_and_voice_to_actual_numeric_sender(self):
        event = telegram_event(BOT, private_update(text="saldo", has_protected_content=True,
                                                    entities=[{"type": "bold", "offset": 0, "length": 5}]))
        self.assertEqual(event, {"from": str(USER), "id": f"telegram:{BOT}:{USER}:170", "timestamp": "1700000000",
                                 "type": "text", "text": {"body": "saldo"}})
        voice = telegram_event(BOT, private_update(voice={"file_id": "file_ID", "mime_type": "audio/ogg; codecs=opus"}))
        self.assertEqual(voice["audio"], {"id": "file_ID", "mime_type": "audio/ogg"})

    def test_ignores_untrusted_event_shapes(self):
        updates = [
            private_update(text="saldo", chat={"type": "group", "id": -USER}),
            private_update(text="saldo", chat={"type": "private", "id": USER + 1}),
            private_update(text="saldo", chat={"type": "private", "id": float(USER)}),
            private_update(text="saldo", forward_origin={}),
            private_update(text="saldo", via_bot={}),
            private_update(text="saldo", sender_chat={}),
            private_update(text="saldo", business_connection_id="synthetic"),
            private_update(text="saldo", is_from_offline=True),
            private_update(text="saldo", message_thread_id=3),
            private_update(text="saldo", edit_date=1700000001),
            private_update(**{"from": {"id": USER, "is_bot": True}, "text": "saldo"}),
            private_update(voice={"file_id": "file_ID", "mime_type": "audio/mpeg"}),
            private_update(text="Saldo de esta tarjeta:", entities=[{"type": "bank_card_number"}]),
            private_update(voice={"file_id": "file_ID"}, caption_entities=[{"type": "bank_card_number"}]),
            {"update_id": 72, "edited_message": private_update(text="saldo")["message"]},
            {"update_id": 72, "business_message": private_update(text="saldo")["message"]},
        ]
        for update in updates:
            with self.subTest(update=update):
                self.assertIsNone(telegram_event(BOT, update))


class TelegramPollingTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.ledger = SimpleNamespace(path=Path(directory.name) / "gateway.sqlite3")
        self.now = 1700000000

    def poll(self, bot, batches, process, **callbacks):
        stopped = threading.Event()
        pending = iter(batches)

        def updates(offset):
            value = next(pending, None)
            if value is None:
                stopped.set()
                return []
            if isinstance(value, Exception):
                raise value
            return value

        api = Mock(updates=Mock(side_effect=updates))
        wait = Mock()
        run_poll(api, bot, self.ledger, process, stop=stopped.is_set, wait=wait, clock=lambda: self.now, **callbacks)
        return [item.args[0] for item in api.updates.call_args_list], wait

    def test_offsets_survive_restart_are_bot_scoped_and_expire_after_retention(self):
        process = Mock()
        batch = [private_update(73, text="tres"), private_update(71, text="uno"),
                 private_update(71, text="duplicate"), {"update_id": 72, "channel_post": {}}]
        offsets, wait = self.poll(BOT, [batch], process)
        self.assertEqual(offsets, [0, 74])
        self.assertEqual([item.args[0]["text"]["body"] for item in process.call_args_list], ["uno", "tres"])
        wait.assert_not_called()
        process.reset_mock()
        self.assertEqual(self.poll(BOT, [batch], process)[0], [74, 74])
        process.assert_not_called()
        self.assertEqual(self.poll(BOT + 1, [], process)[0], [0])
        self.now += UPDATE_RETENTION
        self.assertEqual(self.poll(BOT, [[private_update(30, text="fresh")]], process)[0], [0, 31])
        self.assertEqual(process.call_args.args[0]["text"]["body"], "fresh")

    def test_retries_only_uncommitted_update_and_skips_a_permanent_delivery_error(self):
        process = Mock(side_effect=[None, TelegramError("sendMessage", status=429, retry_after=7),
                                    TelegramError("sendMessage", status=403, permanent=True), None])
        batch = [private_update(number, text="saldo") for number in (100, 101, 102)]
        offsets, wait = self.poll(BOT, [TelegramError("getUpdates", status=429, retry_after=9), batch, batch], process)
        self.assertEqual(offsets, [0, 0, 101, 103])
        self.assertEqual(wait.call_args_list, [call(9), call(7)])
        self.assertEqual([item.args[0]["id"].split(":")[-1] for item in process.call_args_list],
                         ["200", "201", "201", "202"])

    def test_one_local_poller_per_bot(self):
        api, process = Mock(), Mock()
        with poller_lock(self.ledger.path, BOT):
            with self.assertRaisesRegex(RuntimeError, "already running"):
                run_poll(api, BOT, self.ledger, process, stop=lambda: True)
            run_poll(api, BOT + 1, self.ledger, process, stop=lambda: True)
        api.updates.assert_not_called()

    def test_poll_heartbeat_and_sanitized_error_status(self):
        heartbeat, audit = Mock(), Mock()
        conflict = TelegramError("getUpdates", status=409)
        denied = TelegramError("getUpdates", status=401)
        process = Mock(side_effect=TelegramError(TOKEN, status=403, permanent=True))
        self.poll(BOT, [conflict, conflict, denied, [], [private_update(text="saldo")]], process,
                  on_poll=heartbeat, audit=audit)
        self.assertEqual(heartbeat.call_count, 3)
        self.assertEqual(audit.call_args_list, [call("telegram_poll_error", operation="getUpdates", status=409),
                                               call("telegram_poll_error", operation="getUpdates", status=401),
                                               call("telegram_poll_error", operation="processUpdate", status=403)])
