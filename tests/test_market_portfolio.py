import http.client
import json
import tempfile
import threading
import time
import unittest
from contextlib import closing
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock, patch

from banking import hermes_mcp
from banking.dashboard import OwnerDashboard
from banking.owner import RequestError
from banking.portfolio_market import PortfolioMarket
from banking.server import create_server
from gateway.store import Ledger


BINDING = "a" * 64
OWNER_KEY = "synthetic-owner-key-" * 3
ROUTE = "/api/belo/market-performance"
TODAY = date(2026, 3, 31)


def rate(asset, day, value):
    return {"base": "USD", "quote": asset, "date": day, "rate": Decimal(value)}


class PortfolioMarketTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.ledger = Ledger(self.directory / "gateway.db")
        self.bind(BINDING)
        self.broker = Mock(return_value={"assets": ["TST", "USD", "COP", "BTC"]})
        self.rates = Mock(return_value=[
            rate("COP", "2026-02-27", "4000"),
            rate("COP", "2026-03-16", "3900"),
            rate("COP", "2026-03-30", "3800"),
            rate("BTC", "2026-02-28", "0.00002"),
            rate("BTC", "2026-03-31", "0.000025"),
            rate("BTC", "2026-04-01", "1"),
            rate("TST", "2026-01-01", "4"),
            rate("TST", "2026-03-16", "5"),
        ])
        self.market = PortfolioMarket(self.ledger.path, request=self.broker, read_rates=self.rates, today=lambda: TODAY)

    def bind(self, digest):
        with self.ledger.transaction() as state:
            state.binding["sender"] = "573000000000"
            state.bind_connector(digest)

    def test_month_change_is_measured_in_usd_per_currency_and_reports_date_gaps(self):
        result = self.market.get()
        self.broker.assert_called_once_with(BINDING, {"op": "market_assets"})
        self.rates.assert_called_once_with(date(2026, 2, 28), TODAY)
        self.assertEqual((result["start"], result["end"]), ("2026-02-28", "2026-03-31"))
        rows = {row["currency"]: row for row in result["assets"]}
        self.assertEqual(rows["COP"]["change_pct"], "5.2632")
        self.assertEqual((rows["COP"]["first_date"], rows["COP"]["last_date"]), ("2026-02-27", "2026-03-30"))
        self.assertEqual(rows["BTC"]["change_pct"], "-20.0000")
        self.assertEqual(rows["USD"]["change_pct"], "0.0000")
        self.assertEqual(rows["TST"], {"currency": "TST", "status": "unavailable"})

    def test_rates_outage_returns_no_change_for_unknown_assets(self):
        self.rates.side_effect = TimeoutError
        result = self.market.get()
        self.assertEqual(result["source_status"], "unavailable")
        self.assertEqual([row["currency"] for row in result["assets"] if row["status"] == "available"], ["USD"])

    def test_link_changed_during_public_lookup_discards_result(self):
        def replace(*args):
            self.bind("b" * 64)
            return []

        self.rates.side_effect = replace
        with self.assertRaises(RequestError) as error:
            self.market.get()
        self.assertEqual(error.exception.status, 409)

    def test_owner_http_session_required_before_any_portfolio_read(self):
        dashboard = OwnerDashboard(self.ledger.path, environment="staging")
        service = create_server(0, owner_secret=OWNER_KEY, belo_approvals=None, dashboard=dashboard,
                                portfolio_market=self.market)
        worker = threading.Thread(target=service.serve_forever, kwargs={"poll_interval": .02}, daemon=True)
        worker.start()
        self.addCleanup(service.server_close)
        self.addCleanup(worker.join)
        self.addCleanup(service.shutdown)
        with closing(http.client.HTTPConnection("127.0.0.1", service.server_port)) as client:
            client.request("GET", ROUTE)
            with client.getresponse() as response:
                self.assertEqual(response.status, 401)
                response.read()
            self.broker.assert_not_called()
            client.request("POST", "/api/login", json.dumps({"key": OWNER_KEY}), {"Content-Type": "application/json"})
            with client.getresponse() as response:
                self.assertEqual(response.status, 200)
                cookie = response.getheader("Set-Cookie").split(";", 1)[0]
                response.read()
            client.request("GET", ROUTE, headers={"Cookie": cookie})
            with client.getresponse() as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(response.getheader("Cache-Control"), "no-store")
                self.assertEqual(json.load(response)["source"], "Frankfurter")

    def test_read_only_connector_returns_positive_symbols_only_on_owner_socket(self):
        grant_dir = self.directory / "g"
        grant_dir.mkdir(mode=0o700)
        provider = [{"currency": "USD", "amount": "100.50"}, {"currency": "ZERO", "amount": "0"},
                    {"currency": "BTC", "amount": "0.001"}, {"currency": "DEBT", "amount": "-5"}]
        with patch.multiple(hermes_mcp, GRANT_DIRECTORY=grant_dir, APPROVAL_DIRECTORY=self.directory / "a"), \
                patch("banking.belo.read_balances", return_value=provider) as read, \
                hermes_mcp.grant_broker(BINDING, "synthetic-token", "account:read",
                                       time.monotonic() + 5, owner_reads=True):
            message = {"op": "market_assets"}
            with self.assertRaises(OSError):
                hermes_mcp.approval_request("b" * 64, message)
            with self.assertRaises(OSError):
                hermes_mcp.approval_request(BINDING, {"op": "confirm"})
            with self.assertRaises(OSError):
                hermes_mcp.rpc_request(BINDING, grant_dir, message)
            read.assert_not_called()
            self.assertEqual(hermes_mcp.approval_request(BINDING, message), {"assets": ["BTC", "USD"]})
            read.assert_called_once_with("synthetic-token")
