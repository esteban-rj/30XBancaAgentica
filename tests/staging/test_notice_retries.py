import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from urllib.error import HTTPError

from gateway.channel import Channel
from gateway.notifications import POLL_INTERVAL, WINDOW_SECONDS, poll_income
from gateway.store import Ledger
from gateway.telegram_channel import TelegramChannel
from gateway.telegram_transport import TelegramError


class NoticeRetries(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "gateway.sqlite3"
        self.now = 1700000000
        self.store = Ledger(self.path, lambda: self.now)
        self.agent, self.transport = Mock(), Mock()
        self.turn = None
        def agent(profile, binding, session, turn, *, delivered=False):
            if delivered:
                return None
            if self.turn is None:
                self.turn = turn
            return "notice" if turn == self.turn else None
        self.agent.income_notification.side_effect = agent
        self.telegram = TelegramChannel(self.store, self.transport, "12345", agent=self.agent)
        self.whatsapp = Channel(self.store, self.transport, agent=self.agent)
        with self.store.transaction() as state:
            state.binding.update(sender="123456", agent_profile="a"*64, belo_connector="b"*64, activity=1,
                                 user_message_at=self.now, telegram_bot="12345", telegram_user="12346",
                                 telegram_epoch="c"*64, telegram_link_message=5, telegram_activity=1)
            state.binding["telegram_owner"] = self.telegram.owner_scope(state.binding)

    def test_rate_limited_telegram_reuses_original_claim_after_restart(self):
        self.transport.send.side_effect = [TelegramError("sendMessage", status=429, retry_after=300), True]
        poll_income(self.telegram, telegram=True)
        self.now += POLL_INTERVAL
        self.telegram.ledger = Ledger(self.path, lambda: self.now)
        poll_income(self.telegram, telegram=True)
        self.transport.send.assert_called_once()
        self.now += 300 - POLL_INTERVAL
        poll_income(self.telegram, telegram=True)
        self.assertEqual(self.transport.send.call_count, 2)
        self.assertTrue(self.agent.income_notification.call_args.kwargs["delivered"])
        self.assertEqual({call.args[3] for call in self.agent.income_notification.call_args_list}, {self.turn})
        self.now += POLL_INTERVAL
        poll_income(self.telegram, telegram=True)
        self.assertEqual(self.transport.send.call_count, 2)

    def test_meta_rate_limit_will_retry_a_rejected_send(self):
        self.transport.send.side_effect = [HTTPError("https://invalid.example", 429, "rate limited", {}, None), True]
        poll_income(self.whatsapp)
        self.now += POLL_INTERVAL
        poll_income(self.whatsapp)
        self.assertEqual(self.transport.send.call_count, 2)
        self.assertTrue(self.agent.income_notification.call_args.kwargs["delivered"])
        self.assertEqual({call.args[3] for call in self.agent.income_notification.call_args_list}, {self.turn})

    def test_lost_ack_resumes_ack_only_even_after_whatsapp_window_closes(self):
        self.transport.send.return_value = True
        previous = self.agent.income_notification.side_effect
        def failed_ack(*args, **kwargs):
            if kwargs.get("delivered"):
                raise TimeoutError()
            return previous(*args, **kwargs)
        self.agent.income_notification.side_effect = failed_ack
        with self.assertRaises(TimeoutError):
            poll_income(self.whatsapp)
        self.whatsapp.ledger = Ledger(self.path, lambda: self.now)
        self.now += WINDOW_SECONDS
        self.agent.income_notification.side_effect = previous
        poll_income(self.whatsapp)
        self.transport.send.assert_called_once()
        self.assertTrue(self.agent.income_notification.call_args.kwargs["delivered"])
        self.assertEqual(self.agent.income_notification.call_args.args[3], self.turn)
        with self.store.transaction() as state:
            self.assertIsNone(state.binding["income_turn"])
