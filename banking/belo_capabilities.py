import re
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal

from .balance_data import AMOUNT


UUID = re.compile(r"(?:[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}|"
                  r"00000000-0000-0000-0000-000000000000|ffffffff-ffff-ffff-ffff-ffffffffffff)", re.I)
CONTACT_ID = re.compile(r"[0-9a-f]{24}", re.I)
VAULT_ID = re.compile(r"[1-9][0-9]{0,18}")
SYMBOL = re.compile(r"[A-Za-z][A-Za-z0-9]{0,19}")
DATETIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,9})?"
                      r"(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])")
LINK = re.compile(r"://|www\.|\b(?:javascript|mailto|data):", re.I)
BARE_LINK = re.compile(r"\b(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}\b")
TYPES = ("deposit", "withdrawal", "swap", "transfer", "pix_payout")
TRANSFER_TYPES = ("BITCOIN", "BITCOIN_LIGHTNING", "ETHEREUM", "TRON", "POLYGON", "OPTIMISM", "ARBITRUM_ONE",
                  "BSC", "SOLANA", "PLASMA", "BASE", "STELLAR", "AVALANCHE", "CVU", "CBU", "ALIAS", "QR",
                  "BELOTAG", "EMAIL", "USER", "DEPAY_QR")
CONTACT_TYPES = ("BELOTAG", "CBU", "CVU", "ALIAS", "CBU_USD", "ALIAS_USD", "BANK_ACCOUNT", "PIX", "BREB",
                 "ACH", "SEPA", "INTERNATIONAL_ACCOUNT", "BITCOIN", "BITCOIN_P2PKH", "BITCOIN_P2SH",
                 "BITCOIN_BECH32", "BITCOIN_LIGHTNING", "ETHEREUM", "ETHEREUM_ENS", "TRON", "POLYGON",
                 "OPTIMISM", "ARBITRUM_ONE", "BSC", "STELLAR", "SOLANA", "BASE", "AVALANCHE", "PLASMA")
SIDES = ("BUY", "SELL")
PREVIEWS = frozenset(("belo_preview_transfer", "belo_preview_pix_payout", "belo_preview_swap"))
READ_LIMIT = 3700


def object_value(value):
    if not isinstance(value, dict):
        raise ValueError("Invalid belo object.")
    return value


def sequence(value, limit=100):
    if not isinstance(value, list) or len(value) > limit:
        raise ValueError("Invalid belo list.")
    return value


def exact(value, pattern):
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ValueError("Invalid belo field.")
    return value


def number(value, *, minimum=Decimal("0")):
    value = exact(value, AMOUNT)
    if Decimal(value) < minimum:
        raise ValueError("Invalid belo amount.")
    return value


def positive(value):
    value = number(value)
    if not Decimal(value):
        raise ValueError("Use a positive amount.")
    return value


def currency(value, *, minimum=1, maximum=20):
    value = exact(value, SYMBOL)
    if not minimum <= len(value) <= maximum:
        raise ValueError("Invalid belo currency.")
    return value


def reference(value):
    return exact(value, UUID).lower()


def contact_id(value):
    return exact(value, CONTACT_ID).lower()


def vault_id(value):
    return exact(value, VAULT_ID)


def instant(value):
    value = exact(value, DATETIME)
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def text_value(value, *, limit=100, allow_domain=False):
    if (not isinstance(value, str) or not 1 <= len(value) <= limit or value != value.strip()
            or not value.isprintable() or LINK.search(value) or any(char in "<>`" for char in value)
            or (not allow_domain and BARE_LINK.search(value))):
        raise ValueError("Invalid belo display field.")
    return value


def address(value):
    value = text_value(value, limit=1024, allow_domain=True)
    return exact(value, re.compile(r"[ -~]+"))


def pair(value):
    if not isinstance(value, str) or value.count("/") != 1:
        raise ValueError("Invalid trading pair.")
    base, quote = value.split("/")
    if currency(base).casefold() == currency(quote).casefold():
        raise ValueError("Use distinct currencies.")
    return value


def require_choice(value, choices):
    if value not in choices:
        raise ValueError("Invalid belo option.")
    return value


def bounded_integer(value, maximum):
    if type(value) is not int or not 1 <= value <= maximum:
        raise ValueError("Invalid belo page or limit.")
    return value


def string_field(check, description, **schema):
    return check, {"type": "string", "description": description, **schema}


def option_field(choices, description):
    return string_field(lambda value: require_choice(value, choices), description, enum=list(choices))


