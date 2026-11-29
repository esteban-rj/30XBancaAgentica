import http.client
import json
import secrets
import sqlite3
import threading
import unittest
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from banking.belo_approvals import BeloApprovals
from banking.dashboard import OwnerDashboard, saved_obligations
from banking.server import create_server
from gateway.analytics import change_skill, month_start, open_database, sync_history
from gateway.belocito_memory import FinancialMemory
from gateway.channel import conversation_session
from gateway.store import Ledger
from gateway.telegram_channel import TelegramChannel


OWNER_KEY = secrets.token_urlsafe(32)
CONNECTOR = "a" * 64
OTHER_CONNECTOR = "b" * 64
OTHER_PROFILE = "c" * 64
SENDER = "10000000001"
ALTERNATE_SENDER = "10000000002"


class StagingDashboardFixture(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.bindings = root / "gateway.sqlite3"
        self.memory = root / "belocito.sqlite3"
        self.analytics = root / "analytics.sqlite3"
        self.ledger = Ledger(self.bindings)
        self.profile = self.pair(SENDER)
        self.approvals = BeloApprovals(root / "decisions.sqlite3", binding_path=self.bindings, staging=True)
        self.server = self.start(OwnerDashboard(self.bindings, self.memory, self.analytics, "staging"))

    def start(self, dashboard):
        server = create_server(0, owner_secret=OWNER_KEY, belo_approvals=self.approvals, dashboard=dashboard)
        worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(worker.join)
        self.addCleanup(server.shutdown)
        return server

    def pair(self, sender):
        invitation = self.ledger.invite(sender)
        with self.ledger.transaction() as state:
            self.assertTrue(state.redeem(sender, invitation, int(self.ledger.clock())))
            return state.binding["agent_profile"]

    def connect(self, connector):
        with self.ledger.transaction() as state:
            state.bind_connector(connector)

    def call(self, path, data=None, headers=None, server=None):
        request_headers = {"Content-Type": "application/json", **(headers or {})}
        port = (server or self.server).server_port
        with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=4)) as conn:
            conn.request("GET" if data is None else "POST", path,
                         None if data is None else json.dumps(data), request_headers)
            response = conn.getresponse()
            raw = response.read()
            body = json.loads(raw) if response.getheader("Content-Type") == "application/json" else raw
            return response.status, body, dict(response.getheaders())

    def login(self):
        status, session, headers = self.call("/api/login", {"key": OWNER_KEY}, {"Host": "localhost:18080"})
        self.assertEqual(status, 200)
        cookie = headers["Set-Cookie"]
        self.assertTrue(cookie.startswith("bank_local_owner_staging="))
        self.assertIn("HttpOnly; SameSite=Strict", cookie)
        return {"Cookie": cookie.split(";", 1)[0]}, session["csrf"]

    def seed(self, *, extra_movements=()):
        self.connect(CONNECTOR)
        with self.ledger.transaction() as state:
            generation = state.binding["generation"]
        for profile, label in ((self.profile, "Synthetic rent"), (OTHER_PROFILE, "Other account rent")):
            FinancialMemory(profile, "e" * 64, path=self.memory).confirm_obligation(
                {"label": label, "amount": "1200000", "currency": "COP", "due_date": None, "recurrence": "monthly"})
        today = datetime.now(timezone.utc).date()

        def movement(index, day, value, category="shopping", direction="expense"):
            return {"id": f"{index:064x}", "date": day.isoformat(), "amount": str(value), "currency": "USDT",
                    "direction": direction, "category": category}

        current = [movement(1, today, 300), movement(2, today, 2000, "salary", "income")]
        prior = [movement(index, month_start(today, -index + 2), 20 + index) for index in range(3, 6)]
        with patch.dict("os.environ", {"BANK_ENVIRONMENT": "staging"}):
            for profile, connector, history, percent in (
                (self.profile, CONNECTOR, [*current, *prior, *extra_movements], 15),
                (OTHER_PROFILE, CONNECTOR, [movement(4, today, 111)], 70),
                (self.profile, OTHER_CONNECTOR, [movement(5, today, 222)], 90),
            ):
                self.assertTrue(sync_history(self.analytics, profile, connector,
                                            fetch=lambda _, __: {"transactions": history, "next": None}))
                with closing(open_database(self.analytics)) as db, db:
                    session = conversation_session(profile, generation + (connector != CONNECTOR))
                    change_skill(db, profile, connector, session, "d" * 64, "saved", (percent, "en"))


