import json
import re
from bisect import bisect_right
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal, ROUND_HALF_UP, localcontext
from http.client import HTTPException
from urllib.parse import urlencode
from urllib.request import urlopen


FRANKFURTER = "https://api.frankfurter.dev/v2/rates"
KRAKEN = "https://api.kraken.com/0/public/OHLC"
KRAKEN_PAIRS = {"BTC": "XBTUSD", "ETH": "ETHUSD", "SOL": "SOLUSD", "USDC": "USDCUSD", "USDT": "USDTUSD"}
FIAT_MAX_AGE = 7
FIAT_WINDOW_DAYS = 75
CRYPTO_MAX_AGE = 1
EPOCH = date(1970, 1, 1)
DAY_SECONDS = 86400
RESPONSE_LIMIT = 2 * 1024 * 1024
PRICE = re.compile(r"[0-9]{1,13}(?:\.[0-9]{1,28})?")


def public_json(endpoint, query):
    try:
        with urlopen(f"{endpoint}?{urlencode(query)}", timeout=4) as response:
            payload = response.read(RESPONSE_LIMIT + 1)
        if len(payload) <= RESPONSE_LIMIT:
            return json.loads(payload, parse_float=Decimal)
    except (OSError, HTTPException, ValueError, RecursionError):
        pass
    return None


def valid_rate(value):
    return (isinstance(value, Decimal) and value.is_finite()
            and Decimal("1e-12") <= value <= Decimal("1e12") and value.as_tuple().exponent >= -28)


def remember_rate(rates, day, rate):
    rates[day] = rate if day not in rates or rate == rates[day] else None


def fiat_rates(codes, start, end):
    rows = public_json(FRANKFURTER, {"base": "USD", "from": start.isoformat(), "to": end.isoformat()})
    result = {code: {} for code in codes}
    first_day, last_day = start.isoformat(), end.isoformat()
    for row in rows if isinstance(rows, list) else ():
        if not isinstance(row, dict) or row.get("base") != "USD":
            continue
        code, day, rate = row.get("quote"), row.get("date"), row.get("rate")
        if isinstance(rate, int) and not isinstance(rate, bool):
            rate = Decimal(rate)
        if not isinstance(code, str) or code not in result or not isinstance(day, str) or not valid_rate(rate):
            continue
        try:
            observation = date.fromisoformat(day)
        except ValueError:
            continue
        if first_day <= day <= last_day and day == observation.isoformat():
            remember_rate(result[code], day, rate)
    return result


def crypto_rates(code, start, end):
    rows = public_json(KRAKEN, {"pair": KRAKEN_PAIRS[code], "interval": 1440, "assetVersion": 1,
                               "since": (start - EPOCH).days * DAY_SECONDS})
    result = rows.get("result") if isinstance(rows, dict) and rows.get("error") == [] else None
    candles = result.get(f"{code}/USD") if isinstance(result, dict) else None
    rates = {}
    first_second, last_second = ((day - EPOCH).days * DAY_SECONDS for day in (start, end))
    for candle in candles[:-1] if isinstance(candles, list) else ():
        if not isinstance(candle, list) or len(candle) != 8:
            continue
        timestamp, close, trades = candle[0], candle[4], candle[7]
        if (type(timestamp) is not int or not first_second <= timestamp <= last_second or timestamp % DAY_SECONDS
                or type(trades) is not int or trades <= 0 or not isinstance(close, str)
                or not PRICE.fullmatch(close)):
            continue
        rate = Decimal(close)
        if valid_rate(rate):
            day = date.fromordinal(EPOCH.toordinal() + timestamp // DAY_SECONDS)
            remember_rate(rates, day.isoformat(), rate)
    return {code: rates}


def start_with_allowance(day, allowance):
    return date.fromordinal(max(date.min.toordinal(), date.fromisoformat(day).toordinal() - allowance))


def fiat_windows(days):
    days = tuple(days)
    first = start_with_allowance(min(days), FIAT_MAX_AGE).toordinal()
    last = date.fromisoformat(max(days)).toordinal()
    return [(date.fromordinal(begin), date.fromordinal(min(begin + FIAT_WINDOW_DAYS - 1, last)))
            for begin in range(first, last + 1, FIAT_WINDOW_DAYS)]


def historical_rates(days):
    if not days:
        return {}
    fiat = days.keys() - KRAKEN_PAIRS.keys()
    crypto = days.keys() & KRAKEN_PAIRS.keys()
    windows = fiat_windows(day for code in fiat for day in days[code]) if fiat else []
    history = {code: {} for code in days}
    with ThreadPoolExecutor(max_workers=min(8, len(crypto) + len(windows))) as pool:
        requests = [pool.submit(crypto_rates, code, start_with_allowance(min(days[code]), CRYPTO_MAX_AGE),
                                date.fromisoformat(max(days[code]))) for code in crypto]
        requests.extend(pool.submit(fiat_rates, fiat, start, end) for start, end in windows)
        for request in requests:
            for code, rates in request.result().items():
                history[code].update(rates)
    return history


def observed_rates(days, history):
    result = {}
    for code, requested in days.items():
        series = history[code]
        observations = sorted(series)
        allowance = CRYPTO_MAX_AGE if code in KRAKEN_PAIRS else FIAT_MAX_AGE
        for day in requested:
            index = bisect_right(observations, day) - 1
            if index < 0 or observations[index] < start_with_allowance(day, allowance).isoformat():
                continue
            rate = series[observations[index]]
            if rate is not None:
                result[code, day] = rate
    return result


def convert_expense_periods(periods):
    periods = tuple([dict(row) for row in period] for period in periods)
    days = defaultdict(set)
    for period in periods:
        for row in period:
            if row["currency"] != "USD":
                days[row["currency"]].add(row["date"])
    history = historical_rates(days)
    converted = []
    with localcontext(prec=80, rounding=ROUND_HALF_UP):
        rates = observed_rates(days, history)
        for period in periods:
            total, categories, missing = Decimal(0), defaultdict(Decimal), set()
            for row in period:
                code = row["currency"]
                rate = Decimal(1) if code == "USD" else rates.get((code, row["date"]))
                if rate is None:
                    missing.add(code)
                    continue
                amount = Decimal(row["amount"])
                value = amount * rate if code in KRAKEN_PAIRS else amount / rate
                total += value
                categories[row.get("category") or "other"] += value
            converted.append((total, categories, missing))
    return converted


def usd_spending(current, previous):
    (current_total, categories, current_missing), (previous_total, previous_categories, previous_missing) = (
        convert_expense_periods((current, previous))
    )
    missing_codes = current_missing | previous_missing
    with localcontext(prec=80, rounding=ROUND_HALF_UP):
        percent = ((current_total - previous_total) / previous_total * 100) if previous_total and not missing_codes else None
        monthly = [{"currency": "USD", "current": format(current_total, ".2f"),
                    "previous": format(previous_total, ".2f"),
                    "change_percent": None if percent is None else format(percent, ".2f")}] if categories or previous_categories else []
        return {"monthly": monthly, "fx_missing": sorted(missing_codes),
                "change_percent_precise": None if percent is None else format(percent, "f"),
                "fx_missing_current": sorted(current_missing), "fx_missing_previous": sorted(previous_missing),
                "categories": [{"category": category, "currency": "USD", "amount": format(amount, ".2f")}
                               for category, amount in sorted(categories.items())]}


def unavailable_usd_rates(currencies, english):
    missing = ", ".join(sorted(currencies))
    return (f"I don't have verified rates for {missing}, so I can't calculate the full total in US dollars." if english else
            f"Me faltan tasas verificadas de {missing} para calcular el total en dólares.")