def integer_field(maximum):
    return lambda value: bounded_integer(value, maximum), {"type": "integer", "minimum": 1, "maximum": maximum}


CURRENCY = string_field(currency, "Exact currency code, such as USDT or ARGt.", minLength=1, maxLength=20)
ADDRESS = string_field(address, "Exact destination or Pix key supplied by the user.", minLength=1, maxLength=1024)
POSITIVE = string_field(positive, "Exact positive decimal amount. Use a dot as the decimal separator.", maxLength=55)
CONTACT = string_field(contact_id, "Contact ID from the linked account's contact list.", pattern="^[0-9a-fA-F]{24}$")
VAULT = string_field(vault_id, "Vault ID from the linked account's vault list.", pattern="^[1-9][0-9]{0,18}$")
TRANSACTION = string_field(reference, "Transaction UUID from the movement list or owner receipt.", format="uuid")
PAIR = string_field(pair, "Exact base/quote trading pair, such as USDT/ARGt.", maxLength=41)
DATE = string_field(lambda value: instant(value).isoformat().replace("+00:00", "Z"),
                    "ISO-8601 date and time with its timezone.", format="date-time")
FILTER_ASSET = string_field(lambda value: currency(value, minimum=2, maximum=16), "Movement currency filter.",
                            minLength=2, maxLength=16)


TOOLS = {
    "belo_get_deposit_addresses": ("deposits:read", "Show the linked account's deposit addresses and networks.",
                                   (), {"currency": CURRENCY}),
    "belo_list_transactions": ("transactions:read", "List movements in the linked belo account.",
                               (), {"page": integer_field(9007199254740991), "limit": integer_field(100),
                                    "type": option_field(TYPES, "Movement type."), "from": DATE, "to": DATE,
                                    "currency": FILTER_ASSET}),
    "belo_get_transaction": ("transactions:read", "Read the status and receipt of a specific movement.",
                             ("transactionId",), {"transactionId": TRANSACTION}),
    "belo_list_contacts": ("contacts:read", "List saved contacts or search by name. Ask the user to resolve ambiguous contacts.",
                           (), {"addressType": option_field(CONTACT_TYPES, "Contact address type."),
                                "search": string_field(text_value, "Part of a contact name or nickname.", maxLength=100)}),
    "belo_get_contact": ("contacts:read", "Read a saved contact using its contact ID.",
                         ("contactId",), {"contactId": CONTACT}),
    "belo_list_vaults": ("vaults:read", "List the linked account's savings vaults and their yield rates.",
                        (), {"currencyCode": CURRENCY}),
    "belo_get_vault": ("vaults:read", "Read one savings vault and its accrued yield.",
                       ("vaultId",), {"vaultId": VAULT}),
    "belo_find_pix_recipient": ("pix:read", "Identify the owner of an exact Pix key supplied by the user.",
                                ("address",), {"address": ADDRESS}),
    "belo_get_pix_payout_price": ("pix:read", "Read the indicative Pix exchange price, optionally for a BRL amount.",
                                 (), {"brlAmount": POSITIVE}),
    "belo_get_transfer_networks": ("transfers:read", "Check supported transfer networks, limits and fees for a currency.",
                                   ("currency",), {"currency": CURRENCY}),
    "belo_preview_transfer": ("transfers:initiate", "Prepare a transfer quote for owner review using the exact address, "
                              "network, currency and amount supplied by the user. Check available networks before an on-chain send.",
                              ("address", "addressType", "quoteAmount", "currency"),
                              {"address": ADDRESS, "addressType": option_field(TRANSFER_TYPES, "Destination network or rail."),
                               "quoteAmount": POSITIVE, "currency": CURRENCY, "quoteCurrency": CURRENCY}),
    "belo_preview_pix_payout": ("pix:write", "Prepare a Pix payout quote for owner review using the exact key and amount in BRL.",
                               ("address", "amount"), {"address": ADDRESS, "amount": POSITIVE}),
    "belo_preview_swap": ("swaps:execute", "Prepare an exchange quote for owner review with both currency legs. "
                          "The direction BUY or SELL is relative to the base currency.",
                          ("pairCode", "quoteAmount", "quoteCurrency", "type"),
                          {"pairCode": PAIR, "quoteAmount": POSITIVE, "quoteCurrency": CURRENCY,
                           "type": option_field(SIDES, "Direction relative to the base currency.")}),
}
CAPABILITIES = {name: spec[0] for name, spec in TOOLS.items()}


def tool_spec(name):
    if not isinstance(name, str) or name not in TOOLS:
        raise ValueError("Unsupported belo capability.")
    return TOOLS[name]


