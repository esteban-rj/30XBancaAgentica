import hashlib
import json
import re
from decimal import Decimal, InvalidOperation


SYMBOL = re.compile(r"[A-Z0-9]{2,12}")
AMOUNT = re.compile(r"-?(?:0|[1-9][0-9]{0,35})(?:\.[0-9]{1,18})?")
PROVIDER_NUMBER = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?")


def pairing_digest(sender, bearer):
    return hashlib.sha256(f"30x-belo-v1:{sender}:{bearer}".encode("ascii")).hexdigest()


def normalize_balances(rows):
    if not isinstance(rows, list) or len(rows) > 40:
        raise ValueError("Invalid balance list.")
    result = []
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"currency", "amount"}:
            raise ValueError("Invalid balance row.")
        currency, amount = row["currency"], row["amount"]
        if (not isinstance(currency, str) or not SYMBOL.fullmatch(currency) or currency.isdigit() or currency in seen
                or not isinstance(amount, str) or not AMOUNT.fullmatch(amount)):
            raise ValueError("Invalid currency or amount.")
        seen.add(currency)
        result.append({"currency": currency, "amount": amount})
    return result


def positive_balance_symbols(rows):
    return sorted(row["currency"] for row in normalize_balances(rows) if Decimal(row["amount"]) > 0)


def provider_amount(value):
    if isinstance(value, bool) or not isinstance(value, (Decimal, str, int)) or len(str(value)) > 80:
        raise ValueError("Unsupported balance amount.")
    if not PROVIDER_NUMBER.fullmatch(str(value)):
        raise ValueError("Invalid balance amount.")
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        raise ValueError("Invalid balance amount.") from None
    if not number.is_finite() or number.adjusted() > 35 or number.as_tuple().exponent < -18:
        raise ValueError("Unsupported balance precision.")
    return format(number, "f") if number else "0"


def balances_from_mcp(reply):
    if not isinstance(reply, dict) or reply.get("isError", False) is not False:
        raise ValueError("Failed balance response.")
    if "structuredContent" in reply:
        payload = reply["structuredContent"]
    else:
        content = reply.get("content")
        if (not isinstance(content, list) or len(content) != 1 or not isinstance(content[0], dict)
                or content[0].get("type") != "text" or not isinstance(content[0].get("text"), str)):
            raise ValueError("Expected a structured balance result.")
        try:
            payload = json.loads(content[0]["text"], parse_float=Decimal)
        except (ValueError, RecursionError):
            raise ValueError("Expected JSON balance data.") from None
    if isinstance(payload, dict) and "balances" not in payload:
        payload = payload.get("data")
    rows = payload.get("balances") if isinstance(payload, dict) else payload
    if not isinstance(rows, list) or len(rows) > 40:
        raise ValueError("Unsupported balance list.")
    result = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Unsupported balance row.")
        if "currencyCode" in row and "available" in row:
            symbol = row["currencyCode"]
            if not isinstance(symbol, str) or not symbol.isascii():
                raise ValueError("Unsupported currency code.")
            result.append({"currency": symbol.upper(), "amount": provider_amount(row["available"])})
            continue
        currency = row.get("currency")
        if isinstance(currency, dict):
            currency = currency.get("code")
        amounts = [provider_amount(row[name]) for name in ("balance", "total", "amount") if name in row]
        if not amounts or len({Decimal(amount) for amount in amounts}) != 1:
            raise ValueError("Missing or conflicting balance amount.")
        result.append({"currency": currency, "amount": amounts[0]})
    return normalize_balances(result)
