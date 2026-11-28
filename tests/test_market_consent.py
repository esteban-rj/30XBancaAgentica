import json
import os
import tempfile
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gateway.belocito import respond
from gateway.channel import Channel
from gateway.conversation import RecentConversation
from gateway.store import Ledger
from tests.test_belocito_agent import tool_owner, tool_stream
from tests.test_hermes_intent_service import Stream, chunk
from tests.test_market_reference import terms


@patch.dict(os.environ, {"OPENAI_API_KEY": "fixture"})
class MarketConsentTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.clock = Mock(return_value=500)
        self.history = RecentConversation(clock=self.clock, ttl=60)
        self.ledger = Ledger(Path(folder.name) / "gateway.db")
        self.sender = "573000000101"
        self.whatsapp = Mock()
        self.belo = tool_owner()
        self.memory = tool_owner()
        self.choice = "unrelated"
        self.generic = "¿En qué te ayudo?"
        self.channel = Channel(self.ledger, self.whatsapp, agent=SimpleNamespace(respond=self.agent))
        self.send("vincula " + self.ledger.invite(self.sender), "bind")
        self.rate = self.enter_patch("gateway.market.read_rate")
        self.enter_patch("gateway.market.market_today", return_value=date(2026, 4, 30))

    def enter_patch(self, target, **opts):
        mocked = patch(target, **opts)
        self.addCleanup(mocked.stop)
        return mocked.start()

    def agent(self, text, binding, profile, turn, **kwargs):
        return respond(text, binding, profile, turn, call=self.model, history=self.history,
                       belo=self.belo, memory=self.memory, linked=tool_owner(), **kwargs)

    def model(self, **request):
        if request["extra_body"].get("response_format"):
            return Stream(chunk(json.dumps({"decision": self.choice}), "stop"))
        text = request["messages"][-1]["content"]
        if text.startswith("¿Cuál es la tasa de ARS/COP"):
            return tool_stream("get_market_reference", terms("ARS", "COP"))
        if text.startswith("Compara"):
            return tool_stream("get_market_reference", terms(period="7d"))
        if text.startswith("Estoy pensando"):
            return tool_stream("offer_market_reference", terms(period="7d"))
        if text.startswith("Estoy evaluando BTC"):
            return tool_stream("offer_market_reference", terms("BTC", "USD"))
        return Stream(chunk(self.generic, "stop"))

    def send(self, text, mid):
        self.channel.handle({"type": "text", "text": {"body": text}, "id": mid, "from": self.sender})
        return self.whatsapp.send.call_args.args[1]

    def test_requested_ars_cop_is_answered_on_first_message_without_account_access(self):
        self.rate.return_value = date(2026, 4, 29), Decimal("2.25")
        answer = self.send("¿Cuál es la tasa de ARS/COP?", "direct")
        self.rate.assert_called_once_with("bcra", "ARS", "COP", date(2026, 4, 30))
        self.assertIn("2026-04-29 · 1 ARS = 2.25 COP", answer)
        self.assertIn("Banco Central de la República Argentina", answer)
        self.assertNotIn("?", answer)
        self.assertNotIn("TradingView", answer)
        self.send("Sí", "stale")
        self.assertEqual(self.rate.call_count, 1)
        self.belo.call.assert_not_called()

    def test_explicit_history_returns_change_without_an_offer(self):
        self.rate.side_effect = [(date(2026, 4, 30), Decimal("4000")), (date(2026, 4, 23), Decimal("3750"))]
        answer = self.send("Compara USD/COP esta última semana", "history")
        self.assertIn("+6.67%", answer)
        self.assertNotIn("?", answer)

    def test_accept_delivers_numeric_change_only_after_confirmation(self):
        offer = self.send("Estoy pensando en cambiar USD a COP", "offer")
        self.assertIn("USD/COP", offer)
        self.assertIn("Frankfurter", offer)
        self.rate.assert_not_called()
        self.rate.side_effect = [(date(2026, 4, 30), Decimal("4000")), (date(2026, 4, 23), Decimal("3750"))]
        answer = self.send("Sí", "confirm")
        self.assertIn("2026-04-30 · 1 USD = 4000 COP", answer)
        self.assertIn("+6.67%", answer)
        self.send("Sí", "confirm")
        self.send("Sí", "second-confirm")
        self.assertEqual(self.rate.call_count, 2)
        self.belo.call.assert_not_called()

    def test_conditional_reply_keeps_offer_and_no_discards_it(self):
        self.send("Estoy pensando en cambiar USD a COP", "offer")
        self.choice = "clarify"
        repeat = self.send("Solo si se puede pagar después", "conditional")
        self.assertIn("¿Quieres", repeat)
        self.assertIn("omitimos", self.send("No", "decline"))
        self.send("Sí", "too-late")
        self.rate.assert_not_called()

    def test_unrelated_reply_binding_rotation_and_expiration_invalidate_the_offer(self):
        for key in ("unrelated", "binding", "expired"):
            with self.subTest(cause=key):
                self.send("Estoy pensando en cambiar USD a COP", "offer-" + key)
                if key == "unrelated":
                    self.assertEqual(self.send("Cuéntame algo distinto", "another-topic"), self.generic)
                elif key == "binding":
                    self.send("conecta belo " + "c" * 64, "new-generation")
                else:
                    self.clock.return_value += 61
                self.send("Sí", "consent-" + key)
                self.rate.assert_not_called()

    def test_stale_positive_delivery_cannot_confirm_a_new_offer(self):
        self.send("Sí", "old-message")
        self.send("Estoy pensando en cambiar USD a COP", "new-offer")
        self.send("Sí", "old-message")
        self.rate.assert_not_called()

    def test_chart_link_passes_gateway_only_from_the_confirmed_offer(self):
        message = self.send("Estoy evaluando BTC frente al dólar", "chart")
        self.assertIn("¿Te lo envío?", message)
        self.assertNotIn("https://", message)
        accepted = self.send("Sí", "yes-chart")
        chart = "https://www.tradingview.com/chart/?symbol=COINBASE%3ABTCUSD"
        self.assertIn(chart, accepted)
        self.rate.assert_not_called()
        for i, invented in enumerate((chart, "https://charts.invalid/btc", "https://www.tradingview.com.evil/")):
            self.generic = invented
            reply = self.send("¿Qué tienes para mí?", f"unverified-{i}")
            self.assertNotIn(invented, reply)