def descriptor(name):
    _, description, required, fields = tool_spec(name)
    return {"name": name, "description": description, "inputSchema": {"type": "object",
            "properties": {field: deepcopy(schema) for field, (_, schema) in fields.items()},
            "required": list(required), "additionalProperties": False}}


def arguments_for(name, args):
    _, _, required, fields = tool_spec(name)
    if not isinstance(args, dict) or not set(required) <= args.keys() <= fields.keys():
        raise ValueError("Unexpected belo arguments.")
    result = {key: fields[key][0](value) for key, value in args.items()}
    if name == "belo_list_transactions" and {"from", "to"} <= result.keys():
        if instant(result["from"]) > instant(result["to"]):
            raise ValueError("Movement dates must be in order.")
    if name == "belo_preview_swap":
        if result["quoteCurrency"].casefold() not in {item.casefold() for item in result["pairCode"].split("/")}:
            raise ValueError("The amount currency must belong to the swap pair.")
    return result


def funds(value, unit):
    value = exact(value, AMOUNT)
    return f"{value} {currency(unit)}"


def optional_name(value):
    if value is None:
        return None
    return text_value(value)


def date_label(value):
    return instant(value).strftime("%Y-%m-%d %H:%M UTC")


def bounded_summary(title, lines, *, footer=None, subtotal=None):
    result = [title]
    count = 0
    for line in lines:
        if len(line) > 2000 or len("\n".join(result)) + len(line) + 140 > READ_LIMIT:
            break
        result.append(line)
        count += 1
    if not lines:
        result.append("belo no devolvió resultados para esta consulta.")
    elif count < len(lines):
        result.append(f"Se muestran {count} de {len(lines)} resultados recibidos.")
    if subtotal:
        result.append(subtotal)
    if footer:
        result.append(footer)
    return "\n".join(result)


def deposit_line(raw):
    row = object_value(raw)
    destination = text_value(row.get("value"), limit=1024)
    return f'{currency(row.get("currencyCode"))} · {text_value(row.get("network"))}\n{destination}'


def transaction_line(raw, *, detail=False):
    row = object_value(raw)
    movement_id = reference(row.get("id"))
    kind = text_value(row.get("type"), limit=32)
    state = text_value(row.get("status"), limit=32)
    when = date_label(row.get("createdAt"))
    labels = {"deposit": "Depósito", "withdrawal": "Retiro", "swap": "Cambio", "transfer": "Transferencia",
              "pix_payout": "Pago Pix"}
    states = {"pending": "pendiente", "success": "completada", "failed": "fallida",
              "awaiting_approval": "esperando aprobación"}
    headline = f"{labels.get(kind, kind)} · {states.get(state, state)} · {when}"
    if row.get("amount") is not None and row.get("currency") is not None:
        headline += " · " + funds(row["amount"], row["currency"])
    result = [headline, f"Referencia {movement_id}"]
    if detail:
        approval = row.get("approval")
        if approval:
            approval = object_value(approval)
            status = text_value(approval.get("status"), limit=32)
            labels = {"awaiting": "pendiente", "approved": "aceptada", "rejected": "rechazada", "expired": "vencida"}
            result.append("Aprobación en belo · " + labels.get(status, status))
            if approval.get("expiresAt"):
                result.append("Vencimiento · " + date_label(approval["expiresAt"]))
        receipt = row.get("receipt")
        if receipt:
            receipt = object_value(receipt)
            if receipt.get("counterparty"):
                name = optional_name(object_value(receipt["counterparty"]).get("name"))
                if name:
                    result.append("Contraparte · " + name)
            if receipt.get("network"):
                result.append("Red · " + text_value(receipt["network"]))
            for label, value, unit in (("Importe neto", "netAmount", "netCurrency"),
                                       ("Comisión", "fee", "feeCurrency"), ("Impuestos", "taxes", "taxCurrency")):
                if receipt.get(value) is not None and receipt.get(unit) is not None:
                    result.append(f"{label} · " + funds(receipt[value], receipt[unit]))
            for debit in sequence(receipt.get("debits", []), limit=12):
                debit = object_value(debit)
                result.append("Débito · " + funds(debit.get("amount"), debit.get("currency")))
            conversion = receipt.get("conversion")
            if conversion:
                conversion = object_value(conversion)
                if conversion.get("pairCode") and conversion.get("price") is not None:
                    base, quote = pair(conversion["pairCode"]).split("/")
                    result.append(f'Tipo de cambio · 1 {base} ≈ {positive(conversion["price"])} {quote}')
    return "\n".join(result)


