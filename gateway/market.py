import calendar
import json
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from http.client import HTTPException
from urllib.parse import urlencode
from urllib.request import urlopen

from .spoken_numbers import spoken_percent


CHART_HOME = "https://www.tradingview.com/chart/"
LISTINGS = {
    ("BTC", "USD"): "COINBASE:BTCUSD", ("ETH", "USD"): "COINBASE:ETHUSD",
    ("SOL", "USD"): "COINBASE:SOLUSD", ("USDT", "USD"): "COINBASE:USDTUSD",
    ("USDC", "USD"): "KRAKEN:USDCUSD", ("BTC", "USDT"): "BINANCE:BTCUSDT",
    ("ETH", "USDT"): "BINANCE:ETHUSDT", ("USDC", "USDT"): "BINANCE:USDCUSDT",
    ("USDT", "COP"): "BINANCE:USDTCOP", ("USDT", "ARS"): "BINANCE:USDTARS",
    ("USDT", "BRL"): "BINANCE:USDTBRL", ("USD", "ARS"): "FX_IDC:USDARS",
    ("USD", "COP"): "FX_IDC:USDCOP",
}
CHART_URLS = {pair: CHART_HOME + "?" + urlencode({"symbol": listing}) for pair, listing in LISTINGS.items()}
CHART_LINK = re.compile("^(" + "|".join(re.escape(url) for url in (*CHART_URLS.values(), CHART_HOME)) + ")$", re.M)
ECB_CURRENCIES = frozenset("AUD BRL CAD CHF CNY CZK DKK EUR GBP HKD HUF IDR ILS INR ISK JPY KRW MXN MYR NOK NZD PHP PLN RON SEK SGD THB TRY USD ZAR".split())
BCRA_CURRENCIES = frozenset("AUD AWG BOB BRL CAD CHF CLP CNH CNY COP CZK DKK EUR GBP HKD ILS INR JPY NIO NOK NZD PEN PYG RSD RUB SEK SGD TRY USD UYU VND XDR ZAR".split())
PERIODS = {
    "current": ("último dato publicado", "latest published observation"),
    "1d": ("último día", "past day"), "7d": ("últimos 7 días", "past 7 days"),
    "1m": ("último mes", "past month"), "3m": ("últimos 3 meses", "past 3 months"),
    "6m": ("últimos 6 meses", "past 6 months"), "1y": ("último año", "past year"),
    "ytd": ("desde el cierre del año anterior", "since the previous year-end"),
}
DATE_RANGE = r"[0-9]{4}-[0-9]{2}-[0-9]{2}/[0-9]{4}-[0-9]{2}-[0-9]{2}"
CURRENCY_NAMES = {
    "ARS": ("el peso argentino", "the Argentine peso"), "COP": ("el peso colombiano", "the Colombian peso"),
    "USD": ("el dólar estadounidense", "the US dollar"), "EUR": ("el euro", "the euro"),
    "BRL": ("el real brasileño", "the Brazilian real"), "MXN": ("el peso mexicano", "the Mexican peso"),
    "GBP": ("la libra esterlina", "the British pound"), "JPY": ("el yen japonés", "the Japanese yen"),
}
TICKER = r"[A-Z0-9]{2,12}"
MARKET_PARAMETERS = {"type": "object", "properties": {
        "base": {"type": "string", "pattern": "^" + TICKER + "$", "description": "Asset being priced."},
        "quote": {"type": "string", "pattern": "^" + TICKER + "$", "description": "Currency per one base unit."},
        "period": {"type": "string", "pattern": "^(" + "|".join(PERIODS) + "|" + DATE_RANGE + ")$",
                   "description": "Use current for a current rate only. Use an ISO date/date range for a custom "
                                  "period. Repeat the same date on each side for a single historical date."},
        "source": {"type": "string", "enum": ["tradingview"],
                   "description": "Specify only when the person explicitly requests the TradingView chart or data."},
        "language": {"type": "string", "enum": ["es", "en"]}},
        "required": ["base", "quote", "period", "language"], "additionalProperties": False}
MARKET_OFFER = {"type": "function", "function": {
    "name": "offer_market_reference", "parameters": MARKET_PARAMETERS,
    "description": "Suggest an optional rate or performance check when the user is considering an exchange "
                   "and has not asked for market data. Ask for consent before any external lookup."}}
MARKET_LOOKUP = {"type": "function", "function": {
    "name": "get_market_reference", "parameters": MARKET_PARAMETERS,
    "description": "Return a verified daily reference rate or historical change directly when the current user "
                   "asks for a specific pair. Use current for an ordinary exchange-rate request. Ask which "
                   "currency is intended for ambiguous pesos or dollars. Do not use for an unsolicited "
                   "suggestion, holdings, transfers or executable quotes."}}


