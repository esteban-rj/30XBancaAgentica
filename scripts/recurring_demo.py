import argparse
from datetime import date, timedelta
import json
from statistics import mean

from banking.recurring_fixture import ACCOUNT, STAGING_MERCHANTS, START, synthetic_year
from banking.recurring_forecast import forecast, month_start


def backtest(history):
    start = date.fromisoformat(history["start"])
    transactions = history["transactions"]
    links = {bill["transaction_id"] for bill in history["obligations"]}
    models = {}
    for model in ("fixed_30_last", "calendar_median", "calendar_adaptive"):
        date_errors, amount_errors = [], []
        issued, actual = 0, 0
        for offset in range(6, 12):
            first = month_start(start, offset)
            end = month_start(first, 1)
            cutoff = first - timedelta(days=1)
            predictions = forecast(transactions, cutoff, account=history["account"], model=model)
            targets = {(event["merchant"], event["currency"]): event for event in transactions
                       if event["id"] in links and first <= date.fromisoformat(event["posted_on"]) < end}
            issued += len(predictions)
            actual += len(targets)
            for row in predictions:
                target = targets.get((row["merchant"], row["currency"]))
                if target:
                    date_errors.append(abs((date.fromisoformat(row["expected_posted_on"])
                                            - date.fromisoformat(target["posted_on"])).days))
                    amount_errors.append(abs(row["estimated_amount"] - target["amount"]))
        models[model] = {"issued": issued, "actual": actual, "matched": len(date_errors),
                         "mean_absolute_days": round(mean(date_errors), 3) if date_errors else None,
                         "mean_absolute_amount": round(mean(amount_errors), 2) if amount_errors else None}
    return {"synthetic": True, "account": history["account"], "currency": history["currency"],
            "first_validation_month": month_start(start, 6).isoformat(), "last_validation_day": history["end"],
            "monthly_forecast_origins": 6, "models": models}


def main():
    parser = argparse.ArgumentParser(description="Explore a synthetic year of recurring household payments.")
    parser.add_argument("action", choices=("history", "forecast", "backtest"))
    parser.add_argument("--seed", default=30, type=int)
    parser.add_argument("--account", default=ACCOUNT, choices=STAGING_MERCHANTS)
    parser.add_argument("--start", default=START, type=date.fromisoformat, metavar="YYYY-MM-01")
    args = parser.parse_args()
    history = synthetic_year(args.seed, args.start, args.account)
    result = history
    if args.action == "forecast":
        result = {"synthetic": True, "account": history["account"], "as_of": history["end"],
                  "predictions": forecast(history["transactions"], date.fromisoformat(history["end"]),
                                          account=history["account"])}
    elif args.action == "backtest":
        result = backtest(history)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
