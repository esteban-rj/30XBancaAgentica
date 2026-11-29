from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta
from decimal import Decimal, localcontext
from pathlib import Path
from statistics import median

from .analytics import BOGOTA, account_scope, decimal_text, month_start, open_database


def next_month_forecast(path, profile, binding, *, today=None):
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
                             AND date>=? AND date<?""", (scope, months[0], current_month.isoformat()))
        totals = defaultdict(lambda: defaultdict(Decimal))
        with localcontext() as context:
            context.prec = 80
            for currency, day, amount in rows:
                totals[currency][day[:7]] += Decimal(amount)
    estimates = [{"currency": currency, "amount": decimal_text(median(amounts[month[:7]] for month in months))}
                 for currency, amounts in sorted(totals.items())]
    return {"period": period, "as_of": (current_month - timedelta(days=1)).isoformat(),
            "estimates": estimates, "history_months": len(months)}
