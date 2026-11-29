import re
from decimal import Decimal, ROUND_HALF_UP, localcontext

from .spoken_numbers import spoken_percent
from .spending_usd import unavailable_usd_rates


AMOUNT = r"[0-9]{1,18}(?:[.,][0-9]{1,8})?\s+[A-Za-z][A-Za-z0-9]{1,11}"
AMOUNTS = AMOUNT + r"(?:\s*(?:,|y\b|and\b)\s*" + AMOUNT + r")*"
WINDOWS = {
    "es": re.compile(rf"gast[eé]\s+({AMOUNTS})\s+esta semana\s+y\s+({AMOUNTS})\s+la semana pasada"
                     r"\s+en el mismo tramo[.!]?\s+(.+)", re.I),
    "en": re.compile(rf"i spent\s+({AMOUNTS})\s+this week\s+and\s+({AMOUNTS})\s+last week"
                     r"\s+over the same period[.!]?\s+(.+)", re.I),
}
QUESTIONS = {
    "es": re.compile(r"¿?(?:en cu[aá]nto cambi[oó] el gasto|cu[aá]nto cambi[oó] mi gasto|"
                     r"qu[eé] porcentaje cambi[oó] mi gasto|compara (?:el|mi) gasto)\??\.?"
                     r"(?:\s+(dame (?:el detalle|los detalles)(?: por moneda)?|incluye todas las monedas)\.?)?", re.I),
    "en": re.compile(r"(?:how much did (?:my|the) spending change|what was the percentage change|compare (?:my|the) spending)"
                     r"\??\.?(?:\s+(give (?:me )?(?:the )?(?:breakdown|details)|include all currencies)\.?)?", re.I),
}


def amounts(text):
    entries = [part.split() for part in re.findall(AMOUNT, text)]
    if any(re.fullmatch(r"[0-9]{1,3}[.,][0-9]{3}", amount) for amount, _ in entries):
        return {}
    values = {unit.upper(): Decimal(amount.replace(",", ".")) for amount, unit in entries}
    return values if len(values) == len(entries) else {}


def display_number(value, language):
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text.replace(".", ",") if language == "es" else text


def comparison(current, previous, unit, language, details, *, voice, change=None):
    english = language == "en"
    if not previous and change is None:
        answer = "The percentage is unavailable because last week's spending was zero." if english else (
            "El porcentaje no se puede calcular porque la semana pasada el gasto fue cero.")
    else:
        with localcontext() as context:
            context.prec = 60
            if change is None:
                change = (current - previous) * 100 / previous
            if voice and not details:
                percent = spoken_percent(change, english)
            else:
                change = change.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
                value = display_number(abs(change), language)
                percent = f"{value} percent" if english else f"un {value} por ciento"
        if change > 0:
            answer = f"You spent {percent} more." if english else f"Gastaste {percent} más."
        elif change < 0:
            answer = f"You spent {percent} less." if english else f"Gastaste {percent} menos."
        else:
            answer = "Zero percent change." if english else "Cero por ciento de cambio."
    if details:
        first = f"{display_number(current, language)} {unit}"
        second = f"{display_number(previous, language)} {unit}"
        return f"{first} this week and {second} last week. {answer}" if english else (
            f"{first} esta semana y {second} la semana pasada. {answer}")
    return answer


def weekly_spending_reply(text):
    for language, expression in WINDOWS.items():
        match = expression.fullmatch(text.strip())
        if not match:
            continue
        current, previous, question = match.groups()
        request = QUESTIONS[language].fullmatch(question)
        if not request:
            return None
        current, previous = amounts(current), amounts(previous)
        detailed = bool(request[1])
        shared = current.keys() & previous.keys()
        if detailed and shared and current.keys() == previous.keys():
            return " ".join(comparison(current[unit], previous[unit], unit, language, True, voice=True) for unit in current)
        if len(shared) == len(current) == len(previous) == 1:
            unit = next(iter(shared))
            return comparison(current[unit], previous[unit], unit, language, False, voice=True)
        return ("Which currency would you like to compare? I need totals for both weeks in that currency." if language == "en"
                else "¿En qué moneda quieres comparar tus gastos? Necesito el total de ambas semanas en esa moneda.")
    return None


def weekly_spending_display(report, language, *, unit=None, details=False, voice=False):
    english = language == "en"
    if not report["as_of"]:
        return ("I don’t have a complete history for both weeks yet." if english
                else "Todavía no tengo el historial completo de las dos semanas.")
    usd = report.get("usd") if unit is None else None
    if usd and usd["fx_missing"]:
        return unavailable_usd_rates(usd["fx_missing"], english)
    rows = usd["monthly"] if usd else [row for row in report["weekly"] if unit is None or row["currency"] == unit]
    if not rows:
        scope = (f" in {unit}" if english else f" en {unit}") if unit else ""
        return (f"There are no expenses recorded{scope} for either period." if english
                else f"No hay gastos registrados{scope} en esos períodos.")
    if len(rows) > 1 and not details:
        return "Which currency would you like to compare?" if english else "¿En qué moneda quieres comparar el gasto?"
    precise = usd["change_percent_precise"] if usd else None
    result = " ".join(comparison(Decimal(row["current"]), Decimal(row["previous"]), row["currency"], language, details,
                                 voice=voice, change=Decimal(precise) if precise is not None else None)
                      for row in rows)
    if usd and not details:
        lead = "In US dollars, " if english else "En dólares, "
        return lead + result[0].lower() + result[1:]
    if usd and details and any(row["currency"] != "USD" for row in report["weekly"]):
        by_currency = " ".join(comparison(Decimal(row["current"]), Decimal(row["previous"]), row["currency"], language,
                                          True, voice=voice)
                               for row in report["weekly"])
        heading = "By original currency" if english else "Por moneda original"
        return f"{result}\n{heading}\n{by_currency}"
    return result
