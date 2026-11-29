import re
import sqlite3
from calendar import monthrange
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Optional

from gateway.analytics import CATEGORY_LABELS, STAGING_HISTORY_MONTHS, dashboard_snapshot, month_start
from gateway.channel import conversation_session
from gateway.telegram_channel import TelegramChannel

from .owner import RequestError


SCOPE = re.compile(r"[a-f0-9]{64}")
DEFAULT_MEMORY = Path("/memory/belocito.sqlite3")
DEFAULT_ANALYTICS = Path("/analytics/analytics.sqlite3")
REPORT_MONTHS = 7


@dataclass(frozen=True, repr=False)
class DashboardBinding:
    profile: str
    generation: int
    connector: Optional[str]
    sessions: tuple[str, ...]


def read_only(path):
    db = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
    db.row_factory = sqlite3.Row
    return closing(db)


def owner_binding(path):
    if not path.exists():
        return None
    with read_only(path) as db:
        row = db.execute("""SELECT sender,agent_profile,generation,belo_connector,telegram_owner,telegram_user,
                            telegram_bot,telegram_link_message,telegram_epoch FROM binding
                            WHERE singleton=1 AND sender IS NOT NULL""").fetchone()
    if row is None or not SCOPE.fullmatch(row["agent_profile"] or ""):
        return None
    profile, generation, connector = (row[key] for key in ("agent_profile", "generation", "belo_connector"))
    sessions = [conversation_session(profile, generation)]
    telegram = TelegramChannel.paired_session(dict(row), row["telegram_bot"])
    if telegram:
        sessions.append(telegram)
    return DashboardBinding(profile, generation, connector if SCOPE.fullmatch(connector or "") else None, tuple(sessions))


def saved_obligations(path, profile):
    if not path.exists():
        return []
    with read_only(path) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='obligations'").fetchone():
            return []
        rows = db.execute("SELECT label, amount, currency, due_date, recurrence FROM obligations WHERE profile=? "
                          "ORDER BY due_date IS NULL, due_date, label, id", (profile,))
        return [dict(row) for row in rows]


def report_month(period, today, *, environment="production"):
    limit = STAGING_HISTORY_MONTHS + 1 if environment == "staging" else REPORT_MONTHS
    months = [month_start(today, -offset).isoformat()[:7] for offset in range(limit)]
    if period is None or period == months[0]:
        return today, months
    if period not in months:
        raise RequestError(400, "Choose a month in the available report window.")
    year, month = map(int, period.split("-"))
    return date(year, month, monthrange(year, month)[1]), months


class OwnerDashboard:
    def __init__(self, bindings, memory=DEFAULT_MEMORY, analytics=DEFAULT_ANALYTICS, environment="production"):
        self.bindings = Path(bindings)
        self.memory = Path(memory)
        self.analytics = Path(analytics)
        self.environment = environment

    def get(self, period=None):
        try:
            return self.snapshot(period)
        except (sqlite3.Error, ValueError) as error:
            raise RequestError(503, "Account overview is temporarily unavailable. Try refreshing.") from error

    def snapshot(self, period=None):
        today = datetime.now(timezone.utc).date()
        report_day, months = report_month(period, today, environment=self.environment)
        selected = report_day.isoformat()[:7]
        account = owner_binding(self.bindings)
        data = {"environment": self.environment, "paired": account is not None,
                "connected": bool(account and account.connector), "as_of": None, "report_date": report_day.isoformat(),
                "report_months": months, "has_coverage": False, "has_comparison": False,
                "transactions": [],
                "monthly": [], "categories": [], "daily": [], "anomalies": [], "skills": [], "obligations": [],
                "category_labels": CATEGORY_LABELS}
        if account is not None:
            data["obligations"] = saved_obligations(self.memory, account.profile)
            if account.connector:
                analytics = dashboard_snapshot(self.analytics, account.profile, account.connector, report_day,
                                               expected_source=self.environment, active_sessions=account.sessions)
                if analytics.get("source") == self.environment:
                    data["as_of"] = analytics["as_of"]
                    data["has_coverage"] = selected in analytics["months"]
                    if data["has_coverage"]:
                        for field in ("monthly", "categories", "daily", "anomalies"):
                            data[field] = analytics[field]
                        data["transactions"] = [row for row in analytics["transactions"] if row["date"][:7] == selected]
                        data["has_comparison"] = analytics["previous_period"] in analytics["months"]
                    data["skills"] = [{key: item[key] for key in ("kind", "percent", "currency", "amount")
                                       if item.get(key) is not None} for item in analytics["skills"]]
        if owner_binding(self.bindings) != account:
            raise RequestError(409, "The linked account changed. Refresh to load the current account.")
        return data
