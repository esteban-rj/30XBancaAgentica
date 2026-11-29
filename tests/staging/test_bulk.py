import hashlib
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from banking.staging_ledger import ACCOUNTS, FIXTURE_CARD, StagingLedger
from banking.staging_provider import StagingProvider


def key(label):
    return hashlib.sha256(label.encode()).hexdigest()


def funds(provider, unit):
    balances = provider.call("belo_get_balances", {})["balances"]
    return next((Decimal(row["amount"]) for row in balances if row["currency"] == unit), Decimal(0))


class StagingLoadTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "load.sqlite3"
        self.now = datetime(2026, 11, 29, 23, 59, tzinfo=timezone.utc).timestamp()

    def open(self):
        ledger = StagingLedger(self.path, lambda: self.now)
        return ledger, {account: StagingProvider(ledger, account) for account in ACCOUNTS}

    def test_parallel_deposits_and_approved_transfers_conserve_balances_after_replay(self):
        ledger, users = self.open()
        accounts = tuple(ACCOUNTS)
        seed_count, transfer_count = 80, 120
        def deposit(i):
            account = accounts[i % 2]
            return users[account].call("belo_simulate_deposit", {"currency": "XTS", "amount": "5.25"},
                                       key(f"parallel-credit-{i}"))["id"]
        with ThreadPoolExecutor(8) as pool:
            deposits = list(pool.map(deposit, list(range(seed_count)) * 2))
        self.assertEqual(deposits[:seed_count], deposits[seed_count:])
        self.assertEqual(len(set(deposits)), seed_count)
        self.assertEqual(sum(funds(user, "XTS") for user in users.values()), Decimal("420.00"))

        def terms(i):
            return Decimal(50 + i % 75) / 100
        def transfer(i):
            sender, recipient = accounts[i % 2], accounts[(i + 1) % 2]
            user = users[sender]
            arguments = {"currency": "XTS", "address": "@" + recipient, "addressType": "BELOTAG",
                         "quoteAmount": str(terms(i))}
            proposal = user.call("belo_preview_transfer", arguments, key(f"parallel-transfer-{i}"))
            result = user.owner({"op": "confirm", "id": proposal["id"]})
            self.assertEqual(result["status"], "success")
            return result["reference"]
        with ThreadPoolExecutor(8) as pool:
            transfers = list(pool.map(transfer, list(range(transfer_count)) * 2))
        self.assertEqual(transfers[:transfer_count], transfers[transfer_count:])
        self.assertEqual(len(set(transfers)), transfer_count)
        ledger, users = self.open()
        with ThreadPoolExecutor(8) as pool:
            self.assertEqual(list(pool.map(transfer, range(transfer_count))), transfers[:transfer_count])
        expected = dict.fromkeys(accounts, Decimal("210"))
        for i in range(transfer_count):
            expected[accounts[i % 2]] -= terms(i)
            expected[accounts[(i + 1) % 2]] += terms(i)
        self.assertEqual({account: funds(user, "XTS") for account, user in users.items()}, expected)
        with closing(ledger.connect()) as db:
            rows = db.execute("SELECT body FROM history WHERE currency='XTS'").fetchall()
            self.assertEqual(len(rows), seed_count + 2 * transfer_count)
            self.assertEqual(db.execute("SELECT count(*) FROM reservations").fetchone()[0], 0)
        entries = [json.loads(row[0]) for row in rows]
        signed = sum(Decimal(row["amount"]) * (-1 if row["direction"] == "debit" else 1) for row in entries)
        self.assertEqual(signed, sum(expected.values()))

    def test_backfill_preserves_existing_accounts_and_catches_up_missing_utc_days(self):
        with patch.object(StagingLedger, "extend_fixture_days", lambda self, db: None):
            old, users = self.open()
            users["luna"].call("belo_simulate_deposit", {"currency": "XTS", "amount": "41.23"}, key("old-incoming"))
            prior_balance = {account: user.call("belo_get_balances", {}) for account, user in users.items()}
            with closing(old.connect()) as db:
                ids_before = set(db.execute("SELECT id,account FROM history"))
                db.execute("DROP TABLE fixture_days")
        ledger, users = self.open()
        with closing(ledger.connect()) as db:
            self.assertTrue(ids_before <= set(db.execute("SELECT id,account FROM history")))
        self.assertEqual(prior_balance, {account: user.call("belo_get_balances", {}) for account, user in users.items()})
        self.assertEqual(self.fixture_totals(ledger)["luna"][1], 213)
        self.now += 35 * 86400
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(lambda _: users["luna"].call("belo_list_cards", {}), range(10)))
        latest = self.fixture_totals(ledger)
        for account in ACCOUNTS:
            balance, days, through = latest[account]
            self.assertEqual(days, 248)
            self.assertEqual(through, "2027-01-03")
            self.assertEqual(balance, Decimal(users[account].call("belo_list_cards", {})["data"][1]["balance"]))
            self.assertEqual(users[account].call("belo_get_balances", {}), prior_balance[account])
        restarted, _ = self.open()
        self.assertEqual(self.fixture_totals(restarted), latest)
        self.now -= 5 * 86400
        rollback, _ = self.open()
        self.assertEqual(self.fixture_totals(rollback), latest)

    def fixture_totals(self, ledger):
        totals = {}
        with closing(ledger.connect()) as db:
            for account in ACCOUNTS:
                rows = db.execute("SELECT body FROM history WHERE account=?", (account,))
                activity = [entry for row in rows if (entry := json.loads(row[0])).get("fundingSource") == FIXTURE_CARD]
                expenses = [row for row in activity if row["type"] == "payment"]
                allowances = [row for row in activity if row["type"] == "allowance"]
                self.assertEqual(len(activity), len(expenses) + len(allowances))
                self.assertEqual(len({r["createdAt"][:10] for r in expenses}), len(expenses))
                self.assertEqual(len({r["createdAt"][:7] for r in allowances}), len(allowances))
                self.assertGreater(len({r["amount"] for r in expenses}), 60)
                self.assertEqual({r["direction"] for r in allowances}, {"internal"})
                balance = sum(Decimal(r["amount"]) for r in allowances) - sum(Decimal(r["amount"]) for r in expenses)
                self.assertEqual(balance, ledger.balance(db, account, FIXTURE_CARD, "USDT"))
                through = db.execute("SELECT through FROM fixture_days WHERE account=?", (account,)).fetchone()[0]
                totals[account] = balance, len(expenses), through
        return totals


if __name__ == "__main__":
    unittest.main()
