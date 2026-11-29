import json
import unittest
from datetime import date, timedelta
from decimal import Decimal
from io import BytesIO
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from gateway.spending_usd import DAY_SECONDS, EPOCH, RESPONSE_LIMIT, usd_spending


def expense(day, amount, code, category=None):
    return {"date": day, "amount": amount, "currency": code, "category": category}


def quote(day, code, rate, base="USD"):
    return {"date": day, "quote": code, "rate": rate, "base": base}


def candle(day, close, trades=4):
    timestamp = (date.fromisoformat(day) - EPOCH).days * DAY_SECONDS
    return [timestamp, "1", "1", "1", close, "1", "1", trades]


def exchange(code, *candles):
    return {"error": [], "result": {f"{code}/USD": list(candles), "last": candles[-1][0]}}


def response(payload):
    return BytesIO(json.dumps(payload).encode())


class SpendingUsdTests(unittest.TestCase):
    def test_combines_currencies_at_their_own_dates_and_queries_only_market_data(self):
        def fetch(url, *, timeout):
            self.assertEqual(timeout, 4)
            parsed = urlsplit(url)
            self.assertEqual(parsed.scheme, "https")
            if parsed.netloc == "api.frankfurter.dev":
                self.assertEqual(parsed.path, "/v2/rates")
                self.assertEqual(parse_qs(parsed.query), {"base": ["USD"], "from": ["2025-02-24"],
                                                         "to": ["2025-04-05"]})
                return response([quote("2025-03-03", "COP", 4000), quote("2025-04-04", "COP", 4000),
                                 quote("2025-04-05", "COP", 5000), quote("2025-04-06", "COP", 1000)])
            self.assertEqual((parsed.netloc, parsed.path), ("api.kraken.com", "/0/public/OHLC"))
            self.assertEqual(parse_qs(parsed.query), {"pair": ["USDTUSD"], "interval": ["1440"],
                                                     "assetVersion": ["1"], "since": [str(candle("2025-04-04", "1")[0])]})
            return response(exchange("USDT", candle("2025-04-05", "0.975"), candle("2025-04-06", "1")))

        current = [expense("2025-04-04", "80000", "COP", "food"), expense("2025-04-05", "100000", "COP", "food"),
                   expense("2025-04-05", "40", "USDT", "food"), expense("2025-04-05", "6", "USD", "Netflix")]
        previous = [expense("2025-03-03", "200000", "COP"), expense("2025-03-03", "15", "USD")]
        with patch("gateway.spending_usd.urlopen", side_effect=fetch) as opener:
            result = usd_spending(iter(current), iter(previous))
        self.assertEqual(opener.call_count, 2)
        precise = Decimal(result.pop("change_percent_precise"))
        self.assertEqual(precise.quantize(Decimal("0.0001")), Decimal("30.7692"))
        self.assertEqual(result, {"monthly": [{"currency": "USD", "current": "85.00", "previous": "65.00",
                                              "change_percent": "30.77"}], "fx_missing": [], "fx_missing_current": [],
                                  "fx_missing_previous": [], "categories": [
                                      {"category": "Netflix", "currency": "USD", "amount": "6.00"},
                                      {"category": "food", "currency": "USD", "amount": "79.00"}]})

    def test_uses_committed_usdc_close_and_reports_missing_comparisons_by_period(self):
        def fetch(url, *, timeout):
            if "kraken.com" in url:
                return response(exchange("USDC", candle("2025-04-04", "0.985"), candle("2025-04-05", "1.10")))
            return response([quote("2025-03-02", "TST", 3, "COP"), quote("2025-03-04", "TST", 2)])

        current = [expense("2025-04-05", "100", "USDC")]
        previous = [expense("2025-03-02", "10", "USD"), expense("2025-03-02", "20", "TST")]
        with patch("gateway.spending_usd.urlopen", side_effect=fetch):
            result = usd_spending(current, previous)
        self.assertEqual(result["monthly"], [{"currency": "USD", "current": "98.50", "previous": "10.00",
                                               "change_percent": None}])
        self.assertEqual(result["categories"], [{"category": "other", "currency": "USD", "amount": "98.50"}])
        self.assertEqual(result["fx_missing"], ["TST"])
        self.assertEqual(result["fx_missing_current"], [])
        self.assertEqual(result["fx_missing_previous"], ["TST"])

    def test_missing_stablecoin_rates_never_use_parity_or_stale_values(self):
        with patch("gateway.spending_usd.urlopen", return_value=response(exchange(
                "USDT", candle("2025-04-03", "0.98"), candle("2025-04-04", "1", trades=0),
                candle("2025-04-05", "1.01")))):
            result = usd_spending([expense("2025-04-05", "500", "USDT")], ())
        self.assertEqual(result, {"monthly": [], "categories": [], "fx_missing": ["USDT"],
                                  "change_percent_precise": None,
                                  "fx_missing_current": ["USDT"], "fx_missing_previous": []})

    def test_missing_or_conflicting_public_rates_keep_safe_usd_subset(self):
        rows = [quote("2025-03-28", "COP", 4100), quote("2025-04-04", "EUR", 1), quote("2025-04-04", "EUR", 2),
                quote("2025-04-04", "ARS", True), quote("2025-04-99", "ARS", 3)]
        current = [expense("2025-04-05", "10", code) for code in ("ARS", "COP", "EUR", "USD")]
        with patch("gateway.spending_usd.urlopen", return_value=response(rows)):
            result = usd_spending(current, ())
        self.assertEqual(result["fx_missing"], ["ARS", "COP", "EUR"])
        self.assertEqual(result["monthly"], [{"currency": "USD", "current": "10.00", "previous": "0.00",
                                               "change_percent": None}])

    def test_reference_rate_can_use_last_publication_across_weekend(self):
        with patch("gateway.spending_usd.urlopen", return_value=response([quote("2025-04-04", "COP", 4000)])):
            result = usd_spending([expense("2025-04-06", "4000", "COP")], ())
        self.assertEqual(result["monthly"][0]["current"], "1.00")
        self.assertFalse(result["fx_missing"])

    def test_direct_fiat_division_preserves_a_half_cent_tie(self):
        with patch("gateway.spending_usd.urlopen", return_value=response([quote("2025-04-05", "BRL", 3)])):
            result = usd_spending([expense("2025-04-05", "0.015", "BRL")], ())
        self.assertEqual(result["monthly"][0]["current"], "0.01")

    def test_rate_transport_failure_keeps_usd_only_result(self):
        current = [expense("2025-04-05", "50", "COP"), expense("2025-04-05", "10", "USD")]
        for failure in (TimeoutError(), BytesIO(b"{"), BytesIO(b"x" * (RESPONSE_LIMIT + 1))):
            with self.subTest(failure=type(failure)), patch("gateway.spending_usd.urlopen") as opener:
                if isinstance(failure, Exception):
                    opener.side_effect = failure
                else:
                    opener.return_value = failure
                result = usd_spending(current, ())
                self.assertEqual(result["monthly"][0]["current"], "10.00")
                self.assertEqual(result["fx_missing"], ["COP"])

    def test_long_fiat_history_loads_consecutive_bounded_windows(self):
        quotes = {"2025-01-08": 4000, "2025-03-19": 2000, "2025-06-26": 5000}

        def fetch(url, *, timeout):
            query = parse_qs(urlsplit(url).query)
            start, end = query["from"][0], query["to"][0]
            return response([quote(day, "COP", rate) for day, rate in quotes.items() if start <= day <= end])

        payments = [expense(day, "20000", "COP") for day in quotes]
        with patch("gateway.spending_usd.urlopen", side_effect=fetch) as opener:
            report = usd_spending(payments, ())
        self.assertEqual(report["monthly"][0]["current"], "19.00")
        self.assertFalse(report["fx_missing"])
        windows = []
        for call in opener.call_args_list:
            query = parse_qs(urlsplit(call.args[0]).query)
            windows.append((date.fromisoformat(query["from"][0]), date.fromisoformat(query["to"][0])))
        windows.sort()
        self.assertEqual(len(windows), 3)
        self.assertEqual(windows[0][0], date(2025, 1, 1))
        self.assertEqual(windows[-1][1], date(2025, 6, 26))
        for (start, end), (next_start, _) in zip(windows, windows[1:]):
            self.assertLessEqual(end - start, timedelta(days=74))
            self.assertEqual(next_start, end + timedelta(days=1))

    def test_native_dollars_need_no_lookup_and_round_after_summing(self):
        current = [expense("2025-04-05", "0.004", "USD", "food"), expense("2025-04-05", "0.001", "USD", "food")]
        with patch("gateway.spending_usd.urlopen") as opener:
            empty = usd_spending((), ())
            result = usd_spending(current, ())
        opener.assert_not_called()
        self.assertEqual(empty, {"monthly": [], "categories": [], "fx_missing": [],
                                 "change_percent_precise": None,
                                 "fx_missing_current": [], "fx_missing_previous": []})
        self.assertEqual(result["monthly"][0]["current"], "0.01")
        self.assertEqual(result["categories"][0]["amount"], "0.01")
