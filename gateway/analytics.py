import hmac
import json
import os
import re
import secrets
import sqlite3
import time
from collections import defaultdict
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, localcontext
from pathlib import Path

from banking import hermes_mcp
from banking.belo_capabilities import currency, instant, positive, text_value
from banking.recurring_fixture import PLANS


KEY = re.compile(r"[0-9a-f]{64}")
CATEGORY_LABELS = {
    "housing": {"es": "Vivienda", "en": "Housing"},
    "utilities": {"es": "Servicios públicos", "en": "Utilities"},
    "food": {"es": "Alimentación", "en": "Food & groceries"},
    "transport": {"es": "Transporte", "en": "Transport"},
    "leisure": {"es": "Ocio", "en": "Leisure"},
    "shopping": {"es": "Compras", "en": "Shopping"},
    "salary": {"es": "Salario", "en": "Salary"},
    "freelance": {"es": "Trabajo independiente", "en": "Freelance"},
    "deposit": {"es": "Depósito", "en": "Deposit"},
    "transfer": {"es": "Transferencia", "en": "Transfer"},
    "withdrawal": {"es": "Retiro", "en": "Withdrawal"},
    "pix_payout": {"es": "Pago con Pix", "en": "Pix payment"},
    "swap": {"es": "Cambio de moneda", "en": "Currency exchange"},
    "vault": {"es": "Movimiento de alcancía", "en": "Vault movement"},
    "payment": {"es": "Pago", "en": "Payment"},
    "other": {"es": "Otros", "en": "Other"},
}
DIRECTIONS = ("income", "expense", "exchange", "other")
KIND = "monthly_spending_increase"
UNUSUAL = "unusual_spending"
INCOME = "income_above_amount"
MONTH = re.compile(r"[0-9]{4}-(?:0[1-9]|1[0-2])")
BOGOTA = timezone(timedelta(hours=-5))
STAGING_HISTORY_MONTHS = 12
STAGING_HISTORY_VERSION = 1
SUBSCRIPTION_MERCHANTS = tuple(merchant for merchant, plan in PLANS.items() if plan[0] == "subscription")
SCHEMA = """
    CREATE TABLE IF NOT EXISTS environment (id INTEGER PRIMARY KEY CHECK(id=1), source TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS imports (
        scope TEXT PRIMARY KEY, completed TEXT, since TEXT, through TEXT, page INTEGER NOT NULL DEFAULT 1,
        first_day TEXT, history_version INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS movements (
        scope TEXT NOT NULL, id TEXT NOT NULL, date TEXT NOT NULL, currency TEXT NOT NULL,
        amount TEXT NOT NULL, direction TEXT NOT NULL, category TEXT NOT NULL, occurred_at TEXT,
        merchant TEXT, PRIMARY KEY(scope,id)
    );
    CREATE INDEX IF NOT EXISTS dated_movements ON movements(scope,date);
    CREATE TABLE IF NOT EXISTS incoming (
        scope TEXT NOT NULL, id TEXT NOT NULL, date TEXT NOT NULL, currency TEXT NOT NULL,
        amount TEXT NOT NULL, direction TEXT NOT NULL, category TEXT NOT NULL, occurred_at TEXT,
        merchant TEXT, PRIMARY KEY(scope,id)
    );
    CREATE TABLE IF NOT EXISTS rules (
        scope TEXT NOT NULL, profile TEXT NOT NULL, id TEXT NOT NULL, session TEXT NOT NULL, kind TEXT NOT NULL,
        percent INTEGER CHECK(percent BETWEEN 1 AND 100), language TEXT NOT NULL, currency TEXT, amount TEXT,
        started TEXT NOT NULL, PRIMARY KEY(scope,id)
    );
    CREATE TABLE IF NOT EXISTS skill_receipts (
        scope TEXT NOT NULL, turn TEXT NOT NULL, action TEXT NOT NULL, argument TEXT NOT NULL, id TEXT NOT NULL,
        PRIMARY KEY(scope,turn)
    );
    CREATE TABLE IF NOT EXISTS alert_drafts (
        scope TEXT NOT NULL, session TEXT NOT NULL, profile TEXT NOT NULL, turn TEXT NOT NULL,
        action TEXT NOT NULL, terms TEXT NOT NULL, language TEXT NOT NULL, created REAL NOT NULL,
        PRIMARY KEY(scope,session)
    );
    CREATE TABLE IF NOT EXISTS alert_preparations (
        scope TEXT NOT NULL, session TEXT NOT NULL, turn TEXT NOT NULL, PRIMARY KEY(scope,session,turn)
    );
    CREATE TABLE IF NOT EXISTS alert_decisions (
        scope TEXT NOT NULL, session TEXT NOT NULL, profile TEXT NOT NULL, turn TEXT NOT NULL,
        action TEXT NOT NULL, id TEXT, language TEXT NOT NULL, PRIMARY KEY(scope,session,turn)
    );
    CREATE TABLE IF NOT EXISTS notices (
        scope TEXT NOT NULL, skill TEXT NOT NULL, event TEXT NOT NULL, currency TEXT NOT NULL, turn TEXT NOT NULL,
        current TEXT NOT NULL, previous TEXT NOT NULL, delivered INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(scope,skill,event,currency), UNIQUE(scope,turn),
        FOREIGN KEY(scope,skill) REFERENCES rules(scope,id) ON DELETE CASCADE
    );
"""


