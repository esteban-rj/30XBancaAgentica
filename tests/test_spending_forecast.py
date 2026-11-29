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
from gateway.spending_forecast import holt_forecast, next_month_forecast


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

    def set_first_day(self, day, *, binding=BINDING):
        with closing(analytics.open_database(self.path)) as db, db:
            db.execute("UPDATE imports SET first_day=? WHERE scope=?", (day, analytics.account_scope(PROFILE, binding)))

    def test_holt_damps_rising_and_falling_trends_and_clamps_negative_projections(self):
        for amounts, expected in (((100, 120, 140), "170.5956"), ((140, 120, 100), "69.4044"),
                                  ((100, 40, 0), "0"), ((55, 55, 55), "55")):
            with self.subTest(amounts=amounts):
                self.assertEqual(holt_forecast([Decimal(amount) for amount in amounts], steps=2), Decimal(expected))

    def test_native_forecast_uses_complete_month_totals_and_preserves_currency_and_precision(self):
        rows = [movement("2025-10-01", "80.123456789", "COP"), movement("2025-10-31", "20", "COP"),
                movement("2025-11-01", "120.123456789", "COP"), movement("2025-12-31", "140.123456789", "COP"),
                movement("2025-11-14", "1000", "COP", direction="income"),
                movement("2025-12-14", "100", "COP", direction="exchange"), movement("2026-01-01", "999", "COP")]
        self.assertTrue(self.sync(rows))
        self.set_first_day("2025-10-01")
        other_rows = [movement(day, "2000") for day in ("2025-10-11", "2025-11-11", "2025-12-11")]
        self.assertTrue(self.sync(other_rows, binding=OTHER))
        self.set_first_day("2025-10-01", binding=OTHER)
        with patch("gateway.spending_usd.historical_rates") as lookup:
            self.assertEqual(self.forecast(), {"period": "2026-02", "as_of": "2025-12-31", "history_months": 3,
                                              "estimates": [{"currency": "COP", "amount": "170.719056789"}]})
            self.assertEqual(self.forecast(binding=OTHER)["estimates"], [{"currency": "USD", "amount": "2000"}])
            lookup.assert_not_called()
        self.assertEqual(self.forecast(profile=OTHER)["history_months"], 0)

    def test_usd_forecast_converts_by_date_and_fits_unrounded_monthly_totals(self):
        rows = [movement("2025-09-30", "1000", "EUR"), movement("2025-10-01", "100.004"),
                movement("2025-10-01", "3980", "COP"), movement("2025-10-31", "10", "COP"),
                movement("2025-11-07", "120"), movement("2025-11-07", "2000", "COP"),
                movement("2025-12-06", "140.004"), movement("2025-12-06", "4000", "COP"),
                movement("2025-11-14", "1000", "BRL", direction="income"),
                movement("2026-01-01", "999", "ARS")]
        self.assertTrue(self.sync(rows))
        self.set_first_day("2025-10-01")
        self.assertTrue(self.sync([movement("2025-10-20", "5000", "BTC")], binding=OTHER))
        quotes = {"2025-10-01": Decimal(4000), "2025-10-31": Decimal(2000),
                  "2025-11-07": Decimal(2000), "2025-12-06": Decimal(4000)}
        with patch("gateway.spending_usd.historical_rates", return_value={"COP": quotes}) as lookup:
            self.assertEqual(self.forecast(in_usd=True),
                             {"period": "2026-02", "as_of": "2025-12-31", "history_months": 3,
                              "estimates": [{"currency": "USD", "amount": "171.59"}]})
            lookup.assert_called_once_with({"COP": set(quotes)})

    def test_usd_forecast_drops_unusable_older_months_and_keeps_recent_contiguous_history(self):
        rows = [movement("2025-07-01", "9000"), movement("2025-08-01", "10", "EUR"),
                movement("2025-09-01", "25"), movement("2025-10-01", "50"),
                movement("2025-11-01", "75"), movement("2025-12-01", "100")]
        self.assertTrue(self.sync(rows))
        with patch("gateway.spending_usd.historical_rates", return_value={"EUR": {}}):
            self.assertEqual(self.forecast(in_usd=True),
                             {"period": "2026-02", "as_of": "2025-12-31", "history_months": 4,
                              "estimates": [{"currency": "USD", "amount": "134.83"}]})

    def test_usd_forecast_refuses_partial_estimates_when_a_recent_month_has_unverified_rates(self):
        rows = [movement("2025-07-01", "10"), movement("2025-08-01", "20"), movement("2025-09-01", "25"),
                movement("2025-10-01", "30"), movement("2025-10-01", "10", "USDT"),
                movement("2025-11-07", "40"), movement("2025-12-06", "50"), movement("2025-12-06", "7", "EUR")]
        self.assertTrue(self.sync(rows))
        with patch("gateway.spending_usd.historical_rates", return_value={
                "USDT": {"2025-10-03": Decimal("0.99")}, "EUR": {"2025-11-28": Decimal("0.94")}}):
            forecast = self.forecast(in_usd=True)
        self.assertEqual(forecast["estimates"], [])
        self.assertEqual(forecast["fx_missing"], ["EUR", "USDT"])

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

    def test_six_complete_months_end_on_leap_day_and_forecast_two_months_ahead(self):
        rows = [movement("2023-08-31", "9999"), movement("2023-09-01", "100"), movement("2023-10-01", "120"),
                movement("2023-11-01", "140"), movement("2023-12-01", "160"), movement("2024-01-01", "180"),
                movement("2024-02-29", "200"), movement("2024-03-01", "9999")]
        self.assertTrue(self.sync(rows, now=datetime(2024, 3, 2, tzinfo=timezone.utc)))
        self.assertEqual(self.forecast(today=date(2024, 3, 19), in_usd=True),
                         {"period": "2024-04", "as_of": "2024-02-29", "history_months": 6,
                          "estimates": [{"currency": "USD", "amount": "224.97"}]})

    def test_complete_empty_history_needs_no_rates_and_preserves_source_separation(self):
        self.assertTrue(self.sync([], now=datetime(2024, 3, 1, tzinfo=timezone.utc)))
        with patch("gateway.spending_usd.historical_rates") as lookup:
            self.assertEqual(self.forecast(today=date(2024, 3, 19), in_usd=True),
                             {"period": "2024-04", "as_of": "2024-02-29", "estimates": [], "history_months": 6})
            lookup.assert_not_called()
        with patch.dict(os.environ, {"BANK_ENVIRONMENT": "production"}), self.assertRaises(ValueError):
            self.forecast(today=date(2024, 3, 19))
