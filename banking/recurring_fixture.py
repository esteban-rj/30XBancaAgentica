import calendar
from datetime import date, timedelta
import random

from .recurring_forecast import month_start


ACCOUNT = "synthetic-household"
START = date(2025, 11, 1)
CURRENCY = "COP"


def synthetic_year(seed=30, start=START):
    if start.day != 1:
        raise ValueError("The synthetic year must start on the first of a month.")
    rng = random.Random(seed)
    obligations, transactions = [], []
    for month in range(12):
        first = month_start(start, month)
        last_day = calendar.monthrange(first.year, first.month)[1]
        cycle = first.strftime("%Y-%m")
        charges = (
            ("Rent", "obligation", 2, 980000, 0),
            ("Tuition", "obligation", 16, 245000, 0),
            ("Electricity", "bill", 10, 75000 + 1500 * month + rng.randrange(-4, 5) * 500, 1),
            ("Water", "bill", 23, 49000 + rng.randrange(-6, 7) * 1000, 1),
            ("Internet", "bill", last_day, 89000, 0),
            ("Netflix", "subscription", 6, 27900 if month < 7 else 30900, 0),
            ("Disney+", "subscription", 13, 24900, 0),
            ("Music platform", "subscription", 27, 16900, 0),
        )
        for index, (merchant, category, day, amount, jitter) in enumerate(charges, start=1):
            invoice_id = f"invoice-{cycle}-{index}"
            transaction_id = f"debit-{cycle}-{index}"
            due = first.replace(day=day)
            posted = due + timedelta(days=rng.randint(-jitter, jitter))
            obligations.append({"id": invoice_id, "merchant": merchant, "category": category,
                                "due_date": due.isoformat(), "amount": amount, "currency": CURRENCY,
                                "transaction_id": transaction_id})
            transactions.append({"id": transaction_id, "account": ACCOUNT, "merchant": merchant,
                                 "posted_on": posted.isoformat(), "direction": "debit", "status": "posted",
                                 "amount": amount, "currency": CURRENCY, "obligation_id": invoice_id})
        for index, day in enumerate(sorted(rng.sample(range(1, last_day + 1), 2))):
            transactions.append({"id": f"purchase-{cycle}-{index}", "account": ACCOUNT,
                                 "merchant": "Neighborhood market", "posted_on": first.replace(day=day).isoformat(),
                                 "direction": "debit", "status": "posted", "amount": rng.randint(18, 90) * 1000,
                                 "currency": CURRENCY, "obligation_id": None})
        transactions.append({"id": f"income-{cycle}", "account": ACCOUNT, "merchant": "Synthetic payroll",
                             "posted_on": first.replace(day=15).isoformat(), "direction": "credit",
                             "status": "posted", "amount": 2800000, "currency": CURRENCY, "obligation_id": None})
    return {"synthetic": True, "seed": seed, "account": ACCOUNT, "currency": CURRENCY, "start": start.isoformat(),
            "end": (month_start(start, 12) - timedelta(days=1)).isoformat(),
            "obligations": sorted(obligations, key=lambda item: item["due_date"]),
            "transactions": sorted(transactions, key=lambda item: (item["posted_on"], item["id"]))}
