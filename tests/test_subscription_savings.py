import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from gateway.belocito import respond
from gateway.belocito_memory import FinancialMemory, allowed_memory_writes
from gateway.conversation import RecentConversation
from tests.test_belocito_agent import tool_owner, tool_stream
from tests.test_belocito_memory import key


class SubscriptionSavingsTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "memory.sqlite"
        self.history = RecentConversation()

    def save(self, name, amount, *, currency="COP", owner="alice", recurrence="monthly"):
        instruction = f"Save {name} {amount} {currency} {recurrence}"
        memory = FinancialMemory(key(owner), key(instruction), path=self.path, allowed_writes=allowed_memory_writes(instruction))
        memory.call("save_obligation", {"label": name, "amount": amount, "currency": currency, "recurrence": recurrence})

    def ask(self, text, owner="alice", model=None):
        memory = FinancialMemory(key(owner), key(text), path=self.path)
        return respond(text, "", key(owner), key(text), session=key("session"), history=self.history,
                       call=model, memory=memory, belo=tool_owner(), linked=tool_owner())

    def test_exact_savings_request_reads_only_recurring_services_in_the_owner_profile(self):
        self.save("Netflix", "30900")
        self.save("Disney+", "24900", owner="bob")
        self.save("Disney souvenir", "100")
        self.assertIn("¿Qué suscripciones pagas", self.ask("Necesito Ahorrar"))
        self.save("Disney+", "24900")
        model = Mock(side_effect=AssertionError("No model needed"))
        reply = self.ask("¡Necesito Ahorrar!", model=model)
        self.assertIn("Disney+", reply)
        self.assertIn("dar de baja Netflix para ahorrar 30900 COP al mes", reply)
        self.assertNotIn("souvenir", reply)
        model.assert_not_called()
        self.assertIn("¿Qué suscripciones pagas", self.ask("Quiero ahorrar", owner="bob"))
        self.assertEqual(len(FinancialMemory(key("alice"), key("rows"), path=self.path).call("list_obligations", {})["obligations"]), 3)

    @patch.dict(os.environ, {"OPENAI_API_KEY": "synthetic"})
    def test_model_skill_compares_different_billing_periods_and_does_not_convert_currencies(self):
        self.save("Spotify", "100", currency="USD", recurrence="yearly")
        self.save("Apple Music", "10", currency="USD")
        model = Mock(return_value=tool_stream("review_subscription_savings", {"language": "en"}))
        reply = self.ask("Can I cut back on subscriptions?", model=model)
        self.assertIn("dropping Apple Music to save 10 USD per month", reply)
        model.assert_called_once()
        self.save("Netflix", "30", currency="USD")
        self.save("Disney+", "1200", currency="COP")
        mixed = self.ask("Help me save money")
        self.assertIn("Which one would you keep?", mixed)
        self.assertNotIn("dropping Disney+", mixed)
