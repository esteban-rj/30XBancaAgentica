import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from banking.staging_ledger import binding_for
from gateway.belocito_memory import FinancialMemory
from gateway.staging_owner import initialize
from gateway.store import Ledger
from gateway.telegram_channel import TelegramChannel


class StagingOwnerTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.gateway = root / "gateway.sqlite3"
        self.memory = root / "memory.sqlite3"
        environment = patch.dict(os.environ, {"BANK_ENVIRONMENT": "staging", "GATEWAY_DB": str(self.gateway)})
        environment.start()
        self.addCleanup(environment.stop)

    def binding(self):
        with Ledger(self.gateway).transaction() as state:
            return dict(state.binding)

    def obligations(self, profile):
        memory = FinancialMemory(profile, "4" * 64, path=self.memory)
        return [row["label"] for row in memory.call("list_obligations", {})["obligations"]]

    def test_upgrade_luna_switch_sol_and_restore_profile(self):
        ledger = Ledger(self.gateway)
        profile = "a" * 64
        with ledger.transaction() as state:
            state.binding.update(sender="100001", agent_profile=profile)
            state.bind_connector(binding_for("luna"))
        FinancialMemory(profile, "3" * 64, path=self.memory).confirm_obligation(
            {"label": "Synthetic rent", "currency": "USDT", "amount": "50", "recurrence": "monthly", "due_date": None})
        channel = TelegramChannel(ledger, Mock(), "8011")
        code = channel.invite("7022")
        channel.handle({"from": "7022", "id": "telegram:8011:7022:11", "type": "text", "text": {"body": "/start " + code}})
        original = self.binding()
        self.assertTrue(channel.session(original))
        self.assertEqual(initialize(), "luna")
        self.assertEqual(self.binding(), original)

        self.assertEqual(initialize("sol"), "sol")
        sol = self.binding()
        self.assertEqual((sol["sender"], sol["belo_connector"], sol["generation"]),
                         ("100002", binding_for("sol"), original["generation"] + 1))
        self.assertNotEqual(sol["agent_profile"], profile)
        self.assertIsNone(channel.session(sol))
        self.assertIsNone(sol["telegram_user"])
        self.assertEqual(self.obligations(sol["agent_profile"]), [])
        self.assertEqual(initialize(), "sol")
        self.assertEqual(self.binding(), sol)

        self.assertEqual(initialize("luna"), "luna")
        restored = self.binding()
        self.assertEqual((restored["agent_profile"], restored["belo_connector"], restored["generation"]),
                         (profile, binding_for("luna"), sol["generation"] + 1))
        self.assertIsNone(channel.session(restored))
        self.assertEqual(self.obligations(restored["agent_profile"]), ["Synthetic rent"])

    def test_fresh_default_and_non_staging_guard(self):
        with patch.dict(os.environ, {"BANK_ENVIRONMENT": "production"}):
            with self.assertRaises(SystemExit):
                initialize("sol")
        self.assertFalse(self.gateway.exists())
        self.assertEqual(initialize(), "luna")
        original = self.binding()
        with patch.dict(os.environ, {"BANK_ENVIRONMENT": "production"}):
            with self.assertRaises(SystemExit):
                initialize("sol")
        self.assertEqual(self.binding(), original)


if __name__ == "__main__":
    unittest.main()
