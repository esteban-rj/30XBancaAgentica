import hashlib
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from threading import Barrier, Event
from unittest.mock import Mock, patch

from banking import belo_broker
from banking.income import HISTORY, analytics_page
from gateway import analytics
from gateway.analytics_worker import run_once
from gateway.belocito_memory import FinancialMemory, allowed_memory_writes
from gateway.channel import Channel
from gateway.clients import BelocitoClient
from gateway.hermes_intent_service import income_notification
from gateway.notifications import poll_income
from gateway.store import Ledger
from gateway.telegram_channel import TelegramChannel


PROFILE = "a" * 64
BINDING = "b" * 64
SESSION = "c" * 64
NOW = datetime(2026, 11, 29, 12, tzinfo=timezone.utc)
INSTRUCTION = "Belocito quiero que desde ahora me avises si estoy usando 15% más dinero en comparación al mes anterior"


def record(day, amount, currency="USD", category="food", direction="expense"):
    identity = "|".join((day, amount, currency, category, direction))
    return {"id": hashlib.sha256(identity.encode()).hexdigest(), "date": day, "currency": currency,
            "amount": amount, "direction": direction, "category": category}


class AnalyticsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / "analytics.sqlite3"
        variables = {"BANK_ENVIRONMENT": "staging", "ANALYTICS_DB": str(self.path),
                     "BELOCITO_DB": str(self.root / "memory.sqlite3")}
        patcher = patch.dict(os.environ, variables)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.rows = [record("2026-10-02", "9"), record("2026-10-03", "10"), record("2026-10-04", "11"),
                     record("2026-11-02", "35"), record("2026-11-03", "200", direction="income", category="salary"),
                     record("2026-10-04", "10", "COP"), record("2026-11-03", "9", "COP")]

    def sync(self, rows=None, **opts):
        rows = self.rows if rows is None else rows
        return analytics.sync_history(self.path, PROFILE, BINDING, fetch=lambda *_: {"transactions": rows, "next": None},
                                      now=NOW, **opts)

    def memory(self, text="", turn="1", *, profile=PROFILE, binding=BINDING, session=SESSION):
        memory = FinancialMemory(profile, turn * 64, allowed_writes=allowed_memory_writes(text))
        memory.bind_analytics(binding, session)
        return memory

    def snapshot(self, profile=PROFILE, binding=BINDING):
        return analytics.dashboard_snapshot(self.path, profile, binding, NOW.date())

    def test_seeded_staging_provider_populates_history_anomalies_and_dashboard(self):
        from banking.staging_ledger import StagingLedger, binding_for
        from banking.staging_provider import StagingProvider

        provider = StagingProvider(StagingLedger(self.root / "provider.sqlite3", clock=lambda: NOW.timestamp()), "luna")
        binding = binding_for("luna")
        pages = []
        def fetch(account, request):
            self.assertEqual(account, binding)
            pages.append(request["page"])
            return provider.agent(request)
        self.assertTrue(analytics.sync_history(self.path, PROFILE, binding, now=NOW, fetch=fetch, page_budget=12))
        self.assertGreater(len(pages), 1)
        view = self.snapshot(binding=binding)
        self.assertTrue(any(row["category"] == "shopping" for row in view["anomalies"]))
        self.assertTrue(any(row.get("merchant") == "Netflix" and row["currency"] == "COP"
                            for row in view["transactions"]))
        self.assertEqual(len(view["months"]), 13)
        weekly = analytics.weekly_spending_snapshot(self.path, PROFILE, binding, now=NOW)
        self.assertEqual(weekly["as_of"], "2026-11-29T07:00:00-05:00")
        self.assertTrue(any(row["currency"] == "USDT" and row["current"] != "0" and row["previous"] != "0"
                            for row in weekly["weekly"]))
        self.add_monthly_rule(binding=binding)
        self.assertEqual(self.memory(binding=binding).call("list_spending_alerts", {})["skills"][0]["percent"], 15)
        notice = analytics.spending_notice(self.path, PROFILE, binding, SESSION, "9" * 64, today=NOW.date())
        self.assertIn("15%", notice)
        self.assertIn("USDT", notice)

    def test_monthly_subscription_comparison_uses_posted_merchants_from_both_periods(self):
        from banking.staging_ledger import StagingLedger, binding_for
        from banking.staging_provider import StagingProvider

        binding = binding_for("luna")
        provider = StagingProvider(StagingLedger(self.root / "wallet.sqlite3", lambda: NOW.timestamp()), "luna")
        self.assertTrue(analytics.sync_history(self.path, PROFILE, binding, now=NOW, page_budget=12,
                                               fetch=lambda _, request: provider.agent(request)))
        june = analytics.dashboard_snapshot(self.path, PROFILE, binding, NOW.date(), month="2026-06",
                                            spending_category="subscriptions")
        self.assertTrue(june["category_available"])
        self.assertEqual((june["period"], june["previous_period"]), ("2026-06", "2026-05"))
        self.assertEqual(june["monthly"], [{"currency": "COP", "current": "107500", "previous": "104500",
                                           "change_percent": "2.87"}])
        expected = {"Disney+": "24900", "Netflix": "30900", "Rappi Pro": "19900", "Spotify": "16900",
                    "Uber One": "14900"}
        self.assertEqual({row["category"]: row["amount"] for row in june["categories"]}, expected)
        self.assertEqual({row["merchant"] for row in june["transactions"]}, set(expected))
        partial = analytics.dashboard_snapshot(self.path, PROFILE, binding, date(2026, 11, 8),
                                               spending_category="subscriptions")
        self.assertEqual(partial["monthly"][0]["current"], "50800")
        self.assertEqual(partial["monthly"][0]["previous"], "107500")
        self.assertEqual({row["category"] for row in partial["categories"]}, {"Netflix", "Rappi Pro"})

    def test_exact_category_excludes_income_and_subscriptions_require_scoped_classification(self):
        rows = [*self.rows, record("2026-11-04", "999", category="food", direction="income"),
                record("2026-11-05", "987", category="leisure")]
        self.sync(rows)
        view = analytics.dashboard_snapshot(self.path, PROFILE, BINDING, NOW.date(), spending_category="food")
        self.assertTrue(view["category_available"])
        self.assertEqual({row["category"] for row in view["transactions"]}, {"food"})
        self.assertEqual({row["direction"] for row in view["transactions"]}, {"expense"})
        self.assertEqual({row["currency"]: row["current"] for row in view["monthly"]}, {"USD": "35", "COP": "9"})
        self.assertNotIn("category_available", self.snapshot())
        with self.assertRaises(ValueError):
            analytics.dashboard_snapshot(self.path, PROFILE, BINDING, NOW.date(), spending_category="bogus")
        foreign = {**record("2026-11-04", "30", category="leisure"), "merchant": "Netflix"}
        analytics.sync_history(self.path, SESSION, BINDING, now=NOW,
                               fetch=lambda *_: {"transactions": [foreign], "next": None})
        for source in ("staging", "production"):
            with patch.dict(os.environ, {"BANK_ENVIRONMENT": source}):
                path = self.path if source == "staging" else self.root / "production.sqlite3"
                if source == "production":
                    analytics.sync_history(path, PROFILE, BINDING, now=NOW,
                                           fetch=lambda *_: {"transactions": rows, "next": None})
                view = analytics.dashboard_snapshot(path, PROFILE, BINDING, NOW.date(), spending_category="subscriptions")
                self.assertFalse(view["category_available"])
                self.assertEqual((view["transactions"], view["monthly"], view["categories"]), ([], [], []))

    def test_movement_projection_uses_authorized_read_and_minimizes_history(self):
        payload = {"data": [], "pagination": {"currentPage": 1, "nextPage": None}}
        row = {"id": "f03103d8-f742-4980-b92c-448995a083b6", "createdAt": "2026-11-27T13:00:00Z",
               "type": "transfer", "status": "success", "currency": "USDT", "amount": "4.000",
               "address": "private-value"}
        payload["data"] = [row, {**row, "type": "deposit", "status": "pending"}]
        query = {"op": "analytics_page", "from": "2026-11-01T00:00:00Z", "to": NOW.isoformat(), "page": 1}
        with patch("banking.belo.call_advertised", return_value=payload) as provider:
            result = analytics_page("test-only", query)
            self.assertEqual(provider.call_args.args[1], HISTORY)
            self.assertEqual(provider.call_args.kwargs, {"mode": "read"})
            self.assertEqual(len(result["transactions"]), 1)
            self.assertEqual(result["transactions"][0]["direction"], "other")
            self.assertNotIn("private-value", str(result))
            self.assertNotIn(row["id"], str(result))
            grant = Mock(available={HISTORY: "read"}, token="test-only")
            self.assertEqual(belo_broker.ExpandedBelo.agent_request(grant, query), result)
            grant.available = {}
            with self.assertRaises(ValueError):
                belo_broker.ExpandedBelo.agent_request(grant, query)
            self.assertEqual(provider.call_count, 2)

    def test_paginated_history_commits_atomically_and_resumes_after_restart(self):
        calls = []
        def page(_, req):
            calls.append(req)
            return {"transactions": self.rows[:3], "next": 2} if req["page"] == 1 else {
                "transactions": self.rows[3:], "next": None}

        self.assertFalse(analytics.sync_history(self.path, PROFILE, BINDING, now=NOW, fetch=page))
        self.assertIsNone(self.snapshot()["as_of"])
        with self.assertRaises(OSError):
            analytics.sync_history(self.path, PROFILE, BINDING, now=NOW, fetch=Mock(side_effect=OSError()))
        self.assertTrue(analytics.sync_history(self.path, PROFILE, BINDING, now=NOW, fetch=page))
        self.assertTrue(analytics.sync_history(self.path, PROFILE, BINDING, now=NOW, fetch=page))
        self.assertEqual([req["page"] for req in calls], [1, 2])
        self.assertEqual(calls[0]["from"], "2025-11-01T00:00:00+00:00")
        snapshot = self.snapshot()
        self.assertEqual(snapshot["monthly"], [
            {"currency": "COP", "current": "9", "previous": "10", "change_percent": "-10"},
            {"currency": "USD", "current": "35", "previous": "30", "change_percent": "16.67"}])
        self.assertEqual(len(snapshot["anomalies"]), 1)
        self.assertEqual(snapshot["anomalies"][0]["standard_deviation"], "0.8165")
        self.assertEqual(snapshot["anomalies"][0]["mean"], "10")
        self.assertEqual(len(snapshot["daily"]), 2)
        self.assertEqual(len(snapshot["categories"]), 2)
        self.assertEqual(len(snapshot["transactions"]), 7)
        for profile, binding in ((PROFILE, SESSION), (SESSION, BINDING)):
            self.assertIsNone(self.snapshot(profile, binding)["as_of"])
        with patch.dict(os.environ, {"BANK_ENVIRONMENT": "production"}), self.assertRaises(ValueError):
            self.snapshot()

    def test_existing_stage_snapshot_backfills_a_full_year_once_and_preserves_named_charges(self):
        self.sync()
        with closing(analytics.open_database(self.path)) as db, db:
            db.execute("UPDATE imports SET first_day='2026-05-01'")
            db.execute("ALTER TABLE imports DROP COLUMN history_version")
            db.execute("ALTER TABLE movements DROP COLUMN merchant")
            db.execute("ALTER TABLE incoming DROP COLUMN merchant")
            db.execute("PRAGMA user_version=1")
        charge = {**record("2025-11-14", "29900", "COP", "leisure"), "merchant": "Netflix"}
        fetch = Mock(return_value={"transactions": [charge], "next": None})
        self.assertTrue(analytics.sync_history(self.path, PROFILE, BINDING, now=NOW, fetch=fetch))
        self.assertTrue(analytics.sync_history(self.path, PROFILE, BINDING, now=NOW, fetch=fetch))
        fetch.assert_called_once()
        self.assertEqual(fetch.call_args.args[1]["from"][:10], "2025-11-01")
        report = analytics.dashboard_snapshot(self.path, PROFILE, BINDING, NOW.date(), month="2025-11")
        self.assertEqual(report["transactions"][0]["merchant"], "Netflix")
        self.assertEqual(report["transactions"][0]["amount"], "29900")
        self.assertIn("2026-11", self.snapshot()["months"])
        self.assertEqual(len(self.snapshot()["transactions"]), len(self.rows) + 1)

    def test_daily_overlap_imports_duplicate_rows_once_and_preserves_exact_amounts(self):
        self.sync()
        recent = record("2026-11-30", "0.000000000000000001")
        fetch = Mock(return_value={"transactions": [recent, recent], "next": None})
        analytics.sync_history(self.path, PROFILE, BINDING, now=NOW + timedelta(days=1), fetch=fetch)
        self.assertEqual(fetch.call_args.args[1]["from"][:10], "2025-11-01")
        next_day = analytics.dashboard_snapshot(self.path, PROFILE, BINDING, (NOW + timedelta(days=1)).date())
        self.assertEqual(len(next_day["transactions"]), 8)
        self.assertEqual(next_day["monthly"][1]["current"], "35.000000000000000001")
        analytics.sync_history(self.path, PROFILE, BINDING, now=NOW + timedelta(days=2), fetch=fetch)
        self.assertEqual(fetch.call_args.args[1]["from"][:10], "2026-11-28")

    def test_staging_can_refresh_after_a_new_posting_and_production_waits_for_next_day(self):
        self.sync()
        new = record(NOW.date().isoformat(), "2")
        fetch = Mock(return_value={"transactions": [new], "next": None})
        with patch.dict(os.environ, {"STAGING_ANALYTICS_REFRESH_SECONDS": "3"}):
            analytics.sync_history(self.path, PROFILE, BINDING, now=NOW + timedelta(seconds=2), fetch=fetch)
            fetch.assert_not_called()
            analytics.sync_history(self.path, PROFILE, BINDING, now=NOW + timedelta(seconds=3), fetch=fetch)
            fetch.assert_called_once()
            self.assertEqual(len(self.snapshot()["transactions"]), len(self.rows) + 1)
            with patch.dict(os.environ, {"BANK_ENVIRONMENT": "production"}):
                live_path = self.root / "production.sqlite3"
                analytics.sync_history(live_path, PROFILE, BINDING, now=NOW, fetch=fetch)
                fetch.reset_mock()
                analytics.sync_history(live_path, PROFILE, BINDING, now=NOW + timedelta(hours=1), fetch=fetch)
                fetch.assert_not_called()

    def test_weekly_spending_uses_the_same_elapsed_bogota_week_and_only_completed_imports(self):
        now = datetime(2026, 11, 25, 18, tzinfo=timezone.utc)

        def movement_at(timestamp, amount, currency="USD", direction="expense"):
            return {**record(timestamp[:10], amount, currency, direction=direction), "occurred_at": timestamp}

        previous = [movement_at("2026-11-16T04:59:59Z", "900"), movement_at("2026-11-16T05:00:00Z", "100"),
                    movement_at("2026-11-18T18:00:01Z", "800"), movement_at("2026-11-18T17:00:00Z", "1000", direction="income")]
        current = [movement_at("2026-11-23T04:59:59Z", "700"), movement_at("2026-11-23T05:00:00Z", "80"),
                   movement_at("2026-11-24T12:00:00Z", "20", "COP")]

        def fetch(_, request):
            return {"transactions": previous, "next": 2} if request["page"] == 1 else {"transactions": current, "next": None}

        def report(profile=PROFILE, binding=BINDING, at=now):
            return analytics.weekly_spending_snapshot(self.path, profile, binding, now=at)

        empty = {"as_of": None, "weekly": []}
        self.assertFalse(analytics.sync_history(self.path, PROFILE, BINDING, now=now, fetch=fetch))
        self.assertEqual(report(), empty)
        self.assertTrue(analytics.sync_history(self.path, PROFILE, BINDING, now=now, fetch=fetch))
        self.assertEqual(report(), {"as_of": "2026-11-25T13:00:00-05:00", "weekly": [
            {"currency": "COP", "current": "20", "previous": "0"}, {"currency": "USD", "current": "80", "previous": "100"}]})
        self.assertEqual(report(profile=SESSION), empty)
        self.assertEqual(report(binding=SESSION), empty)
        self.assertEqual(report(at=now + timedelta(days=1)), empty)
        with patch.dict(os.environ, {"BANK_ENVIRONMENT": "production"}):
            self.assertEqual(report(), empty)
            self.assertNotIn("weekly_spending", {tool["name"] for tool in self.memory().tools()})
        expected = report()
        with patch.object(analytics, "weekly_spending_snapshot", return_value=expected) as snapshot:
            memory = self.memory()
            self.assertEqual(memory.call("weekly_spending", {"language": "es", "currency": "USD"}), expected)
            for invalid in ({"language": "xx"}, {"language": "es", "details": "true"}, {"language": "es", "currency": "usdc"}):
                with self.assertRaises(ValueError):
                    memory.call("weekly_spending", invalid)
            snapshot.assert_called_once_with(self.path, PROFILE, BINDING, include_expenses=False)

        scoped = analytics.weekly_spending_snapshot(self.path, PROFILE, BINDING, now=now, include_expenses=True)
        with patch.object(analytics, "weekly_spending_snapshot", return_value=scoped) as snapshot, patch(
            "gateway.spending_usd.historical_rates", return_value={"COP": {"2026-11-24": Decimal("4")}},
        ):
            converted = self.memory().call("weekly_spending", {"language": "es"})
            self.assertEqual(converted["usd"]["monthly"], [
                {"currency": "USD", "current": "85.00", "previous": "100.00", "change_percent": "-15.00"},
            ])
            self.assertNotIn("current_expenses", converted)
            snapshot.assert_called_once_with(self.path, PROFILE, BINDING, include_expenses=True)

    def test_conflicting_provider_id_never_replaces_an_imported_amount(self):
        for day in (1, 2):
            first = record(NOW.date().isoformat(), "52")
            if day == 1:
                self.sync([first])
            conflict = {**first, "amount": "49"}
            with self.assertRaisesRegex(ValueError, "Conflicting settled"):
                analytics.sync_history(self.path, PROFILE, BINDING, now=NOW + timedelta(days=day),
                                       fetch=lambda *_: {"transactions": [first, conflict], "next": None})
            self.assertEqual(self.snapshot()["transactions"][0]["amount"], "52")
        self.add_monthly_rule()
        inactive = analytics.dashboard_snapshot(self.path, PROFILE, BINDING, NOW.date(), active_sessions=set())
        self.assertFalse(inactive["skills"])
        active = analytics.dashboard_snapshot(self.path, PROFILE, BINDING, NOW.date(), active_sessions={SESSION})
        self.assertEqual(len(active["skills"]), 1)

    def test_invalid_page_leaves_last_complete_report_available(self):
        self.sync()
        malformed = [record("2026-11-30", "12"), {**record("2026-11-30", "1"), "category": ["bad"]}]
        with self.assertRaises(ValueError):
            analytics.sync_history(self.path, PROFILE, BINDING, now=NOW + timedelta(days=1),
                                   fetch=lambda *_: {"transactions": malformed, "next": None})
        self.assertEqual(self.snapshot()["as_of"], NOW.date().isoformat())
        self.assertEqual(len(self.snapshot()["transactions"]), 7)

    def test_concurrent_page_claims_apply_once(self):
        barrier = Barrier(2)
        def page(*_):
            barrier.wait(timeout=3)
            return {"transactions": self.rows, "next": None}
        with ThreadPoolExecutor(2) as executor:
            tasks = [executor.submit(analytics.sync_history, self.path, PROFILE, BINDING, now=NOW, fetch=page)
                     for _ in range(2)]
            for task in tasks:
                task.result(5)
        self.assertEqual(len(self.snapshot()["transactions"]), len(self.rows))

    def add_monthly_rule(self, *, binding=BINDING, session=SESSION):
        draft = self.memory(INSTRUCTION, binding=binding, session=session)
        draft.call("prepare_personal_alert", {"kind": analytics.KIND, "percent": 15, "language": "es"})
        return self.memory(turn="2", binding=binding, session=session).decide_alert(draft.turn, "accept")

    def test_rule_review_user_scope_restart_delivery_and_cancellation(self):
        self.sync()
        memory = self.memory(INSTRUCTION)
        terms = {"kind": analytics.KIND, "percent": 15, "language": "es"}
        review = memory.call("prepare_personal_alert", terms)
        self.assertIn("15%", review["display"])
        self.assertEqual(review, memory.call("prepare_personal_alert", terms))
        self.assertIsNone(memory.decide_alert(memory.turn, "accept"))
        self.assertIsNone(self.memory(session=PROFILE).pending_alert())
        self.assertIsNone(self.memory(turn="2", profile=SESSION).decide_alert(memory.turn, "accept"))
        self.assertFalse(self.snapshot()["skills"])
        restarted = self.memory(turn="2")
        self.assertEqual(restarted.pending_alert()["display"], review["display"])
        self.assertEqual(restarted.decide_alert(memory.turn, "clarify"), review["display"])
        answer = restarted.decide_alert(memory.turn, "accept")
        self.assertEqual(answer, self.memory(turn="2").alert_receipt())
        self.assertIsNone(restarted.pending_alert())
        rule = self.memory().call("list_spending_alerts", {})["skills"][0]
        self.assertEqual(rule["percent"], 15)
        self.assertFalse(self.memory(profile=SESSION).call("list_spending_alerts", {})["skills"])
        def notice(session, turn, delivered=False):
            return analytics.spending_notice(self.path, PROFILE, BINDING, session, turn * 64,
                                             delivered=delivered, today=NOW.date())
        self.assertIsNone(notice(PROFILE, "3"))
        first = notice(SESSION, "3")
        self.assertIn("USD", first)
        self.assertIn("15%", first)
        self.assertEqual(notice(SESSION, "3"), first)
        self.assertTrue(notice(SESSION, "3", True))
        self.assertIsNone(notice(SESSION, "3"))
        self.assertIsNone(notice(SESSION, "4"))
        cancel = self.memory(turn="5")
        cancel.call("prepare_alert_cancellation", {"id": rule["id"], "language": "es"})
        self.assertIn(rule["id"], self.memory(turn="6").decide_alert(cancel.turn, "accept"))
        self.assertFalse(self.snapshot()["skills"])
        self.memory(turn="7").call("prepare_personal_alert", terms)
        self.memory(turn="8").decide_alert("7" * 64, "accept")
        self.memory("forget my memory", turn="9").call("forget_memory", {})
        self.assertFalse(self.snapshot()["skills"])
        self.assertIsNone(self.memory(turn="8").alert_receipt())

    def test_closed_rules_decline_expiry_and_rollback(self):
        self.sync()
        terms = {"kind": analytics.UNUSUAL, "language": "en"}
        for invalid in ({"kind": "run_code"}, {"kind": analytics.KIND, "percent": True},
                        {"kind": analytics.INCOME, "amount": "999"}, {"kind": analytics.UNUSUAL, "percent": 12}):
            with self.assertRaises(ValueError):
                self.memory().call("prepare_personal_alert", {**invalid, "language": "en"})
        for turn, expired in (("1", 900), ("3", 2800)):
            with patch("gateway.analytics.time.time", return_value=1000):
                self.memory(turn=turn).call("prepare_personal_alert", terms)
            with patch("gateway.analytics.time.time", return_value=expired):
                self.assertIsNone(self.memory(turn="2").decide_alert(turn * 64, "accept"))
            with self.assertRaises(ValueError):
                self.memory(turn=turn).call("prepare_personal_alert", terms)
        self.memory(turn="4").call("prepare_personal_alert", terms)
        self.assertIn("discarded", self.memory(turn="5").decide_alert("4" * 64, "decline"))
        self.assertFalse(self.snapshot()["skills"])

    def test_new_movement_conditions_ignore_preconsent_wrong_currency_and_exact_threshold(self):
        self.sync()
        income = {"kind": analytics.INCOME, "amount": "500", "currency": "COP", "language": "en"}
        outlier = {"kind": analytics.UNUSUAL, "currency": "USD", "language": "en"}
        with patch("gateway.analytics.utc_timestamp", return_value=NOW.isoformat(timespec="microseconds")):
            for create, confirm, terms in (("1", "2", income), ("3", "4", outlier)):
                memory = self.memory(turn=create)
                self.assertIn(terms["currency"], memory.call("prepare_personal_alert", terms)["display"])
                self.memory(turn=confirm).decide_alert(memory.turn, "accept")
        def event(amount, unit, category, direction, offset):
            timestamp = NOW + timedelta(minutes=offset)
            return {**record(timestamp.date().isoformat(), amount, unit, category, direction),
                    "occurred_at": timestamp.isoformat()}
        records = [event("1000", "COP", "salary", "income", -10), event("501", "USD", "salary", "income", 1),
                   event("500", "COP", "salary", "income", 1), event("502", "COP", "salary", "income", 2),
                   event("20", "USD", "food", "expense", 3)]
        with patch.dict(os.environ, {"STAGING_ANALYTICS_REFRESH_SECONDS": "2"}):
            analytics.sync_history(self.path, PROFILE, BINDING, now=NOW + timedelta(minutes=5),
                                   fetch=lambda *_: {"transactions": records, "next": None})
        messages = []
        for turn in ("5", "6"):
            notice = analytics.spending_notice(self.path, PROFILE, BINDING, SESSION, turn * 64, today=NOW.date())
            messages.append(notice)
            self.assertTrue(analytics.spending_notice(self.path, PROFILE, BINDING, SESSION, turn * 64,
                                                      today=NOW.date(), delivered=True))
        self.assertTrue(any("502 COP" in message for message in messages))
        self.assertTrue(any("20 USD" in message and "10 USD" in message for message in messages))
        self.assertIsNone(analytics.spending_notice(self.path, PROFILE, BINDING, SESSION, "7" * 64, today=NOW.date()))
        item = next(rule for rule in self.snapshot()["skills"] if rule["kind"] == analytics.INCOME)
        self.memory(turn="8").call("prepare_alert_cancellation", {"id": item["id"], "language": "en"})
        self.memory(turn="9").decide_alert("8" * 64, "accept")
        self.assertEqual([r["kind"] for r in self.snapshot()["skills"]], [analytics.UNUSUAL])

    @patch("gateway.analytics.datetime", wraps=datetime)
    def test_historical_months_are_scoped_validated_and_report_previous_period(self, clock):
        clock.now.return_value = NOW
        self.sync()
        memory = self.memory()
        prior = memory.call("monthly_spending", {"month": "2026-10", "language": "en"})
        self.assertEqual((prior["period"], prior["previous_period"]), ("2026-10", "2026-09"))
        self.assertEqual(prior["monthly"][1]["current"], "30")
        self.assertEqual(memory.call("spending_anomalies", {"month": "2026-10"})["anomalies"], [])
        for invalid in ("2026-10-04", "2026-13", "2026-1", "2025-01", "3026-10", None):
            with self.assertRaises(ValueError):
                memory.call("monthly_spending", {"month": invalid})

    def test_waiting_for_provider_does_not_block_alert_review(self):
        ready, release = Event(), Event()
        def blocked(*_):
            ready.set()
            if not release.wait(timeout=3):
                raise TimeoutError()
            return {"transactions": [], "next": None}
        with ThreadPoolExecutor(1) as executor:
            work = executor.submit(analytics.sync_history, self.path, PROFILE, BINDING, now=NOW, fetch=blocked)
            try:
                self.assertTrue(ready.wait(2))
                self.add_monthly_rule()
            finally:
                release.set()
            self.assertTrue(work.result(2))
        self.assertTrue(self.snapshot()["skills"])

    def test_alert_delivery_over_paired_telegram_even_with_closed_whatsapp_window(self):
        now = datetime.now(timezone.utc).replace(hour=8, minute=0, second=0, microsecond=0)
        old = analytics.month_start(now, -1).isoformat()
        new = analytics.month_start(now).isoformat()
        ledger = Ledger(self.root / "gateway.sqlite3")
        with ledger.transaction() as state:
            state.binding.update(sender="111111", agent_profile=PROFILE, belo_connector=BINDING,
                                 telegram_bot="12345", telegram_user="12346", telegram_link_message=1,
                                 telegram_epoch=SESSION)
        with patch("gateway.analytics_worker.sync_history", wraps=analytics.sync_history) as job:
            job.side_effect = lambda path, profile, binding, **opts: analytics.sync_history(
                path, profile, binding, **opts, now=now, fetch=lambda *_: {"transactions": [record(old, "10"), record(new, "12")],
                                                                  "next": None})
            self.assertTrue(run_once(ledger.path, self.path))
            self.assertEqual(job.call_args.args, (self.path, PROFILE, BINDING))
        agent = Mock(spec=BelocitoClient)
        def deliver(profile, binding, session, turn, *, delivered=False):
            return income_notification(profile, session, binding, turn, "delivered" if delivered else "poll").get("notice")
        agent.income_notification.side_effect = deliver
        transport = Mock()
        transport.send.return_value = True
        channel = TelegramChannel(ledger, transport, "12345", agent=agent)
        with ledger.transaction() as state:
            state.binding["telegram_owner"] = channel.owner_scope(state.binding)
            session = channel.session(state.binding)
        self.add_monthly_rule(session=session)
        poll_income(Channel(ledger, transport, agent=agent))
        transport.send.assert_not_called()
        poll_income(channel, telegram=True)
        self.assertIn("15%", transport.send.call_args.args[1])
        self.assertEqual(transport.send.call_args.args[0], "12346")
        with ledger.transaction() as state:
            state.binding.pop("telegram_next_income_poll", None)
        poll_income(channel, telegram=True)
        transport.send.assert_called_once()
        created = self.memory(turn="3", session=session)
        created.call("prepare_personal_alert", {"kind": analytics.INCOME, "amount": "500", "currency": "COP", "language": "es"})
        with patch("gateway.analytics.utc_timestamp", return_value=(now + timedelta(hours=1)).isoformat(timespec="microseconds")):
            self.memory(turn="4", session=session).decide_alert(created.turn, "accept")
        posted = now + timedelta(hours=2)
        funds = {**record(posted.date().isoformat(), "600", "COP", "salary", "income"), "occurred_at": posted.isoformat()}
        with patch.dict(os.environ, {"STAGING_ANALYTICS_REFRESH_SECONDS": "1"}):
            analytics.sync_history(self.path, PROFILE, BINDING, now=posted + timedelta(seconds=2),
                                   fetch=lambda *_: {"transactions": [funds], "next": None})
        for _ in range(2):
            with ledger.transaction() as state:
                state.binding.pop("telegram_next_income_poll", None)
            poll_income(channel, telegram=True)
        self.assertEqual(transport.send.call_count, 2)
        self.assertIn("600 COP", transport.send.call_args.args[1])
        self.assertTrue(agent.income_notification.call_args_list[-2].kwargs["delivered"])
