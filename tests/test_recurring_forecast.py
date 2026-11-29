from datetime import date
import unittest

from banking.recurring_fixture import active_obligations, synthetic_year
from banking.recurring_forecast import forecast, month_start
from scripts.recurring_demo import backtest


class SyntheticRecurringTests(unittest.TestCase):
    def setUp(self):
        self.history = synthetic_year()
        self.transactions = self.history["transactions"]
        self.account = self.history["account"]
        self.cutoff = date.fromisoformat(self.history["end"])

    def test_full_year_is_reproducible_with_reciprocal_invoice_posting_links(self):
        self.assertEqual(self.history, synthetic_year())
        self.assertNotEqual(self.transactions, synthetic_year(31)["transactions"])
        self.assertEqual((self.history["start"], self.history["end"]), ("2025-11-01", "2026-10-31"))
        by_id = {row["id"]: row for row in self.transactions}
        self.assertEqual(len(by_id), len(self.transactions))
        obligations = self.history["obligations"]
        self.assertEqual(len({row["id"] for row in obligations}), len(obligations))
        self.assertEqual({row["category"] for row in obligations}, {"bill", "subscription", "obligation"})
        months = {month_start(self.cutoff, -offset).isoformat()[:7] for offset in range(12)}
        self.assertEqual({row["due_date"][:7] for row in obligations}, months)
        self.assertEqual({row["posted_on"][:7] for row in self.transactions}, months)
        for row in obligations:
            txn = by_id[row["transaction_id"]]
            self.assertEqual((txn["obligation_id"], txn["amount"], txn["currency"], txn["merchant"]),
                             (row["id"], row["amount"], row["currency"], row["merchant"]))

    def test_staging_accounts_and_rolling_windows_share_stable_invoice_sources(self):
        first = synthetic_year(account="luna")
        shifted = synthetic_year(account="luna", start=date(2025, 12, 1))
        self.assertEqual([row for row in first["obligations"] if row["due_date"] >= "2025-12-01"],
                         [row for row in shifted["obligations"] if row["due_date"] <= "2026-10-31"])
        luna = {row["label"]: row for row in active_obligations("luna", date(2026, 11, 24))}
        self.assertEqual(luna["Claro"]["due_date"], "2026-12-20")
        self.assertEqual(luna["Spotify"]["due_date"], "2026-11-27")
        self.assertTrue({"Disney+", "Netflix", "Rappi Pro", "Uber One"} <= set(luna))
        sol = {row["label"] for row in active_obligations("sol", date(2026, 11, 28))}
        self.assertIn("Movistar", sol)
        self.assertTrue({"Claro", "Disney+", "Rappi Pro"}.isdisjoint(sol))
        with self.assertRaises(ValueError):
            active_obligations("unknown", self.cutoff)

    def test_forecast_does_not_consume_future_or_reference_labels(self):
        cutoff = date(2026, 4, 30)
        before = [{key: value for key, value in row.items() if key not in {"id", "obligation_id"}}
                  for row in self.transactions if row["posted_on"] <= cutoff.isoformat()]
        expected = forecast(before, cutoff, account=self.account)
        self.assertEqual(forecast(self.transactions, cutoff, account=self.account), expected)
        self.assertEqual({row["observations"] for row in expected}, {6})
        self.assertEqual(len(expected), 11)

    def test_only_current_regular_series_in_scoped_posted_debits_are_projected(self):
        source = [row for row in self.transactions if row["merchant"] == "Netflix"]
        irrelevant = [{**row, **variation} for row in source for variation in (
            {"merchant": "Pending charge", "status": "pending"}, {"merchant": "Pay", "direction": "credit"},
            {"merchant": "Foreign", "account": "second-synthetic"})]
        inactive = [{**row, "merchant": "Inactive"} for row in source[:-1]]
        different_currency = [{**row, "currency": "USD"} for row in source[-2:]]
        result = forecast(self.transactions + irrelevant + inactive + different_currency,
                          self.cutoff, account=self.account)
        self.assertEqual({row["merchant"] for row in result}, {row["merchant"] for row in self.history["obligations"]})
        self.assertEqual({row["currency"] for row in result}, {"COP"})
        self.assertEqual(next(row["estimated_amount"] for row in result if row["merchant"] == "Netflix"), 30900)

    def test_calendar_model_predicts_a_leap_year_month_end(self):
        history = synthetic_year(start=date(2023, 2, 1))
        result = forecast(history["transactions"], date(2024, 1, 31), account=self.account)
        self.assertEqual(next(row["expected_posted_on"] for row in result if row["merchant"] == "Internet"),
                         "2024-02-29")

    def test_validation_scores_six_disjoint_next_months(self):
        report = backtest(self.history)
        self.assertEqual((report["first_validation_month"], report["last_validation_day"]),
                         ("2026-05-01", "2026-10-31"))
        for metrics in report["models"].values():
            self.assertEqual((metrics["issued"], metrics["actual"], metrics["matched"]), (66, 66, 66))
        self.assertLess(report["models"]["calendar_adaptive"]["mean_absolute_days"],
                        report["models"]["fixed_30_last"]["mean_absolute_days"])
