import os
import tempfile
import unittest
from contextlib import closing
from datetime import date, datetime, timezone
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

from gateway import analytics
from gateway.spending_forecast import next_month_forecast


PROFILE = "a" * 64
BINDING = "b" * 64
OTHER = "c" * 64
TODAY = date(2026, 1, 12)
NOW = datetime(2026, 1, 12, 18, tzinfo=timezone.utc)


def movement(day, amount, currency="USD", *, direction="expense"):
    key = "|".join((day, amount, currency, direction))
    return {"id": sha256(key.encode()).hexdigest(), "date": day, "currency": currency, "amount": amount,
            "direction": direction, "category": "food"}


class SpendingForecastTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "analytics.sqlite3"
        env = patch.dict(os.environ, {"BANK_ENVIRONMENT": "staging"})
        env.start()
        self.addCleanup(env.stop)

    def sync(self, rows, *, binding=BINDING, now=NOW):
        return analytics.sync_history(self.path, PROFILE, binding, now=now,
                                      fetch=lambda *_: {"transactions": rows, "next": None})

    def forecast(self, *, profile=PROFILE, binding=BINDING, today=TODAY, **options):
        return next_month_forecast(self.path, profile, binding, today=today, **options)

    def test_median_uses_complete_month_totals_and_preserves_currency_and_precision(self):
        rows = [movement("2025-09-30", "1"), movement("2025-10-01", "8.123456789"),
                movement("2025-10-31", "2"), movement("2025-11-01", "75.123456789"),
                movement("2025-12-31", "6.123456789"), movement("2025-12-06", "2", "BTC"),
                movement("2025-11-07", "0.0123456789", "BTC"), movement("2025-10-19", "2", "EUR"),
                movement("2025-11-14", "1000", direction="income"),
                movement("2025-12-14", "100", direction="exchange"), movement("2026-01-01", "999")]
        self.assertTrue(self.sync(rows))
        self.assertTrue(self.sync([movement("2025-10-11", "2000"), movement("2025-11-11", "2000")], binding=OTHER))
        self.assertEqual(self.forecast(), {"period": "2026-02", "as_of": "2025-12-31", "history_months": 3,
                                          "estimates": [{"currency": "BTC", "amount": "0.0123456789"},
                                                        {"currency": "EUR", "amount": "0"},
                                                        {"currency": "USD", "amount": "10.123456789"}]})
        self.assertEqual(self.forecast(binding=OTHER)["estimates"], [{"currency": "USD", "amount": "2000"}])
        self.assertEqual(self.forecast(profile=OTHER)["history_months"], 0)

    def test_usd_forecast_converts_by_date_and_uses_median_of_combined_month_totals(self):
        rows = [movement("2025-09-30", "1000", "EUR"), movement("2025-10-01", "100.004"),
                movement("2025-10-01", "3980", "COP"), movement("2025-10-31", "10", "COP"),
                movement("2025-11-07", "0.01"), movement("2025-11-07", "400000", "COP"),
                movement("2025-12-06", "1"), movement("2025-12-06", "8000", "COP"),
                movement("2025-11-14", "1000", "BRL", direction="income"),
                movement("2026-01-01", "999", "ARS")]
        self.assertTrue(self.sync(rows))
        self.assertTrue(self.sync([movement("2025-10-20", "5000", "BTC")], binding=OTHER))
        quotes = {"2025-10-01": Decimal(4000), "2025-10-31": Decimal(2000),
                  "2025-11-07": Decimal(2000), "2025-12-06": Decimal(4000)}
        with patch("gateway.spending_usd.historical_rates", return_value={"COP": quotes}) as lookup:
            self.assertEqual(self.forecast(in_usd=True),
                             {"period": "2026-02", "as_of": "2025-12-31", "history_months": 3,
                              "estimates": [{"currency": "USD", "amount": "101.00"}]})
            lookup.assert_called_once_with({"COP": set(quotes)})

    def test_usd_forecast_requires_verification_for_every_settled_expense(self):
        rows = [movement("2025-10-01", "30"), movement("2025-10-01", "10", "USDT"),
                movement("2025-11-07", "40"), movement("2025-12-06", "50"), movement("2025-12-06", "7", "EUR")]
        self.assertTrue(self.sync(rows))
        with patch("gateway.spending_usd.historical_rates", return_value={
                "USDT": {"2025-10-03": Decimal("0.99")}, "EUR": {"2025-11-28": Decimal("0.94")}}):
            self.assertEqual(self.forecast(in_usd=True),
                             {"period": "2026-02", "as_of": "2025-12-31", "history_months": 3,
                              "estimates": [], "fx_missing": ["EUR", "USDT"]})

    def test_missing_partial_and_stale_imports_never_become_zero_forecasts(self):
        empty = {"period": "2026-02", "as_of": None, "history_months": 0, "estimates": []}
        self.assertEqual(self.forecast(), empty)
        self.assertFalse(self.path.exists())
        partial = lambda *_: {"transactions": [movement("2025-11-09", "35")], "next": 2}
        self.assertFalse(analytics.sync_history(self.path, PROFILE, BINDING, now=NOW, fetch=partial))
        self.assertEqual(self.forecast(), empty)
        self.assertTrue(self.sync([]))
        scope = analytics.account_scope(PROFILE, BINDING)
        with closing(analytics.open_database(self.path)) as db:
            for first_day, completed in (("2025-10-02", NOW.isoformat()),
                                         ("2025-10-01", "2025-12-31T23:00:00+00:00")):
                with self.subTest(first_day=first_day), db:
                    db.execute("UPDATE imports SET first_day=?,completed=? WHERE scope=?", (first_day, completed, scope))
                self.assertEqual(self.forecast(), empty)

    def test_complete_empty_history_and_leap_day_cutoff(self):
        self.assertTrue(self.sync([], now=datetime(2024, 3, 1, tzinfo=timezone.utc)))
        self.assertEqual(self.forecast(today=date(2024, 3, 19)),
                         {"period": "2024-04", "as_of": "2024-02-29", "estimates": [], "history_months": 3})
        with patch.dict(os.environ, {"BANK_ENVIRONMENT": "production"}), self.assertRaises(ValueError):
            self.forecast(today=date(2024, 3, 19))
