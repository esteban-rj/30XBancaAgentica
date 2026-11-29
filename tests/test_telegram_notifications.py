import unittest
from functools import partial
from unittest.mock import Mock

import test_income_notifications
from gateway.belocito import respond
from gateway.notifications import POLL_INTERVAL, WINDOW_SECONDS, poll_income
from gateway.telegram_channel import PAIRED, TelegramChannel


class TelegramNotificationTests(unittest.TestCase):
    def setUp(self):
        self.whatsapp = test_income_notifications.NotificationTests()
        self.addCleanup(self.whatsapp.doCleanups)
        self.whatsapp.setUp()
        self.api, self.agent = Mock(), Mock()
        self.api.send.return_value = True
        self.agent.respond.side_effect = partial(respond, channel="telegram")
        self.agent.income_notification.side_effect = self.whatsapp.private_request
        self.bot, self.user = "77777", "12345"
        self.telegram = TelegramChannel(self.whatsapp.store, self.api, self.bot, agent=self.agent)
        self.pair(self.user, 1)

    def message(self, user, number, text):
        self.telegram.handle({"from": user, "id": f"telegram:{self.bot}:{user}:{number}",
                              "type": "text", "text": {"body": text}})

    def pair(self, user, number):
        command = "/start " + self.telegram.invite(user)
        self.message(user, number, command)
        self.api.send.assert_called_with(user, PAIRED)

    def subscribe(self):
        self.message(self.user, 2, "activa avisos de ingresos al 20%")
        recipient, confirmation = self.api.send.call_args.args
        self.assertEqual(recipient, self.user)
        self.assertIn("te avisaré por Telegram", confirmation)
        self.assertIn("20%", confirmation)
        self.assertNotIn("24", confirmation)
        self.api.send.reset_mock()
        self.whatsapp.broker.reset_mock()

    def test_latest_opt_in_moves_delivery_to_telegram_after_the_whatsapp_window(self):
        self.whatsapp.subscribe()
        self.subscribe()
        self.whatsapp.clock += POLL_INTERVAL
        poll_income(self.whatsapp.channel)
        self.whatsapp.wa.send.assert_not_called()
        self.whatsapp.broker.assert_not_called()

        self.whatsapp.clock += WINDOW_SECONDS
        poll_income(self.telegram, telegram=True)
        self.api.send.assert_called_once()
        recipient, notice = self.api.send.call_args.args
        self.assertEqual(recipient, self.user)
        self.assertIn("Recibiste un depósito en belo", notice)
        self.assertIn("20%", notice)
        self.assertTrue(self.agent.income_notification.call_args.kwargs["delivered"])

        self.whatsapp.clock += POLL_INTERVAL
        poll_income(self.telegram, telegram=True)
        self.api.send.assert_called_once()
        self.whatsapp.wa.send.assert_not_called()

    def test_replacing_the_telegram_pair_during_a_poll_blocks_delivery(self):
        self.subscribe()
        replacement_user = "12346"

        def replace_pair(profile, binding, session, turn):
            notice = self.whatsapp.private_request(profile, binding, session, turn)
            self.assertIn("20%", notice)
            self.telegram.unlink()
            self.pair(replacement_user, 3)
            return notice

        self.agent.income_notification.side_effect = replace_pair
        self.whatsapp.clock += POLL_INTERVAL
        poll_income(self.telegram, telegram=True)
        self.api.send.assert_called_once_with(replacement_user, PAIRED)
        self.agent.income_notification.assert_called_once()
        self.assertNotIn("delivered", self.agent.income_notification.call_args.kwargs)
        self.whatsapp.wa.send.assert_not_called()

        self.agent.income_notification.side_effect = self.whatsapp.private_request
        self.whatsapp.clock += POLL_INTERVAL
        poll_income(self.telegram, telegram=True)
        self.api.send.assert_called_once_with(replacement_user, PAIRED)
        self.whatsapp.broker.assert_called_once()

    def test_deposit_suggests_a_vault_and_owner_selects_one_by_name(self):
        self.subscribe()
        vaults = [{"id": "10", "name": "Viaje"}, {"id": "20", "name": "Emergencias"}]
        self.whatsapp.broker.side_effect = lambda _, req: (
            {"amount": "25", "currency": "USD", "vaults": vaults} if req["op"] == "income_share" else
            {"deposits": ["a" * 64], "next": None})
        self.whatsapp.clock += POLL_INTERVAL
        poll_income(self.telegram, telegram=True)
        self.assertIn("en una alcancía", self.api.send.call_args.args[1])
        self.message(self.user, 3, "Sí")
        choices = self.api.send.call_args.args[1]
        self.assertIn("25 USD", choices)
        self.assertIn("¿En qué alcancía", choices)
        self.assertIn("1. Viaje\n2. Emergencias", choices)
        self.message(self.user, 4, "la de Emergencias")
        self.assertIn("abre «Emergencias» en la app de belo", self.api.send.call_args.args[1])
        self.assertEqual([item.args[1]["op"] for item in self.whatsapp.broker.call_args_list],
                         ["income_page", "income_share", "income_share"])