def contact_line(raw, *, detail=False):
    row = object_value(raw)
    name = optional_name(row.get("nickname")) or optional_name(row.get("name")) or "Contacto"
    contact = contact_id(row.get("id"))
    lines = [f"{name} · ID {contact}"]
    for raw_account in sequence(row.get("accounts", []), limit=30):
        if not detail:
            break
        account = object_value(raw_account)
        for raw_address in sequence(account.get("addresses", []), limit=30):
            target = object_value(raw_address)
            kind = text_value(target.get("addressType"), limit=32)
            identifier = target.get("address")
            if isinstance(identifier, str) and len(identifier) >= 8:
                suffix = identifier[-4:]
                if re.fullmatch(r"[A-Za-z0-9]{4}", suffix):
                    kind += f" · terminación {suffix}"
            lines.append(kind)
            if len(lines) == 9:
                return "\n".join(lines)
    return "\n".join(lines)


def rate_label(value):
    if not isinstance(value, str) or not value.endswith("%"):
        raise ValueError("Invalid belo yield rate.")
    return number(value.removesuffix("%")) + "%"


def vault_line(raw, *, detail=False):
    row = object_value(raw)
    info = object_value(row.get("details"))
    name = text_value(info.get("name"))
    unit = currency(row.get("currencyCode"))
    yield_active = row.get("isYieldActive")
    if type(yield_active) is not bool:
        raise ValueError("Invalid belo yield status.")
    headline = f'{name} · {funds(row.get("balance"), unit)} · ID {vault_id(row.get("id"))}'
    lines = [headline, ("Tasa anual · " + rate_label(row.get("rate"))) if yield_active else "Sin rendimiento activo"]
    if info.get("goalAmount") is not None:
        lines.append("Meta · " + funds(info["goalAmount"], unit))
    if detail:
        earned = object_value(row.get("earned"))
        for title, field in (("Rendimiento acumulado", "total"), ("Hoy", "today"), ("Ayer", "yesterday"),
                             ("Esta semana", "week"), ("Este mes", "month"), ("Este año", "year")):
            lines.append(f"{title} · " + funds(earned.get(field), unit))
    return "\n".join(lines)


def pix_recipient_line(raw):
    row = object_value(raw)
    name = optional_name(row.get("name")) or "Nombre sin informar"
    rail = text_value(row.get("addressType"), limit=32)
    return f"{name} · {rail}"


def transfer_networks(payload):
    unit = currency(payload.get("currency"))
    result = []
    for raw in sequence(payload.get("networks"), limit=40):
        row = object_value(raw)
        network = text_value(row.get("addressType"), limit=32)
        available = row.get("available")
        if type(available) is not bool:
            raise ValueError("Invalid network availability.")
        if available:
            minimum = number(row.get("minAmount"))
            maximum = number(row.get("maxAmount"))
            fee = number(row.get("fee"))
            result.append(f"{network} · mínimo {minimum} · máximo {maximum} · comisión {fee} {unit}")
        else:
            result.append(f"{network} · red no disponible")
    return bounded_summary(f"Redes de transferencia · {unit}", result)


def render_read(name, payload):
    tool_spec(name)
    if name in PREVIEWS:
        raise ValueError("A quote needs owner review.")
    payload = object_value(payload)
    if name == "belo_get_transfer_networks":
        return transfer_networks(payload)
    if name == "belo_get_pix_payout_price":
        base, quote = pair(payload.get("pairCode")).split("/")
        return f'Tipo de cambio Pix indicativo · 1 {base} ≈ {positive(payload.get("price"))} {quote}'
    responses = {
        "belo_get_deposit_addresses": ("Direcciones de depósito", deposit_line),
        "belo_list_transactions": ("Movimientos en belo", transaction_line),
        "belo_list_contacts": ("Contactos de belo", contact_line),
        "belo_list_vaults": ("Bóvedas de belo", vault_line),
        "belo_find_pix_recipient": ("Titular de la clave Pix", pix_recipient_line),
    }
    details = {
        "belo_get_transaction": ("Movimiento en belo", transaction_line),
        "belo_get_contact": ("Contacto de belo", contact_line),
        "belo_get_vault": ("Bóveda de belo", vault_line),
    }
    if name in details:
        title, renderer = details[name]
        return bounded_summary(title, [renderer(payload, detail=True)])
    title, renderer = responses[name]
    items = [renderer(item) for item in sequence(payload.get("data"))]
    footer = subtotal = None
    if name == "belo_list_transactions":
        pagination = object_value(payload.get("pagination"))
        page = pagination.get("nextPage")
        if page is not None:
            footer = f"Siguiente página · {bounded_integer(page, 9007199254740991)}"
        total = pagination.get("total")
        if type(total) is not int or not 0 <= total <= 9007199254740991 or total < len(items):
            raise ValueError("Invalid movement count.")
        subtotal = f"Total de movimientos que coinciden · {total}"
    return bounded_summary(title, items, footer=footer, subtotal=subtotal)


