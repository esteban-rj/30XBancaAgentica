import json
from datetime import date, timedelta
from decimal import Decimal
from http.client import HTTPException
from urllib.parse import urlencode
from urllib.request import urlopen

from gateway.market import market_today, period_dates

from .balance_data import SYMBOL
from .belo_approvals import broker_request, current_binding
from .owner import RequestError


SOURCE = "Frankfurter"
API = "https://api.frankfurter.dev/v2/rates"
RESPONSE_LIMIT = 2 * 1024 * 1024
MAX_GAP = timedelta(days=7)


def fx_rates(start, end):
    query = urlencode({"base": "USD", "from": (start - MAX_GAP).isoformat(), "to": end.isoformat()})
    with urlopen(f"{API}?{query}", timeout=5) as response:
        raw = response.read(RESPONSE_LIMIT + 1)
    if len(raw) > RESPONSE_LIMIT:
        raise ValueError("Unexpected market response.")
    rows = json.loads(raw, parse_float=Decimal, parse_int=Decimal)
    if not isinstance(rows, list):
        raise ValueError("Unexpected market response.")
    return rows


def asset_symbols(reply):
    assets = reply.get("assets") if isinstance(reply, dict) and reply.keys() == {"assets"} else None
    if (not isinstance(assets, list) or len(assets) > 40
            or any(not isinstance(code, str) or not SYMBOL.fullmatch(code) or code.isdigit() for code in assets)
            or len(set(assets)) != len(assets)):
        raise ValueError("Invalid linked holdings.")
    return sorted(assets)


def valid_series(rows, assets, start, end):
    series = {asset: {} for asset in assets}
    for row in rows:
        if not isinstance(row, dict) or row.get("base") != "USD":
            continue
        asset = row.get("quote")
        if not isinstance(asset, str) or asset not in series or asset == "USD":
            continue
        rate, timestamp = row.get("rate"), row.get("date")
        if (not isinstance(rate, Decimal) or not rate.is_finite() or not Decimal("1e-12") <= rate <= Decimal("1e12")
                or not isinstance(timestamp, str)):
            continue
        try:
            observed = date.fromisoformat(timestamp)
        except ValueError:
            continue
        if start - MAX_GAP <= observed <= end:
            values = series[asset]
            usd_per_unit = 1 / rate
            values[observed] = None if observed in values and values[observed] != usd_per_unit else usd_per_unit
    return {asset: sorted((day, value) for day, value in values.items() if value is not None)
            for asset, values in series.items()}


def market_change(asset, observations, start, end):
    if asset == "USD":
        observations = [(start, Decimal(1)), (end, Decimal(1))]
    initial = next(((day, value) for day, value in reversed(observations) if day <= start), None)
    if not initial or start - initial[0] > MAX_GAP:
        return {"currency": asset, "status": "unavailable"}
    final = observations[-1]
    if final[0] <= initial[0] or end - final[0] > MAX_GAP:
        return {"currency": asset, "status": "unavailable"}
    points = [(day, (value / initial[1] - 1) * 100) for day, value in observations if day >= initial[0]]
    return {"currency": asset, "status": "available", "first_date": initial[0].isoformat(),
            "last_date": final[0].isoformat(), "usd_first": format(initial[1], ".8g"),
            "usd_last": format(final[1], ".8g"), "change_pct": format(points[-1][1], ".4f"),
            "history": [[day.isoformat(), float(change)] for day, change in points]}


class PortfolioMarket:
    def __init__(self, binding_path, *, request=broker_request, read_rates=fx_rates, today=market_today):
        self.binding_path = binding_path
        self.request = request
        self.read_rates = read_rates
        self.today = today

    def get(self):
        try:
            binding = current_binding(self.binding_path)
        except RequestError as error:
            if error.status != 409:
                raise
            raise RequestError(409, "Connect your belo account from your paired chat.") from error
        try:
            assets = asset_symbols(self.request(binding.binding, {"op": "market_assets"}))
        except (OSError, ValueError, HTTPException) as error:
            raise RequestError(503, "Reconnect the belo connector on this Mac and try again.") from error
        self.verify_binding(binding)
        start, end = period_dates("1m", self.today())
        source_status = "available"
        rows = []
        if any(asset != "USD" for asset in assets):
            try:
                rows = self.read_rates(start, end)
            except (OSError, HTTPException, ValueError, RecursionError):
                source_status = "unavailable"
        series = valid_series(rows, assets, start, end)
        self.verify_binding(binding)
        return {"start": start.isoformat(), "end": end.isoformat(), "source": SOURCE, "source_status": source_status,
                "assets": [market_change(asset, series[asset], start, end) for asset in assets]}

    def verify_binding(self, binding):
        if current_binding(self.binding_path) != binding:
            raise RequestError(409, "The linked account changed. Refresh to see its currencies.")
