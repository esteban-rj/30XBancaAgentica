import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

from banking.dashboard import OwnerDashboard
from banking.recurring_fixture import STAGING_MERCHANTS
from banking.staging_ledger import binding_for
from gateway.belocito_memory import FinancialMemory, allowed_memory_writes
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
        environment = patch.dict(os.environ, {"BANK_ENVIRONMENT": "staging", "GATEWAY_DB": str(self.gateway),
                                                  "BELOCITO_DB": str(self.memory)})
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
        self.assertCountEqual(self.obligations(sol["agent_profile"]), STAGING_MERCHANTS["sol"])
        self.assertEqual(initialize(), "sol")
        self.assertEqual(self.binding(), sol)

        self.assertEqual(initialize("luna"), "luna")
        restored = self.binding()
        self.assertEqual((restored["agent_profile"], restored["belo_connector"], restored["generation"]),
                         (profile, binding_for("luna"), sol["generation"] + 1))
        self.assertIsNone(channel.session(restored))
        self.assertCountEqual(self.obligations(restored["agent_profile"]), ["Synthetic rent", *STAGING_MERCHANTS["luna"]])

    def test_seed_keeps_existing_energy_and_respects_deletions_on_restart(self):
        profile = "a" * 64
        with Ledger(self.gateway).transaction() as state:
            state.binding.update(sender="100001", agent_profile=profile)
            state.bind_connector(binding_for("luna"))
        energy = {"label": "Factura de energía", "amount": "72000", "currency": "COP",
                  "due_date": None, "recurrence": "monthly"}
        writer = FinancialMemory(profile, "b" * 64, path=self.memory)
        user_row = writer.confirm_obligation(energy)
        with ThreadPoolExecutor(3) as workers:
            self.assertEqual(list(workers.map(lambda _: initialize(), range(3))), ["luna"] * 3)
        entries = writer.call("list_obligations", {})["obligations"]
        self.assertEqual([row for row in entries if row["label"] == energy["label"]], [{"id": user_row["id"], **energy}])
        self.assertCountEqual([row["label"] for row in entries],
                              [energy["label"], *[name for name in STAGING_MERCHANTS["luna"] if name != "Electricity"]])
        dashboard = OwnerDashboard(self.gateway, self.memory, self.memory.with_name("analytics.sqlite3"), "staging")
        self.assertEqual(dashboard.get()["obligations"], [{k: v for k, v in row.items() if k != "id"} for row in entries])
        for label in ("Netflix", "Disney+", "Spotify", "Rappi Pro", "Uber One", "Claro"):
            row, = [row for row in entries if row["label"] == label]
            self.assertEqual((row["currency"], row["recurrence"]), ("COP", "monthly"))
            self.assertTrue(row["due_date"])
            self.assertGreater(int(row["amount"]), 0)
        netflix, = [row for row in entries if row["label"] == "Netflix"]
        editor = FinancialMemory(profile, "c" * 64, path=self.memory,
                                 allowed_writes=allowed_memory_writes("Delete Netflix"))
        self.assertEqual(editor.call("delete_obligation", {"id": netflix["id"]}), {"deleted": 1})
        initialize("sol")
        initialize("luna")
        self.assertNotIn("Netflix", self.obligations(profile))
        forgetter = FinancialMemory(profile, "d" * 64, path=self.memory,
                                    allowed_writes=allowed_memory_writes("forget my memory"))
        self.assertTrue(forgetter.call("forget_memory", {})["forgotten"])
        initialize()
        self.assertEqual(self.obligations(profile), [])

    def test_fresh_default_and_non_staging_guard(self):
        with patch.dict(os.environ, {"BANK_ENVIRONMENT": "production"}):
            with self.assertRaises(SystemExit):
                initialize("sol")
        self.assertFalse(self.gateway.exists())
        self.assertFalse(self.memory.exists())
        self.assertEqual(initialize(), "luna")
        original = self.binding()
        with patch.dict(os.environ, {"BANK_ENVIRONMENT": "production"}):
            with self.assertRaises(SystemExit):
                initialize("sol")
        self.assertEqual(self.binding(), original)


if __name__ == "__main__":
    unittest.main()