class StagingDashboardTests(StagingDashboardFixture):
    def test_dashboard_requires_owner_key_and_logout_requires_csrf(self):
        unauthorized = self.call("/api/dashboard", headers={"Authorization": "Bearer " + OWNER_KEY})
        self.assertEqual(unauthorized[0], 401)
        self.assertEqual(self.call("/api/login", {"key": "wrong"})[0], 403)
        self.assertEqual(self.call("/api/session", headers={"Host": "external.example"})[0], 403)
        owner, csrf = self.login()
        status, data, headers = self.call("/api/dashboard", headers=owner)
        self.assertEqual((status, data["environment"], data["paired"], data["connected"]), (200, "staging", True, False))
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        self.assertEqual(self.call("/api/logout", {}, owner)[0], 403)
        self.assertEqual(self.call("/api/dashboard", headers=owner)[0], 200)
        status, result, headers = self.call("/api/logout", {}, {**owner, "X-CSRF-Token": csrf})
        self.assertEqual((status, result["status"]), (200, "signed_out"))
        self.assertIn("bank_local_owner_staging=;", headers["Set-Cookie"])
        self.assertIn("Max-Age=0", headers["Set-Cookie"])

    def test_dashboard_returns_only_current_scope_and_detects_relink(self):
        self.seed()
        owner, _ = self.login()
        request = f"/api/dashboard?profile={OTHER_PROFILE}&connector={OTHER_CONNECTOR}"
        status, data, _ = self.call(request, headers=owner)
        self.assertEqual(status, 200)
        self.assertEqual(data["as_of"], data["report_date"])
        self.assertEqual({row["amount"] for row in data["transactions"]}, {"300", "2000"})
        self.assertEqual(data["monthly"][0]["current"], "300")
        self.assertEqual(data["categories"], [{"category": "shopping", "currency": "USDT", "amount": "300"}])
        self.assertEqual(data["daily"][0]["amount"], "300")
        self.assertEqual(data["anomalies"][0]["amount"], "300")
        self.assertEqual(data["skills"], [{"kind": "monthly_spending_increase", "percent": 15}])
        self.assertEqual([row["label"] for row in data["obligations"]], ["Synthetic rent"])
        for secret in (SENDER, self.profile, CONNECTOR, OTHER_PROFILE, OTHER_CONNECTOR, OWNER_KEY):
            self.assertNotIn(secret, json.dumps(data))

        self.connect(OTHER_CONNECTOR)
        _, data, _ = self.call("/api/dashboard", headers=owner)
        self.assertEqual([row["amount"] for row in data["transactions"]], ["222"])
        self.assertEqual(data["skills"][0]["percent"], 90)
        self.connect(CONNECTOR)
        _, data, _ = self.call("/api/dashboard", headers=owner)
        self.assertEqual(data["skills"], [])
        self.ledger.disconnect()
        self.pair(ALTERNATE_SENDER)
        self.connect(CONNECTOR)
        _, data, _ = self.call("/api/dashboard", headers=owner)
        for field in ("transactions", "skills", "obligations", "monthly", "daily", "categories", "anomalies"):
            self.assertEqual(data[field], [])

    def test_dashboard_removes_alerts_from_an_unlinked_telegram_session(self):
        self.seed()
        owner, _ = self.login()
        telegram = TelegramChannel(self.ledger, Mock(), "4040")
        invite = telegram.invite("90001")
        telegram.handle({"id": "telegram:4040:90001:12", "from": "90001", "type": "text",
                         "text": {"body": "/start " + invite}})
        with self.ledger.transaction() as state:
            session = telegram.session(state.binding)
        self.assertIsNotNone(session)
        with patch.dict("os.environ", {"BANK_ENVIRONMENT": "staging"}):
            with closing(open_database(self.analytics)) as db, db:
                change_skill(db, self.profile, CONNECTOR, session, "c" * 64, "saved", (25, "en"))
        _, data, _ = self.call("/api/dashboard", headers=owner)
        self.assertEqual({item["percent"] for item in data["skills"]}, {15, 25})
        telegram.unlink()
        _, data, _ = self.call("/api/dashboard", headers=owner)
        self.assertEqual([item["percent"] for item in data["skills"]], [15])

    def test_historical_month_selects_only_that_period(self):
        self.seed()
        owner, _ = self.login()
        today = datetime.now(timezone.utc).date()
        previous = month_start(today, -1).isoformat()[:7]
        status, data, _ = self.call(f"/api/dashboard?month={previous}", headers=owner)
        self.assertEqual(status, 200)
        self.assertEqual(data["as_of"], today.isoformat())
        self.assertEqual(data["report_date"][:7], previous)
        self.assertEqual(data["report_months"][1], previous)
        self.assertEqual([row["amount"] for row in data["transactions"]], ["23"])
        self.assertEqual(data["monthly"][0]["current"], "23")
        self.assertEqual(data["monthly"][0]["previous"], "24")
        for query in ("month=", "month=1999-02", "month=garbage", f"month={previous}&month={previous}"):
            self.assertEqual(self.call(f"/api/dashboard?{query}", headers=owner)[0], 400)

    def test_account_changed_during_read_fails_closed(self):
        self.seed()
        owner, _ = self.login()

        def switch_after_read(path, profile):
            rows = saved_obligations(path, profile)
            self.connect(OTHER_CONNECTOR)
            return rows

        with patch("banking.dashboard.saved_obligations", side_effect=switch_after_read):
            status, data, _ = self.call("/api/dashboard", headers=owner)
        self.assertEqual(status, 409)
        self.assertNotIn("obligations", data)
        self.assertNotIn("transactions", data)

    def test_staging_host_and_database_cannot_cross_into_production(self):
        self.seed()
        production = self.start(OwnerDashboard(self.bindings, self.memory, self.analytics, "production"))
        self.assertEqual(self.call("/health", headers={"Host": "localhost:18080"}, server=production)[0], 403)
        staging_owner, _ = self.login()
        self.assertEqual(self.call("/api/dashboard", headers=staging_owner, server=production)[0], 401)
        renamed = {"Cookie": staging_owner["Cookie"].replace("bank_local_owner_staging", "bank_local_owner", 1)}
        self.assertEqual(self.call("/api/dashboard", headers=renamed, server=production)[0], 401)
        with closing(sqlite3.connect(self.analytics)) as db, db:
            db.execute("UPDATE environment SET source='production' WHERE id=1")
        status, data, _ = self.call("/api/dashboard", headers=staging_owner)
        self.assertEqual(status, 503)
        self.assertNotIn("transactions", data)