def market_today():
    return datetime.now(timezone(timedelta(hours=-5))).date()


def period_dates(period, today):
    if period == "current":
        return None, today
    if period == "ytd":
        return date(today.year - 1, 12, 31), today
    if period in ("1d", "7d"):
        return today - timedelta(days=int(period[:-1])), today
    if period in ("1m", "3m", "6m", "1y"):
        months = {"1m": 1, "3m": 3, "6m": 6, "1y": 12}[period]
        year, month = divmod(today.year * 12 + today.month - 1 - months, 12)
        day = min(today.day, calendar.monthrange(year, month + 1)[1])
        return date(year, month + 1, day), today
    if not re.fullmatch(DATE_RANGE, period):
        raise ValueError("Unknown market period")
    start, end = map(date.fromisoformat, period.split("/"))
    if start > end or end > today:
        raise ValueError("Invalid historical date range")
    return (None if start == end else start), end


def checked_args(args):
    required = {"base", "quote", "period", "language"}
    if not isinstance(args, dict) or not required <= args.keys() <= required | {"source"}:
        raise ValueError("A market request needs a pair, period and language")
    if not all(isinstance(value, str) for value in args.values()):
        raise ValueError("Invalid market request")
    base, quote = args["base"], args["quote"]
    if (base == quote or args["language"] not in ("es", "en") or args.get("source") not in (None, "tradingview")
            or any(not re.fullmatch(TICKER, value) or value.isdigit() for value in (base, quote))):
        raise ValueError("Invalid market pair or language")
    period_dates(args["period"], market_today())
    return dict(args)


def data_provider(request):
    if request.get("source") == "tradingview":
        return None
    pair = {request["base"], request["quote"]}
    if pair == {"USD", "COP"}:
        return "banrep"
    if "ARS" in pair and pair - {"ARS"} <= BCRA_CURRENCIES:
        return "bcra"
    if pair <= ECB_CURRENCIES:
        return "ecb"
    return None


def source_name(provider, english):
    via = "via" if english else "vía"
    if provider == "bcra":
        return f"Banco Central de la República Argentina (BCRA), {via} Frankfurter"
    if provider == "banrep":
        return f"TRM · Superintendencia Financiera de Colombia (CC BY-SA 4.0), {via} Frankfurter"
    return "European Central Bank via Frankfurter" if english else "Banco Central Europeo vía Frankfurter"


def period_label(period, english):
    if period in PERIODS:
        return PERIODS[period][int(english)]
    start, end = period.split("/")
    return start if start == end else f"{start} – {end}"


def market_offer(args, english=False):
    request = checked_args(args)
    english = english or request["language"] == "en"
    base, quote = request["base"], request["quote"]
    label = f"{base}/{quote} ({period_label(request['period'], english)})"
    provider = data_provider(request)
    if provider:
        source = source_name(provider, english)
        prompt = (f"Shall I check the daily reference rate for {label} using {source}?" if english else
                  f"¿Quieres que consulte la tasa diaria de referencia de {label} con {source}?")
    else:
        prompt = (f"I can share a TradingView chart link for {label}. Would you like the link?" if english else
                  f"Puedo compartirte un enlace para ver {label} en TradingView. ¿Te lo envío?")
    return request, prompt


def read_rate(provider, base, quote, requested):
    query = urlencode({"base": base, "quotes": quote, "date": requested.isoformat()})
    url = f"https://api.frankfurter.dev/v2/providers/{provider}/rates?{query}"
    with urlopen(url, timeout=3) as response:
        content = response.read(2049)
    if len(content) > 2048:
        raise ValueError("Unexpected reference rate response")
    rows = json.loads(content, parse_float=Decimal, parse_int=Decimal)
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        raise ValueError("Missing reference rate")
    row = rows[0]
    if row.get("base") != base or row.get("quote") != quote:
        raise ValueError("Wrong reference pair")
    observed = date.fromisoformat(row["date"])
    rate = row["rate"]
    if (not 0 <= (requested - observed).days <= 7 or not isinstance(rate, Decimal)
            or not rate.is_finite() or not Decimal("1e-12") <= rate <= Decimal("1e12")
            or rate.as_tuple().exponent < -20):
        raise ValueError("Invalid or stale reference observation")
    return observed, rate


