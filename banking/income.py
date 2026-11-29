import hashlib
import hmac
import re
from decimal import Decimal, localcontext

from . import belo
from .belo_capabilities import arguments_for, currency, instant, object_value, positive, reference, sequence, text_value, vault_id


HISTORY = "belo_list_transactions"
VAULTS = "belo_list_vaults"
PAGE_SIZE = 50


def settled_deposits(token, message):
    args = arguments_for(HISTORY, {"from": message["from"], "to": message["to"], "page": message["page"],
                                   "type": "deposit", "limit": PAGE_SIZE})
    start, end = instant(args["from"]), instant(args["to"])
    payload = belo.call_advertised(token, HISTORY, args, mode="read")
    pagination = payload.get("pagination")
    if not isinstance(pagination, dict) or pagination.get("currentPage") != args["page"]:
        raise ValueError("Invalid deposit history page.")
    next_page = pagination["nextPage"]
    if next_page is not None and (type(next_page) is not int or next_page != args["page"] + 1):
        raise ValueError("Invalid deposit history cursor.")
    deposits = []
    for row in sequence(payload.get("data"), PAGE_SIZE):
        if not isinstance(row, dict) or row.get("type") != "deposit" or row.get("status") != "success":
            continue
        try:
            if not start < instant(row.get("createdAt")) <= end:
                continue
            amount = positive(row.get("amount"))
            unit = currency(row.get("currency"))
            identifier = reference(row.get("id"))
        except ValueError:
            continue
        deposits.append((hashlib.sha256(identifier.encode("ascii")).digest(), amount, unit))
    return deposits, next_page


def income_page(token, message):
    if message.keys() != {"op", "from", "to", "page"}:
        raise ValueError("Invalid deposit history request.")
    deposits, next_page = settled_deposits(token, message)
    return {"deposits": [key.hex() for key, _, _ in deposits], "next": next_page}


def income_share(token, message):
    if (message.keys() != {"op", "from", "to", "page", "scope", "event", "share"}
            or type(message["share"]) is not int or not 1 <= message["share"] <= 100
            or not all(isinstance(message[field], str) and re.fullmatch(r"[0-9a-f]{64}", message[field])
                       for field in ("scope", "event"))):
        raise ValueError("Invalid deposit share request.")
    scope = bytes.fromhex(message["scope"])
    deposits, _ = settled_deposits(token, message)
    for key, amount, unit in deposits:
        if hmac.compare_digest(hmac.digest(scope, key, "sha256").hex(), message["event"]):
            with localcontext() as context:
                context.prec = 60
                share = format(Decimal(amount) * message["share"] / 100, "f")
            return {"amount": share.rstrip("0").rstrip(".") if "." in share else share, "currency": unit}
    return {}


def analytics_page(token, message):
    if message.keys() != {"op", "from", "to", "page"}:
        raise ValueError("Invalid analytics history request.")
    args = arguments_for(HISTORY, {"from": message["from"], "to": message["to"], "page": message["page"],
                                   "limit": PAGE_SIZE})
    start, end = instant(args["from"]), instant(args["to"])
    payload = belo.call_advertised(token, HISTORY, args, mode="read")
    pagination = payload.get("pagination")
    if not isinstance(pagination, dict) or pagination.get("currentPage") != args["page"]:
        raise ValueError("Invalid analytics history page.")
    next_page = pagination["nextPage"]
    if next_page is not None and (type(next_page) is not int or next_page != args["page"] + 1):
        raise ValueError("Invalid analytics history cursor.")
    transactions = []
    directions = {"deposit": "income", "withdrawal": "expense", "pix_payout": "expense", "swap": "exchange"}
    for row in sequence(payload.get("data"), PAGE_SIZE):
        if not isinstance(row, dict) or row.get("status") != "success":
            continue
        created = instant(row.get("createdAt"))
        if not start <= created <= end:
            continue
        kind = row.get("type")
        direction = directions.get(kind, "other")
        if kind == "transfer" and isinstance(row.get("direction"), str):
            direction = {"incoming": "income", "credit": "income", "outgoing": "expense",
                         "debit": "expense"}.get(row["direction"].casefold(), "other")
        if row.get("amount") is None or row.get("currency") is None:
            continue
        transactions.append({"id": hashlib.sha256(reference(row.get("id")).encode("ascii")).hexdigest(),
                             "date": created.date().isoformat(), "occurred_at": created.isoformat(), "amount": positive(row["amount"]),
                             "currency": currency(row["currency"]), "direction": direction,
                             "category": kind if kind in (*directions, "transfer") else "other"})
    return {"transactions": transactions, "next": next_page}


def matching_vaults(token, unit):
    payload = belo.call_advertised(token, VAULTS, {"currencyCode": unit}, mode="read")
    return projected_vaults(payload, unit)


def projected_vaults(payload, unit):
    vaults = {}
    for item in sequence(object_value(payload).get("data")):
        row = object_value(item)
        if currency(row.get("currencyCode")).casefold() != unit.casefold():
            continue
        identifier = vault_id(row.get("id"))
        name = text_value(object_value(row.get("details")).get("name"))
        if identifier in vaults:
            raise ValueError("Duplicate vault reference.")
        vaults[identifier] = name
    return [{"id": key, "name": vaults[key]} for key in sorted(vaults, key=int)]
