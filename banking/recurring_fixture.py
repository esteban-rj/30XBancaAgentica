from datetime import date, timedelta
import random
import uuid

from .recurring_forecast import calendar_day, month_start


ACCOUNT = "luna"
START = date(2025, 11, 1)
CURRENCY = "COP"
STATEMENT = "synthetic-recurring-statement"
PLANS = {
    "Rent": ("obligation", "housing", 2, 980000),
    "Tuition": ("obligation", "other", 16, 245000),
    "Electricity": ("bill", "utilities", 10, 75000),
    "Water": ("bill", "utilities", 23, 49000),
    "Internet": ("bill", "utilities", 31, 89000),
    "Netflix": ("subscription", "leisure", 6, 30900),
    "Disney+": ("subscription", "leisure", 13, 24900),
    "Spotify": ("subscription", "leisure", 27, 16900),
    "Rappi Pro": ("subscription", "food", 7, 19900),
    "Uber One": ("subscription", "food", 18, 14900),
    "Claro": ("bill", "utilities", 20, 54900),
    "Movistar": ("bill", "utilities", 21, 47900),
}
RECURRING_MERCHANTS = frozenset(PLANS)
STAGING_MERCHANTS = {
    "luna": tuple(name for name in PLANS if name != "Movistar"),
    "sol": ("Rent", "Water", "Internet", "Netflix", "Spotify", "Uber One", "Movistar"),
}


def monthly_charges(account, month, seed=30):
    if account not in STAGING_MERCHANTS:
        raise ValueError("Unknown synthetic account.")
    merchants = STAGING_MERCHANTS[account]
    first = month_start(month, 0)
    for merchant in merchants:
        category, spending_category, day, amount = PLANS[merchant]
        rng = random.Random(f"recurring-v1:{seed}:{account}:{first}:{merchant}")
        due = calendar_day(first, day)
        posted = due
        if merchant in ("Electricity", "Water"):
            variation = rng.randint(-6, 6) * 1000
            amount += variation + (first.month * 1000 if merchant == "Electricity" else 0)
            posted += timedelta(days=rng.randint(-1, 1))
        if merchant == "Netflix" and first < date(2026, 6, 1):
            amount = 27900
        reference = f"{STATEMENT}:{account}:{first}:{merchant}"
        yield {"id": str(uuid.uuid5(uuid.NAMESPACE_URL, reference + ":invoice")), "merchant": merchant,
               "category": category, "spending_category": spending_category, "due_date": due.isoformat(),
               "posted_on": posted.isoformat(), "amount": amount, "currency": CURRENCY,
               "transaction_id": str(uuid.uuid5(uuid.NAMESPACE_URL, reference + ":debit"))}


def active_obligations(account, as_of):
    result = {}
    for offset in (0, 1):
        for charge in monthly_charges(account, month_start(as_of, offset)):
            due = date.fromisoformat(charge["due_date"])
            if as_of <= due and charge["merchant"] not in result:
                result[charge["merchant"]] = {"label": charge["merchant"], "amount": str(charge["amount"]),
                                               "currency": CURRENCY, "due_date": charge["due_date"],
                                               "recurrence": "monthly"}
    return sorted(result.values(), key=lambda row: (row["due_date"], row["label"]))


def synthetic_year(seed=30, start=START, account=ACCOUNT):
    if start.day != 1:
        raise ValueError("The synthetic year must start on the first of a month.")
    rng = random.Random(seed)
    obligations, transactions = [], []
    for month in range(12):
        first = month_start(start, month)
        last_day = calendar_day(first, 31).day
        cycle = first.strftime("%Y-%m")
        for charge in monthly_charges(account, first, seed):
            obligations.append({key: charge[key] for key in (
                "id", "merchant", "category", "due_date", "amount", "currency", "transaction_id")})
            transactions.append({"id": charge["transaction_id"], "account": account, "merchant": charge["merchant"],
                                 "posted_on": charge["posted_on"], "direction": "debit", "status": "posted",
                                 "amount": charge["amount"], "currency": CURRENCY, "obligation_id": charge["id"]})
        for index, day in enumerate(sorted(rng.sample(range(1, last_day + 1), 2))):
            transactions.append({"id": f"purchase-{cycle}-{index}", "account": account,
                                 "merchant": "Neighborhood market", "posted_on": first.replace(day=day).isoformat(),
                                 "direction": "debit", "status": "posted", "amount": rng.randint(18, 90) * 1000,
                                 "currency": CURRENCY, "obligation_id": None})
        transactions.append({"id": f"income-{cycle}", "account": account, "merchant": "Synthetic payroll",
                             "posted_on": first.replace(day=15).isoformat(), "direction": "credit",
                             "status": "posted", "amount": 2800000, "currency": CURRENCY, "obligation_id": None})
    return {"synthetic": True, "seed": seed, "account": account, "currency": CURRENCY, "start": start.isoformat(),
            "end": (month_start(start, 12) - timedelta(days=1)).isoformat(),
            "obligations": sorted(obligations, key=lambda item: item["due_date"]),
            "transactions": sorted(transactions, key=lambda item: (item["posted_on"], item["id"]))}
