import io
import json
import unittest
from datetime import date
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from gateway.market import CHART_LINK, MARKET_OFFER, market_offer, market_reference, period_dates


def terms(base="USD", quote="COP", period="current", language="es"):
    return dict(base=base, quote=quote, period=period, language=language)


def response(day, rate, base="USD", quote="COP"):
    return io.BytesIO(json.dumps([dict(date=day, rate=rate, base=base, quote=quote)]).encode())


class MarketReferenceTests(unittest.TestCase):
    def setUp(self):
        today = patch("gateway.market.market_today", return_value=date(2026, 4, 30))
        self.addCleanup(today.stop)
        today.start()

    @patch("gateway.market.urlopen")
    def test_offer_is_local_and_discloses_pair_period_and_source(self, network):
        self.assertEqual(MARKET_OFFER["function"]["name"], "offer_market_reference")
        request = terms("GBP", "EUR", "7d", "en")
        normalized, prompt = market_offer(request)
        self.assertEqual(normalized, request)
        self.assertIn("European Central Bank via Frankfurter", prompt)
        self.assertIn("GBP/EUR (past 7 days)", prompt)
        self.assertIn("Frankfurter", market_offer(terms())[1])
        self.assertIn("TradingView", market_offer(terms("BTC", "USD"))[1])
        network.assert_not_called()

    @patch("gateway.market.urlopen")
    def test_explicit_tradingview_request_keeps_the_named_source_for_fiat(self, network):
        request = {**terms(), "source": "tradingview"}
        normalized, prompt = market_offer(request)
        self.assertIn("TradingView", prompt)
        self.assertNotIn("Frankfurter", prompt)
        self.assertIn("FX_IDC%3AUSDCOP", market_reference(normalized))
        network.assert_not_called()

    @patch("gateway.market.urlopen")
    def test_invalid_requests_never_make_external_calls(self, network):
        for request in ({}, terms("USD", "USD"), terms("BTC", "usd"), terms("123", "USD"),
                        terms("ETH:BTC"), terms(period="2026-06-01/2026-06-02"),
                        terms(period="2026-02-29/2026-03-01"), terms(period="2026-04-01/2026-02-01"),
                        terms(period=[]), terms(language="xx"), {**terms(), "source": "https://elsewhere.invalid"},
                        {**terms(), "account": "x"}):
            with self.subTest(request=request), self.assertRaises(ValueError):
                market_reference(request)
        network.assert_not_called()

    @patch("gateway.market.urlopen")
    def test_current_trm_uses_single_provider_and_only_public_pair_and_date(self, network):
        network.return_value = response("2026-04-29", 3801.11)
        message = market_reference(terms())
        self.assertIn("2026-04-29 · 1 USD = 3801.11 COP", message)
        self.assertIn("Superintendencia Financiera", message)
        self.assertIn("CC BY-SA 4.0", message)
        self.assertIn("belo", message)
        url = urlsplit(network.call_args.args[0])
        self.assertEqual((url.netloc, url.path), ("api.frankfurter.dev", "/v2/providers/banrep/rates"))
        self.assertEqual(parse_qs(url.query), {"base": ["USD"], "quotes": ["COP"], "date": ["2026-04-30"]})
        self.assertEqual(network.call_args.kwargs, {"timeout": 3})
        network.assert_called_once()

    @patch("gateway.market.urlopen")
    def test_argentine_peso_reference_preserves_pair_direction_and_source(self, network):
        for base, quote, rate in (("ARS", "COP", 2.2), ("COP", "ARS", 0.45)):
            with self.subTest(base=base):
                network.return_value = response("2026-04-29", rate, base, quote)
                answer = market_reference(terms(base, quote))
                self.assertIn(f"2026-04-29 · 1 {base} = {rate} {quote}", answer)
                self.assertIn("BCRA", answer)
                self.assertIn("/v2/providers/bcra/rates?", network.call_args.args[0])

    @patch("gateway.market.urlopen")
    def test_comparison_uses_published_endpoint_dates_in_requested_direction(self, network):
        network.side_effect = [response("2026-04-30", 0.80, "USD", "EUR"),
                               response("2026-03-30", 0.85, "USD", "EUR")]
        reply = market_reference(terms("USD", "EUR", "1m", "en"))
        self.assertIn("2026-03-30 · 1 USD = 0.85 EUR", reply)
        self.assertIn("2026-04-30 · 1 USD = 0.8 EUR", reply)
        self.assertIn("Calculated change · -5.88%", reply)
        self.assertIn("/providers/ecb/", network.call_args.args[0])

    @patch("gateway.market.urlopen")
    def test_same_observation_does_not_imply_market_was_flat(self, network):
        network.side_effect = [response("2026-04-24", 4000), response("2026-04-24", 4000)]
        msg = market_reference(terms(period="2026-04-25/2026-04-26"))
        self.assertIn("mismo dato", msg)
        self.assertNotIn("%", msg)
        self.assertEqual(msg.count("4000"), 1)

    @patch("gateway.market.urlopen")
    def test_spoken_percent_preserves_direction_and_identifies_the_observed_period(self, network):
        scenarios = [(0.009674, "cayó cerca de un 3 por ciento"), (0.010031, "subió menos del 1 por ciento"),
                     (0.01, "se mantuvo estable")]
        for end_rate, movement in scenarios:
            with self.subTest(rate=end_rate):
                network.side_effect = [response("2026-04-29", end_rate, "ARS", "USD"),
                                       response("2026-03-30", 0.01, "ARS", "USD")]
                reply = market_reference(terms("ARS", "USD", "1m"), spoken_summary=True)
                self.assertEqual(reply, f"El peso argentino {movement} frente al dólar estadounidense "
                                        "entre el 2026-03-30 y el 2026-04-29. ¿Quieres el desglose?")

    @patch("gateway.market.urlopen")
    def test_spoken_rate_keeps_exact_digits_and_date_without_a_fabricated_comparison(self, network):
        network.return_value = response("2026-04-29", 0.00071561, "ARS", "USD")
        reply = market_reference(terms("ARS", "USD"), spoken_summary=True)
        self.assertIn("2026-04-29", reply)
        self.assertIn("0,00071561 USD por cada ARS", reply)
        network.side_effect = [response("2026-04-24", 4000), response("2026-04-24", 4000)]
        reply = market_reference(terms(period="2026-04-25/2026-04-26"), spoken_summary=True)
        self.assertIn("mismo dato publicado el 2026-04-24", reply)
        self.assertNotIn("por ciento", reply)

    @patch("gateway.market.urlopen")
    def test_invalid_or_unavailable_data_offers_chart_without_amounts(self, network):
        failures = [
            response("2026-04-01", 4321), response("2026-05-01", 4321), response("2026-04-30", 4321, quote="USD"),
            response("2026-04-30", -4321), response("2026-04-30", None), response("2026-04-30", float("nan")),
            io.BytesIO(b"{"), io.BytesIO(b" " * 2049), OSError(),
        ]
        for failure in failures:
            with self.subTest(failure=failure):
                network.side_effect = [failure]
                reply = market_reference(terms())
                self.assertIn("verificable", reply)
                self.assertNotIn("4321", reply)
                self.assertTrue(CHART_LINK.search(reply))

    @patch("gateway.market.urlopen")
    def test_charts_and_arbitrary_pairs_are_local_and_never_substitute_a_stablecoin(self, network):
        for request, listing in ((terms("BTC", "USD"), "COINBASE%3ABTCUSD"),
                                 (terms("BTC", "USDT"), "BINANCE%3ABTCUSDT"),
                                 (terms("USDT", "COP"), "BINANCE%3AUSDTCOP")):
            with self.subTest(request=request):
                reply = market_reference(request)
                self.assertTrue(CHART_LINK.search(reply).group().endswith(listing))
                self.assertNotIn("1 BTC =", reply)
        custom = market_reference(terms("USD", "XYZ", "2026-03-10/2026-04-10", "en"))
        self.assertIn("Search for USDXYZ", custom)
        self.assertIn("2026-03-10 – 2026-04-10", custom)
        self.assertEqual(CHART_LINK.search(custom).group(), "https://www.tradingview.com/chart/")
        network.assert_not_called()

    def test_only_known_standalone_chart_links_are_recognized(self):
        url = "https://www.tradingview.com/chart/?symbol=COINBASE%3ABTCUSD"
        self.assertEqual(CHART_LINK.search("BTC/USD\n" + url).group(), url)
        for spoofed in (url + "&x=1", url + "/x", "text " + url, url.replace("com/", "com.example/"),
                        url.replace("BTCUSD", "OTHER"), url.replace("https", "http")):
            self.assertIsNone(CHART_LINK.search(spoofed))

    def test_calendar_month_end_leap_year_and_year_to_date(self):
        self.assertEqual(period_dates("1m", date(2024, 3, 31))[0], date(2024, 2, 29))
        self.assertEqual(period_dates("1y", date(2024, 2, 29))[0], date(2023, 2, 28))
        self.assertEqual(period_dates("ytd", date(2026, 1, 5))[0], date(2025, 12, 31))
        self.assertEqual(period_dates("2026-04-01/2026-04-01", date(2026, 4, 30)), (None, date(2026, 4, 1)))