def database_path(memory_path=None):
    memory = Path(memory_path or os.getenv("BELOCITO_DB", "/data/belocito.sqlite3"))
    return Path(os.getenv("ANALYTICS_DB") or memory.with_name("analytics.sqlite3"))


def environment():
    source = os.getenv("BANK_ENVIRONMENT", "production")
    if source not in ("production", "staging"):
        raise ValueError("Invalid analytics environment.")
    return source


def staging_refresh_seconds():
    if environment() != "staging" or "STAGING_ANALYTICS_REFRESH_SECONDS" not in os.environ:
        return None
    seconds = int(os.environ["STAGING_ANALYTICS_REFRESH_SECONDS"])
    if not 1 <= seconds <= 86400:
        raise ValueError("Invalid staging analytics refresh interval.")
    return seconds


def account_scope(profile, binding):
    if not all(isinstance(key, str) and KEY.fullmatch(key) for key in (profile, binding)):
        raise ValueError("A paired account is required.")
    return hmac.digest(bytes.fromhex(profile), ("analytics:v1:" + binding).encode("ascii"), "sha256").hex()


def open_database(path, *, readonly=False, expected_source=None):
    path = Path(path)
    if readonly:
        db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)
    else:
        fd = os.open(path, os.O_CREAT | os.O_APPEND | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        db = sqlite3.connect(path, timeout=10)
    try:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        if not readonly:
            db.execute("PRAGMA secure_delete=ON")
            db.executescript(SCHEMA)
            with db:
                db.execute("INSERT OR IGNORE INTO environment VALUES(1,?)", (environment(),))
        if db.execute("SELECT source FROM environment WHERE id=1").fetchone()[0] != (expected_source or environment()):
            raise ValueError("Analytics database belongs to another environment.")
        if not readonly and db.execute("PRAGMA user_version").fetchone()[0] < 2:
            with db:
                db.execute("BEGIN IMMEDIATE")
                version = db.execute("PRAGMA user_version").fetchone()[0]
                if version == 0:
                    migrate(db)
                if version < 2:
                    for table, column, kind in (("imports", "history_version", "INTEGER NOT NULL DEFAULT 0"),
                                                ("movements", "merchant", "TEXT"), ("incoming", "merchant", "TEXT")):
                        if column not in {row[1] for row in db.execute(f"PRAGMA table_info({table})")}:
                            db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
                    db.execute("PRAGMA user_version=2")
        return db
    except BaseException:
        db.close()
        raise


def migrate(db):
    needs_backfill = "occurred_at" not in {row[1] for row in db.execute("PRAGMA table_info(movements)")}
    for table, column in (("movements", "occurred_at"), ("incoming", "occurred_at"), ("imports", "first_day")):
        if column not in {row[1] for row in db.execute(f"PRAGMA table_info({table})")}:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")
    db.execute("UPDATE imports SET first_day=date(completed,'start of month','-6 months') WHERE first_day IS NULL")
    if needs_backfill:
        db.execute("DELETE FROM incoming")
        db.execute("""UPDATE imports SET since=first_day||'T00:00:00+00:00',through=completed,page=1
                      WHERE completed IS NOT NULL""")
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='skills'").fetchone():
        db.execute("""INSERT INTO rules(scope,profile,id,session,kind,percent,language,started)
                      SELECT scope,profile,id,session,kind,percent,language,'' FROM skills""")
        db.execute("INSERT INTO notices SELECT * FROM alerts")
        db.execute("DROP TABLE alerts")
        db.execute("DROP TABLE skills")
    db.execute("PRAGMA user_version=1")


def month_start(day, offset=0):
    index = day.year * 12 + day.month - 1 + offset
    return date(index // 12, index % 12 + 1, 1)


def decimal_text(amount):
    value = format(amount, "f")
    return value.rstrip("0").rstrip(".") if "." in value else value


def movement(raw, first, last):
    fields = {"id", "date", "currency", "amount", "direction", "category"}
    optional = {"occurred_at", "merchant"} if environment() == "staging" else {"occurred_at"}
    if type(raw) is not dict or not fields <= raw.keys() <= fields | optional:
        raise ValueError("Invalid transaction fields.")
    if not all(isinstance(value, str) for value in raw.values()):
        raise ValueError("Invalid transaction values.")
    day = date.fromisoformat(raw["date"])
    if (day.isoformat() != raw["date"] or not first.date() <= day <= last.date() or not KEY.fullmatch(raw["id"])
            or raw["direction"] not in DIRECTIONS or raw["category"] not in CATEGORY_LABELS):
        raise ValueError("Invalid transaction.")
    occurred = instant(raw["occurred_at"]) if "occurred_at" in raw else None
    if occurred and (occurred.date() != day or not first <= occurred <= last):
        raise ValueError("Transaction date differs from its timestamp.")
    merchant = text_value(raw["merchant"]) if "merchant" in raw else None
    return (raw["id"], day.isoformat(), currency(raw["currency"]).upper(), decimal_text(Decimal(positive(raw["amount"]))),
            raw["direction"], raw["category"], occurred.isoformat(timespec="microseconds") if occurred else None, merchant)


def stage_rows(db, scope, rows):
    for identifier, *values in rows:
        prior = db.execute("""SELECT date,currency,amount,direction,category,occurred_at,merchant FROM incoming WHERE scope=? AND id=?
                              UNION ALL
                              SELECT date,currency,amount,direction,category,occurred_at,merchant FROM movements WHERE scope=? AND id=?""",
                           (scope, identifier, scope, identifier))
        for old in prior:
            if (list(old[:4]) != values[:4] or old[4] != "other" and values[4] not in (old[4], "other")
                    or old[5] and values[5] and old[5] != values[5]
                    or old[6] and values[6] and old[6] != values[6]):
                raise ValueError("Conflicting settled transaction reference.")
            if values[4] == "other":
                values[4] = old[4]
            values[5] = values[5] or old[5]
            values[6] = values[6] or old[6]
        db.execute("INSERT OR REPLACE INTO incoming VALUES(?,?,?,?,?,?,?,?,?)", (scope, identifier, *values))


def history_rpc(binding, request):
    return hermes_mcp.rpc_request(binding, hermes_mcp.GRANT_DIRECTORY, request)


def sync_history(path, profile, binding, *, now=None, fetch=history_rpc, page_budget=1):
    scope = account_scope(profile, binding)
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    staging = environment() == "staging"
    window = month_start(now, -STAGING_HISTORY_MONTHS if staging else -6)
    with closing(open_database(path)) as db:
        for _ in range(page_budget):
            with db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("INSERT OR IGNORE INTO imports(scope) VALUES(?)", (scope,))
                state = db.execute("SELECT * FROM imports WHERE scope=?", (scope,)).fetchone()
                if state["through"] is None:
                    backfill = staging and state["history_version"] < STAGING_HISTORY_VERSION
                    if not backfill and state["completed"] and state["completed"][:10] >= now.date().isoformat():
                        refresh = staging_refresh_seconds()
                        if refresh is None or (now - datetime.fromisoformat(state["completed"])).total_seconds() < refresh:
                            return True
                    earliest = window
                    if state["completed"] and not backfill:
                        completed_day = date.fromisoformat(state["completed"][:10])
                        overlap = completed_day - timedelta(days=2)
                        earliest = (min(earliest, overlap) if completed_day.isocalendar()[:2] != now.date().isocalendar()[:2]
                                    else overlap)
                    start = datetime.combine(earliest, datetime.min.time(), timezone.utc).isoformat()
                    end = now.isoformat()
                    db.execute("UPDATE imports SET since=?,through=?,page=1 WHERE scope=?", (start, end, scope))
                    page = 1
                else:
                    start, end, page = state["since"], state["through"], state["page"]
            result = fetch(binding, {"op": "analytics_page", "from": start, "to": end, "page": page})
            if type(result) is not dict or result.keys() != {"transactions", "next"}:
                raise ValueError("Invalid transaction history page.")
            rows, following = result["transactions"], result["next"]
            if (not isinstance(rows, list) or len(rows) > 50 or following is not None and
                    (type(following) is not int or following != page + 1)):
                raise ValueError("Invalid transaction cursor.")
            validated = [movement(row, instant(start), instant(end)) for row in rows]
            with db:
                db.execute("BEGIN IMMEDIATE")
                if not db.execute("SELECT 1 FROM imports WHERE scope=? AND through=? AND page=?",
                                  (scope, end, page)).fetchone():
                    continue
                stage_rows(db, scope, validated)
                if following is not None:
                    db.execute("UPDATE imports SET page=? WHERE scope=?", (following, scope))
                    continue
                db.execute("INSERT OR REPLACE INTO movements SELECT * FROM incoming WHERE scope=?", (scope,))
                db.execute("DELETE FROM incoming WHERE scope=?", (scope,))
                beginning = start[:10]
                version = STAGING_HISTORY_VERSION if staging and date.fromisoformat(beginning) <= window else 0
                db.execute("""UPDATE imports SET first_day=MIN(COALESCE(first_day,?),?),since=NULL,through=NULL,page=1,
                              completed=?,history_version=MAX(history_version,?) WHERE scope=?""",
                           (beginning, beginning, end, version, scope))
                return True
    return False


def totals(rows):
    result = defaultdict(Decimal)
    for row in rows:
        result[row["currency"]] += Decimal(row["amount"])
    return result


def weekly_spending_snapshot(path, profile, binding, *, now=None, include_expenses=False):
    scope = account_scope(profile, binding)
    empty = {"as_of": None, "weekly": []}
    if environment() != "staging" or not Path(path).is_file():
        return empty
    now = (now or datetime.now(timezone.utc)).astimezone(BOGOTA)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=now.weekday())
    length = timedelta(days=7)
    previous_start = start - length
    with closing(open_database(path, readonly=True, expected_source="staging")) as db, db:
        db.execute("BEGIN")
        state = db.execute("SELECT completed,first_day FROM imports WHERE scope=?", (scope,)).fetchone()
        if not state or not state["completed"] or not state["first_day"]:
            return empty
        imported_from = datetime.combine(date.fromisoformat(state["first_day"]), datetime.min.time(), timezone.utc)
        as_of = min(instant(state["completed"]).astimezone(BOGOTA), now)
        if as_of.date() != now.date() or previous_start < imported_from:
            return empty
        rows = db.execute("""SELECT date,currency,amount,occurred_at,category FROM movements WHERE scope=? AND direction='expense'
                             AND date BETWEEN ? AND ?""",
                          (scope, previous_start.astimezone(timezone.utc).date().isoformat(),
                           as_of.astimezone(timezone.utc).date().isoformat())).fetchall()
    if any(not row["occurred_at"] for row in rows):
        return empty
    timestamped = [(instant(row["occurred_at"]), row) for row in rows]
    current_rows = [row for at, row in timestamped if start <= at <= as_of]
    previous_rows = [row for at, row in timestamped if previous_start <= at <= as_of - length]
    with localcontext() as context:
        context.prec = 80
        current, previous = totals(current_rows), totals(previous_rows)
    result = {"as_of": as_of.isoformat(), "weekly": [
        {"currency": unit, "current": decimal_text(current[unit]), "previous": decimal_text(previous[unit])}
        for unit in sorted(current.keys() | previous.keys())]}
    if include_expenses:
        result.update(expense_periods(current_rows, previous_rows))
    return result


def baseline_stats(rows):
    groups = defaultdict(list)
    for row in rows:
        groups[row["currency"], row["category"]].append(Decimal(row["amount"]))
    thresholds = {}
    with localcontext() as context:
        context.prec = 80
        for group, samples in groups.items():
            if len(samples) >= 3:
                mean = sum(samples) / len(samples)
                deviation = (sum((sample - mean) ** 2 for sample in samples) / len(samples)).sqrt()
                thresholds[group] = mean, deviation, len(samples)
    return thresholds


def spending_filter(category):
    if category is None:
        return "", ()
    if category == "subscriptions":
        placeholders = ",".join("?" for _ in SUBSCRIPTION_MERCHANTS)
        return f" AND merchant IN ({placeholders})", SUBSCRIPTION_MERCHANTS
    if not isinstance(category, str) or category not in CATEGORY_LABELS:
        raise ValueError("Unknown spending category.")
    return " AND category=?", (category,)


def expense_periods(current, previous):
    def grouped(rows):
        by_day = defaultdict(Decimal)
        with localcontext() as context:
            context.prec = 80
            for row in rows:
                by_day[row["date"], row["currency"], row["category"]] += Decimal(row["amount"])
        return [{"date": day, "currency": unit, "category": category, "amount": decimal_text(amount)}
                for (day, unit, category), amount in sorted(by_day.items())]

    return {"current_expenses": grouped(current), "previous_expenses": grouped(previous)}


def spending_report(db, scope, today, *, spending_category=None, include_expenses=False):
    current_start = month_start(today).isoformat()
    previous_start = month_start(today, -1).isoformat()
    condition, category_args = spending_filter(spending_category)
    grouping = "merchant" if spending_category == "subscriptions" else "category"
    rows = db.execute(f"""SELECT date,currency,amount,{grouping} AS category FROM movements
                          WHERE scope=? AND direction='expense' AND date BETWEEN ? AND ? {condition}
                          ORDER BY date,id""",
                      (scope, month_start(today, -3).isoformat(), today.isoformat(), *category_args)).fetchall()
    current = [row for row in rows if row["date"] >= current_start]
    previous = [row for row in rows if previous_start <= row["date"] < current_start]
    with localcontext() as context:
        context.prec = 80
        this_month, last_month = totals(current), totals(previous)
        monthly = []
        for unit in sorted(set(this_month) | set(last_month)):
            spent, last = this_month[unit], last_month[unit]
            percent = decimal_text(((spent - last) * 100 / last).quantize(Decimal("0.01"))) if last else None
            monthly.append({"currency": unit, "current": decimal_text(spent), "previous": decimal_text(last),
                            "change_percent": percent})
        daily = defaultdict(Decimal)
        categories = defaultdict(Decimal)
        for row in current:
            daily[row["date"], row["currency"]] += Decimal(row["amount"])
            categories[row["category"], row["currency"]] += Decimal(row["amount"])
        thresholds = baseline_stats(row for row in rows if row["date"] < current_start)
        anomalies = []
        for row in reversed(current):
            threshold = thresholds.get((row["currency"], row["category"]))
            if threshold:
                mean, deviation, count = threshold
                if Decimal(row["amount"]) > mean + 2 * deviation:
                    anomalies.append({**dict(row), "mean": decimal_text(mean.quantize(Decimal("0.0001"))),
                                      "standard_deviation": decimal_text(deviation.quantize(Decimal("0.0001"))),
                                      "sample_count": count})
    result = {"monthly": monthly, "anomalies": anomalies[:20],
              "categories": [{"category": category, "currency": unit, "amount": decimal_text(amount)}
                             for (category, unit), amount in sorted(categories.items())],
              "daily": [{"date": day, "currency": unit, "amount": decimal_text(amount)}
                        for (day, unit), amount in sorted(daily.items())]}
    if include_expenses:
        result.update(expense_periods(current, previous))
    return result


def check_month(value):
    if not isinstance(value, str) or not MONTH.fullmatch(value) or int(value[:4]) < 2:
        raise ValueError("Use a calendar month in YYYY-MM format.")
    return date.fromisoformat(value + "-01")


def dashboard_snapshot(path, profile, binding, today=None, *, expected_source=None, month=None, active_sessions=None,
                       spending_category=None, include_expenses=False):
    scope = account_scope(profile, binding)
    today = today or datetime.now(timezone.utc).date()
    requested = check_month(month) if month is not None else None
    period = requested or today
    empty = {"as_of": None, "source": None, "transactions": [], "skills": [], "monthly": [], "daily": [],
             "categories": [], "anomalies": [], "period": period.strftime("%Y-%m"),
             "previous_period": month_start(period, -1).strftime("%Y-%m"), "months": []}
    condition, category_args = spending_filter(spending_category)
    if spending_category is not None:
        empty["category_available"] = False
    if not Path(path).is_file():
        return empty
    with closing(open_database(path, readonly=True, expected_source=expected_source)) as db, db:
        db.execute("BEGIN")
        state = db.execute("SELECT completed,first_day FROM imports WHERE scope=?", (scope,)).fetchone()
        result = {**empty, "source": expected_source or environment(), "skills": list_skills(db, scope, active_sessions=active_sessions)}
        if not state or not state["completed"]:
            return result
        result["as_of"] = state["completed"][:10]
        last_day = min(today, date.fromisoformat(result["as_of"]))
        cursor = month_start(date.fromisoformat(state["first_day"]))
        while cursor <= last_day:
            result["months"].append(cursor.strftime("%Y-%m"))
            cursor = month_start(cursor, 1)
        if requested:
            if month not in result["months"]:
                raise ValueError("Requested month falls outside imported history.")
            last_day = min(last_day, month_start(requested, 1) - timedelta(days=1))
        result["period"] = last_day.strftime("%Y-%m")
        result["previous_period"] = month_start(last_day, -1).strftime("%Y-%m")
        earliest = requested.isoformat() if requested else state["first_day"]
        staging = result["source"] == "staging"
        has_merchant = staging and "merchant" in {row[1] for row in db.execute("PRAGMA table_info(movements)")}
        if spending_category == "subscriptions":
            if not has_merchant:
                return result
            named = db.execute("""SELECT DISTINCT merchant FROM movements WHERE scope=? AND direction='expense'
                                  AND date BETWEEN ? AND ? AND merchant IS NOT NULL""",
                               (scope, month_start(last_day, -1).isoformat(), last_day.isoformat()))
            if not any(row["merchant"] in PLANS for row in named):
                return result
        if spending_category is not None:
            result["category_available"] = True
            condition = " AND direction='expense'" + condition
        recent = db.execute(f"""SELECT date,amount,currency,direction,category{',merchant' if has_merchant else ''}
                                FROM movements WHERE scope=? AND date BETWEEN ? AND ? {condition}
                                ORDER BY date DESC,occurred_at DESC,id LIMIT ?""",
                            (scope, earliest, last_day.isoformat(), *category_args, 250 if staging else 50))
        transactions = [{name: value for name, value in dict(row).items() if value is not None} for row in recent]
        report = spending_report(db, scope, last_day, spending_category=spending_category,
                                 include_expenses=include_expenses)
        return {**result, **report, "transactions": transactions}


def list_skills(db, scope, *, active_sessions=None):
    rows = db.execute("""SELECT id,kind,percent,language,currency,amount,session FROM rules
                         WHERE scope=? ORDER BY kind,percent,id""", (scope,))
    return [{key: row[key] for key in row.keys() if key != "session" and (key == "percent" or row[key] is not None)}
            for row in rows if active_sessions is None or row["session"] in active_sessions]


def verified_rule(condition):
    if type(condition) is int and 1 <= condition <= 100:
        return {"kind": KIND, "percent": condition}
    if type(condition) is not dict:
        raise ValueError("Unsupported alert condition.")
    kind = condition.get("kind")
    if "currency" in condition and (currency(condition["currency"]) != condition["currency"].upper()
                                    or len(condition["currency"]) < 2):
        raise ValueError("Use an uppercase currency code.")
    if kind == KIND and {"kind", "percent"} <= condition.keys() <= {"kind", "percent", "currency"}:
        if type(condition["percent"]) is int and 1 <= condition["percent"] <= 100:
            return condition
        raise ValueError("Use a percentage between 1 and 100.")
    if kind == UNUSUAL and condition.keys() <= {"kind", "currency"}:
        return condition
    if kind == INCOME and condition.keys() == {"kind", "amount", "currency"}:
        return {**condition, "amount": decimal_text(Decimal(positive(condition["amount"])))}
    raise ValueError("Unsupported alert condition.")


def utc_timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def change_skill(db, profile, binding, session, turn, action, parsed, *, begin=True):
    if not isinstance(session, str) or not KEY.fullmatch(session):
        raise ValueError("Alerts require a paired channel.")
    scope = account_scope(profile, binding)
    condition, language = parsed
    if language not in ("en", "es"):
        raise ValueError("Invalid alert language.")
    rule = verified_rule(condition) if action == "saved" else {}
    if action not in ("saved", "deleted") or action == "deleted" and not re.fullmatch("[0-9a-f]{8}", condition):
        raise ValueError("Invalid alert change.")
    evidence = json.dumps(condition, sort_keys=True) if type(condition) is dict else str(condition)
    argument = hmac.digest(bytes.fromhex(profile), f"{session}:{action}:{evidence}".encode("ascii"), "sha256").hex()
    result = {"status": action, **rule}
    if rule.get("kind") == KIND:
        result["per_currency"] = "currency" not in rule
    if begin:
        db.execute("BEGIN IMMEDIATE")
    receipt = db.execute("SELECT * FROM skill_receipts WHERE scope=? AND turn=?", (scope, turn)).fetchone()
    if receipt:
        if receipt["action"] != action or receipt["argument"] != argument:
            raise ValueError("Turn already used.")
        return {**result, "id": receipt["id"]}
    if action == "saved":
        fields = (scope, session, rule["kind"], rule.get("percent"), rule.get("amount"), rule.get("currency"))
        existing = db.execute("""SELECT id FROM rules WHERE scope=? AND session=? AND kind=?
                                 AND percent IS ? AND amount IS ? AND currency IS ?""", fields).fetchone()
        if existing:
            identifier = existing["id"]
        else:
            if db.execute("SELECT count(*) FROM rules WHERE scope=?", (scope,)).fetchone()[0] >= 12:
                raise ValueError("The alert list is full.")
            identifier = secrets.token_hex(4)
            started = utc_timestamp()
            latest = db.execute("SELECT completed FROM imports WHERE scope=?", (scope,)).fetchone()
            if latest and latest["completed"]:
                started = max(started, instant(latest["completed"]).isoformat(timespec="microseconds"))
            db.execute("""INSERT INTO rules(scope,session,kind,percent,amount,currency,profile,id,language,started)
                          VALUES(?,?,?,?,?,?,?,?,?,?)""", (*fields, profile, identifier, language, started))
    else:
        identifier = condition
        if not db.execute("DELETE FROM rules WHERE scope=? AND id=?", (scope, identifier)).rowcount:
            raise ValueError("Unknown personal alert.")
    db.execute("INSERT INTO skill_receipts VALUES(?,?,?,?,?)", (scope, turn, action, argument, identifier))
    return {**result, "id": identifier}


def alert_message(skill, unit, current, previous):
    english = skill["language"] == "en"
    if skill["kind"] == INCOME:
        if english:
            return f"Income alert · An incoming payment of {current} {unit} exceeded your threshold of {skill['amount']} {unit}."
        return f"Alerta de ingresos · Recibiste {current} {unit}, por encima de tu umbral de {skill['amount']} {unit}."
    if skill["kind"] == UNUSUAL:
        if english:
            return f"Unusual spending · An expense of {current} {unit} exceeded the usual range for its category (average {previous} {unit})."
        return f"Gasto inusual · Un gasto de {current} {unit} superó el rango habitual de su categoría (promedio {previous} {unit})."
    if english:
        return (f"Spending alert · {unit}: you have spent {current} this month, "
                f"up from {previous} last month. Your alert threshold is {skill['percent']}%.")
    return (f"Alerta de gastos · {unit}: llevas {current} este mes y gastaste "
            f"{previous} el mes pasado. Tu umbral de aviso es {skill['percent']}%.")


def movement_matches(db, scope, skill, through, thresholds):
    direction = "income" if skill["kind"] == INCOME else "expense"
    rows = db.execute("""SELECT m.* FROM movements m WHERE m.scope=? AND m.direction=?
                         AND m.occurred_at>? AND m.occurred_at<=? AND (? IS NULL OR m.currency=?)
                         AND NOT EXISTS (SELECT 1 FROM notices n WHERE n.scope=m.scope AND n.skill=? AND n.event=m.id)
                         ORDER BY m.occurred_at,m.id""",
                      (scope, direction, skill["started"], through, skill["currency"], skill["currency"], skill["id"]))
    for row in rows:
        quantity = Decimal(row["amount"])
        if skill["kind"] == INCOME:
            if quantity > Decimal(skill["amount"]):
                yield row["id"], row["currency"], row["amount"], skill["amount"]
            continue
        month = month_start(date.fromisoformat(row["date"]))
        if month not in thresholds:
            baseline = db.execute("""SELECT amount,currency,category FROM movements WHERE scope=? AND direction='expense'
                                     AND date>=? AND date<?""", (scope, month_start(month, -3).isoformat(), month.isoformat()))
            thresholds[month] = baseline_stats(baseline)
        reference = thresholds[month].get((row["currency"], row["category"]))
        if reference:
            mean, deviation, _ = reference
            if quantity > mean + 2 * deviation:
                yield row["id"], row["currency"], row["amount"], decimal_text(mean.quantize(Decimal("0.0001")))


def monthly_matches(monthly, percent, month, currency_filter):
    for row in monthly:
        if currency_filter and row["currency"] != currency_filter:
            continue
        current, last = Decimal(row["current"]), Decimal(row["previous"])
        if last and current * 100 >= last * (100 + percent):
            yield month, row["currency"], row["current"], row["previous"]


def spending_notice(path, profile, binding, session, turn, *, delivered=False, today=None):
    if not Path(path).is_file():
        return False if delivered else None
    scope = account_scope(profile, binding)
    today = today or datetime.now(timezone.utc).date()
    with closing(open_database(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        prior = db.execute("""SELECT n.*,r.kind,r.language,r.percent,r.amount FROM notices n JOIN rules r ON
                              r.scope=n.scope AND r.id=n.skill WHERE n.scope=? AND n.turn=? AND r.session=?""",
                           (scope, turn, session)).fetchone()
        if delivered:
            if prior:
                db.execute("UPDATE notices SET delivered=1 WHERE scope=? AND turn=?", (scope, turn))
            return bool(prior)
        if prior:
            if prior["delivered"]:
                return None
            return alert_message(prior, prior["currency"], prior["current"], prior["previous"])
        active = db.execute("SELECT * FROM rules WHERE scope=? AND session=? ORDER BY started,id", (scope, session)).fetchall()
        state = db.execute("SELECT completed FROM imports WHERE scope=?", (scope,)).fetchone()
        if not active or not state or not state["completed"] or state["completed"][:10] != today.isoformat():
            return None
        through = instant(state["completed"]).isoformat(timespec="microseconds")
        monthly, thresholds = None, {}
        with localcontext() as context:
            context.prec = 80
            for skill in active:
                if skill["kind"] == KIND:
                    if monthly is None:
                        monthly = spending_report(db, scope, today)["monthly"]
                    claims = monthly_matches(monthly, skill["percent"], today.strftime("%Y-%m"), skill["currency"])
                else:
                    claims = movement_matches(db, scope, skill, through, thresholds)
                for event, unit, current, previous in claims:
                    args = (scope, skill["id"], event, unit, turn, current, previous)
                    if db.execute("INSERT OR IGNORE INTO notices VALUES(?,?,?,?,?,?,?,0)", args).rowcount:
                        return alert_message(skill, unit, current, previous)
    return None


def draft_display(action, terms, language):
    english = language == "en"
    if action == "deleted":
        description = f"Cancel alert {terms['id']}" if english else f"Cancelar la alerta {terms['id']}"
    elif terms["kind"] == KIND:
        ratio = terms["percent"]
        if english:
            subject = f"in {terms['currency']}" if terms.get("currency") else "in each currency separately"
            description = f"Notify me here when spending {subject} reaches at least {ratio}% more than last month's total"
        else:
            subject = f"en {terms['currency']}" if terms.get("currency") else "por cada moneda"
            description = f"Avisarme aquí cuando el gasto {subject} alcance al menos un {ratio}% más que el total del mes anterior"
    elif terms["kind"] == UNUSUAL:
        unit = terms.get("currency")
        subject = f" in {unit}" if unit else " in any currency"
        if english:
            description = (f"Notify me here for each new unusually large expense{subject}, compared with prior expenses "
                           "in its category and currency")
        else:
            subject = f" en {unit}" if unit else " en cualquier moneda"
            description = (f"Avisarme aquí de cada gasto nuevo inusualmente alto{subject}, comparado con los gastos "
                           "anteriores de su categoría y moneda")
    else:
        total = terms["amount"] + " " + terms["currency"]
        description = (f"Notify me here for each new deposit greater than {total}" if english else
                       f"Avisarme aquí de cada ingreso nuevo que supere {total}")
    return (f"{description}. Confirm? Reply yes or no." if english else f"{description}. ¿Confirmas? Responde sí o no.")


def active_draft(db, scope, session):
    stamp = time.time()
    row = db.execute("""SELECT turn,action,terms,language FROM alert_drafts WHERE scope=? AND session=?
                        AND created<=? AND created>?""", (scope, session, stamp, stamp - 1800)).fetchone()
    if row is None:
        db.execute("DELETE FROM alert_drafts WHERE scope=? AND session=?", (scope, session))
        return None
    terms = json.loads(row["terms"])
    return {"turn": row["turn"], "action": row["action"], "terms": terms, "language": row["language"],
            "display": draft_display(row["action"], terms, row["language"])}


def prepare_alert(db, scope, session, profile, turn, action, args):
    if not isinstance(session, str) or not KEY.fullmatch(session) or args.get("language") not in ("en", "es"):
        raise ValueError("Alert review requires a paired channel and reply language.")
    language = args["language"]
    terms = {field: value for field, value in args.items() if field != "language"}
    db.execute("BEGIN IMMEDIATE")
    if action == "saved":
        terms = verified_rule(terms)
    elif action == "deleted":
        if (terms.keys() != {"id"} or not isinstance(terms["id"], str) or not re.fullmatch("[a-f0-9]{8}", terms["id"])
                or not db.execute("SELECT 1 FROM rules WHERE scope=? AND id=?", (scope, terms["id"])).fetchone()):
            raise ValueError("Unknown alert.")
    else:
        raise ValueError("Unsupported alert action.")
    prior = active_draft(db, scope, session)
    if prior and (prior["turn"] != turn or prior["terms"] != terms or prior["action"] != action or prior["language"] != language):
        raise ValueError("Review the pending alert first.")
    if not prior:
        if not db.execute("INSERT OR IGNORE INTO alert_preparations VALUES(?,?,?)", (scope, session, turn)).rowcount:
            raise ValueError("This alert review has already ended.")
        db.execute("INSERT INTO alert_drafts VALUES(?,?,?,?,?,?,?,?)",
                   (scope, session, profile, turn, action, json.dumps(terms, sort_keys=True), language, time.time()))
    return {"status": "awaiting_confirmation", "display": draft_display(action, terms, language)}


def decision_reply(action, identifier, language):
    if action == "saved":
        return (f"I saved alert {identifier}." if language == "en" else f"Guardé la alerta {identifier}.")
    if action == "deleted":
        return (f"I canceled alert {identifier}." if language == "en" else f"Cancelé la alerta {identifier}.")
    return "I discarded the draft." if language == "en" else "Descarté el borrador."


def alert_receipt(db, scope, session, turn):
    row = db.execute("SELECT action,id,language FROM alert_decisions WHERE scope=? AND session=? AND turn=?",
                     (scope, session, turn)).fetchone()
    return decision_reply(*row) if row else None


def decide_alert(db, profile, binding, session, turn, draft_turn, choice):
    scope = account_scope(profile, binding)
    db.execute("BEGIN IMMEDIATE")
    replay = alert_receipt(db, scope, session, turn)
    if replay:
        return replay
    pending = active_draft(db, scope, session)
    if not pending or pending["turn"] != draft_turn or turn == draft_turn:
        return None
    if choice == "clarify":
        return pending["display"]
    if choice not in ("accept", "decline", "unrelated"):
        raise ValueError("Unknown alert decision.")
    db.execute("DELETE FROM alert_drafts WHERE scope=? AND session=?", (scope, session))
    if choice == "unrelated":
        return None
    action, terms, language = pending["action"], pending["terms"], pending["language"]
    identifier = None
    if choice == "accept":
        condition = terms if action == "saved" else terms["id"]
        result = change_skill(db, profile, binding, session, turn, action, (condition, language), begin=False)
        identifier = result["id"]
    else:
        action = "declined"
    db.execute("INSERT INTO alert_decisions VALUES(?,?,?,?,?,?,?)", (scope, session, profile, turn, action, identifier, language))
    return decision_reply(action, identifier, language)