def same_amount(actual, expected):
    if Decimal(positive(actual)) != Decimal(positive(expected)):
        raise ValueError("The belo quote terms differ from the request.")


def payout_costs(payload):
    debits = sequence(payload.get("debits"), limit=12)
    if not debits:
        raise ValueError("The belo quote must identify the debited balances.")
    costs = []
    for raw in debits:
        row = object_value(raw)
        costs.append(["Descuento del balance", funds(positive(row.get("amount")), row.get("currency"))])
    fee = number(payload.get("fee"))
    if payload.get("feeCurrency") is not None:
        fee = funds(fee, payload["feeCurrency"])
    elif Decimal(fee):
        fee += " · moneda sin informar"
    costs.append(["Comisión informada", fee])
    rate = payload.get("exchangeRate")
    if rate is not None:
        rate = object_value(rate)
        base, quote = currency(rate.get("base")), currency(rate.get("quote"))
        costs.append(["Tipo de cambio", f'1 {base} ≈ {positive(rate.get("rate"))} {quote}'])
    return costs


def transfer_details(args, payload):
    unit = currency(payload.get("currency"))
    target = address(payload.get("address"))
    rail = require_choice(payload.get("addressType"), TRANSFER_TYPES)
    if target != args["address"] or rail != args["addressType"] or unit.casefold() != args["currency"].casefold():
        raise ValueError("The belo quote destination or currency differs from the request.")
    received = positive(payload.get("amount"))
    denomination = args.get("quoteCurrency", args["currency"])
    if denomination.casefold() == unit.casefold():
        same_amount(received, args["quoteAmount"])
    details = [["Monto a transferir", funds(received, unit)], ["Destino", target], ["Red o vía", rail]]
    if denomination.casefold() != unit.casefold():
        details.append(["Importe solicitado", funds(args["quoteAmount"], denomination)])
    return details + payout_costs(payload)


def pix_details(args, payload):
    target = address(payload.get("address"))
    if target != args["address"]:
        raise ValueError("The Pix destination differs from the request.")
    same_amount(payload.get("brlAmount"), args["amount"])
    name = text_value(payload.get("recipientName"))
    return [["Monto a pagar", funds(payload["brlAmount"], "BRL")], ["Destinatario", name], ["Clave Pix", target]] + payout_costs(payload)


def swap_details(args, payload):
    base, quote = pair(payload.get("pairCode")).split("/")
    side = require_choice(payload.get("type"), SIDES)
    expected_pair = args["pairCode"].split("/")
    if [base.casefold(), quote.casefold()] != [item.casefold() for item in expected_pair] or side != args["type"]:
        raise ValueError("The belo exchange pair or direction differs from the request.")
    base_amount = positive(payload.get("baseAmount"))
    quote_amount = positive(payload.get("quoteAmount"))
    same_amount(base_amount if args["quoteCurrency"].casefold() == base.casefold() else quote_amount, args["quoteAmount"])
    base_leg, quote_leg = funds(base_amount, base), funds(quote_amount, quote)
    debit, credit = (quote_leg, base_leg) if side == "BUY" else (base_leg, quote_leg)
    price = f'1 {base} ≈ {positive(payload.get("price"))} {quote}'
    return [["Descuento del balance", debit], ["Monto a recibir", credit], ["Tipo de cambio", price],
            ["Comisión", "Sin desglose separado en la cotización"]]


def preview_details(name, args, payload):
    args = arguments_for(name, args)
    payload = object_value(payload)
    renderers = {"belo_preview_transfer": transfer_details, "belo_preview_pix_payout": pix_details,
                 "belo_preview_swap": swap_details}
    if name not in renderers:
        raise ValueError("Unsupported belo quote.")
    operation_id = reference(payload.get("id"))
    expire = instant(payload.get("expiresAt"))
    if expire <= datetime.now(timezone.utc):
        raise ValueError("The belo quote has expired.")
    details = renderers[name](args, payload)
    return {"id": operation_id, "operation": name, "expires_at": expire.isoformat().replace("+00:00", "Z"),
            "details": details}