def chart_reference(request, english):
    base, quote, period = request["base"], request["quote"], request["period"]
    pair = base, quote
    label = period_label(period, english)
    listing = LISTINGS.get(pair)
    target = period_dates(period, market_today())
    if english:
        location = f"Open {listing}." if listing else f"Search for {base}{quote} and verify the venue and pair."
        timing = ("Read the latest displayed price and its timestamp." if period == "current" else
                  f"Set the chart date range to {label} and compare the endpoints.")
        if period != "current" and target[0] is None:
            timing = f"Go to {label} and check the price for that date."
        return (f"TradingView · {base}/{quote}\n{location} {timing} "
                f"The chart is a market reference. Executable quotes come from belo.\n{CHART_URLS.get(pair, CHART_HOME)}")
    location = f"Abre {listing}." if listing else f"Busca {base}{quote} y verifica el mercado y el par."
    timing = ("Revisa el último precio publicado y su hora." if period == "current" else
              f"Selecciona el período {label} en el gráfico y compara sus extremos.")
    if period != "current" and target[0] is None:
        timing = f"Ve al {label} para consultar el precio de esa fecha."
    return (f"TradingView · {base}/{quote}\n{location} {timing} "
            f"El gráfico es una referencia de mercado. Las cotizaciones para operar se solicitan en belo.\n"
            f"{CHART_URLS.get(pair, CHART_HOME)}")


def spoken_market_reference(request, english, first, end_date, end_rate, start, end):
    base, quote = request["base"], request["quote"]
    offer = "Would you like the breakdown?" if english else "¿Quieres el desglose?"
    if not first:
        rate = format(end_rate, "f")
        return (f"The reference rate on {end_date} was {rate} {quote} per {base}. {offer}" if english else
                f"La tasa de referencia del {end_date} fue de {rate.replace('.', ',')} {quote} por cada {base}. {offer}")
    if first[0] == end_date:
        return (f"Both dates use the same observation from {end_date}, so I can’t measure the change." if english else
                f"Las dos fechas usan el mismo dato publicado el {end_date}, así que no puedo medir el cambio.")
    subject = CURRENCY_NAMES.get(base, (base, base))[english]
    subject = subject[0].upper() + subject[1:]
    against = CURRENCY_NAMES.get(quote, (quote, quote))[english]
    if first[0] != start or end_date != end or request["period"] not in PERIODS:
        timing = f"from {first[0]} to {end_date}" if english else f"entre el {first[0]} y el {end_date}"
    else:
        label = period_label(request["period"], english)
        if request["period"] == "ytd":
            timing = label
        elif english:
            timing = f"over the {label}"
        else:
            timing = ("en los " if label.startswith("últimos") else "en el ") + label
    change = (end_rate - first[1]) * 100 / first[1]
    if change:
        direction = ("rose" if change > 0 else "fell") if english else ("subió" if change > 0 else "cayó")
        movement = f"{direction} {spoken_percent(change, english)}"
    else:
        movement = "was unchanged" if english else "se mantuvo estable"
    result = (f"{subject} {movement} against {against} {timing}." if english else
              f"{subject} {movement} frente a {against} {timing}.".replace("frente a el ", "frente al "))
    return f"{result} {offer}"


def market_reference(args, english=False, *, spoken_summary=False):
    request = checked_args(args)
    english = english or request["language"] == "en"
    base, quote, period = request["base"], request["quote"], request["period"]
    provider = data_provider(request)
    if not provider:
        chart = chart_reference(request, english)
        if request.get("source") == "tradingview":
            return chart
        issue = ("I don’t have a verified numeric rate for this pair." if english else
                 "No tengo una tasa numérica verificada para este par.")
        return issue + "\n" + chart
    start, end = period_dates(period, market_today())
    try:
        end_date, end_rate = read_rate(provider, base, quote, end)
        first = read_rate(provider, base, quote, start) if start else None
        if first and (first[0] > end_date or first[0] == end_date and first[1] != end_rate):
            raise ValueError("Inconsistent reference observations")
    except (OSError, HTTPException, ValueError, TypeError, KeyError, ArithmeticError, RecursionError):
        issue = ("The source did not return a verified rate for the requested dates." if english else
                 "La fuente no devolvió una tasa verificable para las fechas solicitadas.")
        return issue + "\n" + chart_reference(request, english)
    if spoken_summary:
        return spoken_market_reference(request, english, first, end_date, end_rate, start, end)
    title = "Daily reference" if english else "Referencia diaria"
    lines = [f"{title} · {base}/{quote} · {period_label(period, english)}", source_name(provider, english)]
    if first and first[0] != end_date:
        lines.append(f"{first[0]} · 1 {base} = {first[1]:f} {quote}")
    lines.append(f"{end_date} · 1 {base} = {end_rate:f} {quote}")
    if first and first[0] != end_date:
        change = (end_rate / first[1] - 1) * 100
        caption = "Calculated change" if english else "Variación calculada"
        lines.append(f"{caption} · {change:+.2f}%")
    elif first:
        lines.append("Both dates use the same published observation." if english else
                     "Ambas fechas corresponden al mismo dato publicado.")
    lines.append("For an executable quote, request a preview in belo." if english else
                 "Para obtener una cotización operable, solicita una vista previa en belo.")
    return "\n".join(lines)
