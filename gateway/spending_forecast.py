from collections import defaultdict
from contextlib import closing
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP, localcontext
from pathlib import Path

from .analytics import BOGOTA, account_scope, decimal_text, month_start, open_database
from .spending_usd import convert_expense_periods


MIN_HISTORY_MONTHS = 3
MAX_HISTORY_MONTHS = 6
LEVEL_WEIGHT = Decimal("0.60")
TREND_WEIGHT = Decimal("0.30")
DAMPING = Decimal("0.90")


def holt_forecast(values, *, steps):
    first, level, *rest = values
    with localcontext(prec=80, rounding=ROUND_HALF_UP):
        trend = level - first
        for value in rest:
            previous_level = level
            damped_trend = DAMPING * trend
            level = LEVEL_WEIGHT * value + (1 - LEVEL_WEIGHT) * (previous_level + damped_trend)
            trend = TREND_WEIGHT * (level - previous_level) + (1 - TREND_WEIGHT) * damped_trend
        projection = level + trend * sum(DAMPING ** offset for offset in range(1, steps + 1))
    return max(Decimal(0), projection)


def next_month_forecast(path, profile, binding, *, today=None, in_usd=False):
    scope = account_scope(profile, binding)
    today = today or datetime.now(BOGOTA).date()
    target = month_start(today, 1)
    period = target.strftime("%Y-%m")
    current_month = month_start(today)
    empty = {"as_of": None, "period": period, "estimates": [], "history_months": 0}
    if not Path(path).is_file():
        return empty
    with closing(open_database(path, readonly=True)) as db, db:
        db.execute("BEGIN")
        state = db.execute("SELECT * FROM imports WHERE scope=?", (scope,)).fetchone()
        if not state or "first_day" not in state.keys() or not state["first_day"] or not state["completed"]:
            return empty
        first_day = date.fromisoformat(state["first_day"])
        months = [month_start(today, offset) for offset in range(-MAX_HISTORY_MONTHS, 0)]
        months = [month for month in months if month >= first_day]
        if len(months) < MIN_HISTORY_MONTHS or state["completed"][:10] < current_month.isoformat():
            return empty
        rows = db.execute("""SELECT currency,date,amount FROM movements WHERE scope=? AND direction='expense'
                             AND date>=? AND date<?""", (scope, months[0].isoformat(), current_month.isoformat())).fetchall()
    report = {**empty, "as_of": (current_month - timedelta(days=1)).isoformat(), "history_months": len(months)}
    if not rows:
        return report
    last_month = months[-1]
    steps = (target.year - last_month.year) * 12 + target.month - last_month.month
    month_keys = [month.strftime("%Y-%m") for month in months]
    if in_usd:
        return usd_forecast(report, rows, month_keys, steps)
    totals = defaultdict(lambda: defaultdict(Decimal))
    with localcontext(prec=80, rounding=ROUND_HALF_UP):
        for currency, day, amount in rows:
            totals[currency][day[:7]] += Decimal(amount)
        estimates = []
        for currency, amounts in sorted(totals.items()):
            values = [amounts[month] for month in month_keys]
            precision = min(value.as_tuple().exponent for value in values)
            amount = holt_forecast(values, steps=steps).quantize(Decimal(1).scaleb(precision))
            estimates.append({"currency": currency, "amount": decimal_text(amount)})
    return {**report, "estimates": estimates}


def usd_forecast(report, rows, months, steps):
    by_month = {month: [] for month in months}
    for row in rows:
        by_month[row["date"][:7]].append(row)
    periods = convert_expense_periods(by_month.values())
    missing = {currency for _, _, unavailable in periods[-MIN_HISTORY_MONTHS:] for currency in unavailable}
    if missing:
        return {**report, "fx_missing": sorted(missing)}
    latest_gap = max((index for index, (_, _, unavailable) in enumerate(periods) if unavailable), default=-1)
    values = [total for total, _, _ in periods[latest_gap + 1:]]
    with localcontext(prec=80, rounding=ROUND_HALF_UP):
        estimate = format(holt_forecast(values, steps=steps), ".2f")
    return {**report, "history_months": len(values), "estimates": [{"currency": "USD", "amount": estimate}]}
