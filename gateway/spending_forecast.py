from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP, localcontext
from pathlib import Path
from statistics import median

from .analytics import BOGOTA, account_scope, decimal_text, month_start, open_database
from .spending_usd import convert_expense_periods


def next_month_forecast(path, profile, binding, *, today=None, in_usd=False):
    scope = account_scope(profile, binding)
    today = today or datetime.now(BOGOTA).date()
    period = month_start(today, 1).strftime("%Y-%m")
    current_month = month_start(today)
    months = [month_start(today, offset).isoformat() for offset in (-3, -2, -1)]
    empty = {"as_of": None, "period": period, "estimates": [], "history_months": 0}
    if not Path(path).is_file():
        return empty
    with closing(open_database(path, readonly=True)) as db, db:
        db.execute("BEGIN")
        state = db.execute("SELECT * FROM imports WHERE scope=?", (scope,)).fetchone()
        if not state or "first_day" not in state.keys() or not state["first_day"] or not state["completed"]:
            return empty
        if state["first_day"] > months[0] or state["completed"][:10] < current_month.isoformat():
            return empty
        rows = db.execute("""SELECT currency,date,amount FROM movements WHERE scope=? AND direction='expense'
                             AND date>=? AND date<?""", (scope, months[0], current_month.isoformat())).fetchall()
    report = {**empty, "as_of": (current_month - timedelta(days=1)).isoformat(), "history_months": len(months)}
    if not rows:
        return report
    months = [month[:7] for month in months]
    if in_usd:
        by_month = {month: [] for month in months}
        for row in rows:
            by_month[row["date"][:7]].append(row)
        periods = convert_expense_periods(by_month.values())
        missing = set().union(*(missing_rates for _, _, missing_rates in periods))
        if missing:
            return {**report, "fx_missing": sorted(missing)}
        with localcontext(prec=80, rounding=ROUND_HALF_UP):
            estimate = format(median(total for total, _, _ in periods), ".2f")
        return {**report, "estimates": [{"currency": "USD", "amount": estimate}]}

    totals = defaultdict(lambda: defaultdict(Decimal))
    with localcontext(prec=80):
        for currency, day, amount in rows:
            totals[currency][day[:7]] += Decimal(amount)
    report["estimates"] = [{"currency": currency, "amount": decimal_text(median(amounts[month] for month in months))}
                           for currency, amounts in sorted(totals.items())]
    return report
