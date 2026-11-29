import calendar
from collections import defaultdict
from datetime import date, timedelta
from statistics import median


def month_start(day, offset):
    year, month = divmod(day.year * 12 + day.month - 1 + offset, 12)
    return date(year, month + 1, 1)


def calendar_day(month, anchor):
    return month.replace(day=min(anchor, calendar.monthrange(month.year, month.month)[1]))


def calendar_anchor(dates):
    return min(range(1, 32), key=lambda anchor: sum(
        abs((observed - calendar_day(observed, anchor)).days) for observed in dates))


def amount_estimate(amounts, method):
    if method == "last":
        return amounts[-1]
    if method == "median_3":
        return round(median(amounts[-3:]))
    if method == "median_5":
        return round(median(amounts[-5:]))
    raise ValueError("Unknown amount model.")


def select_amount_model(amounts):
    def past_error(method):
        return sum(abs(amounts[index] - amount_estimate(amounts[:index], method))
                   for index in range(3, len(amounts)))

    return min(("last", "median_3", "median_5"), key=past_error)


def forecast(transactions, as_of, *, account, model="calendar_adaptive"):
    if as_of != calendar_day(as_of, 31):
        raise ValueError("Use the last day of a complete month for the cutoff.")
    if model not in {"calendar_adaptive", "calendar_median", "fixed_30_last"}:
        raise ValueError("Unknown forecast model.")
    groups = defaultdict(list)
    for event in transactions:
        if event["account"] != account or event["direction"] != "debit" or event["status"] != "posted":
            continue
        day = date.fromisoformat(event["posted_on"])
        if day <= as_of and type(event["amount"]) is int and event["amount"] > 0:
            groups[(event["merchant"], event["currency"])].append((day, event["amount"]))

    predictions = []
    for (merchant, currency), rows in sorted(groups.items()):
        rows.sort()
        dates = [day for day, _ in rows]
        if len(dates) < 4 or any(month_start(day, 0) != month_start(as_of, 1 - len(rows) + offset)
                                 for offset, day in enumerate(dates)):
            continue
        anchor = calendar_anchor(dates)
        if max(abs((day - calendar_day(day, anchor)).days) for day in dates) > 3:
            continue
        amounts = [amount for _, amount in rows]
        if model == "fixed_30_last":
            expected = dates[-1] + timedelta(days=30)
            method = "last"
        else:
            expected = calendar_day(month_start(as_of, 1), anchor)
            method = select_amount_model(amounts) if model == "calendar_adaptive" else "median_3"
        predictions.append({"merchant": merchant, "currency": currency, "observations": len(rows),
                            "expected_posted_on": expected.isoformat(), "estimated_amount": amount_estimate(amounts, method),
                            "date_model": "fixed_30" if model == "fixed_30_last" else "calendar_day",
                            "amount_model": method})
    return predictions
