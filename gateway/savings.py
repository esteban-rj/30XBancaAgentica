import re
from collections import defaultdict
from decimal import Decimal
from fractions import Fraction

from .belocito_memory import fold


SAVINGS_REVIEW = {"type": "function", "function": {
    "name": "review_subscription_savings",
    "description": "Review the person's saved recurring subscriptions for overlapping services when asked to save money. "
                   "Identify a specific subscription to consider dropping and its recorded cost. Read-only.",
    "parameters": {"type": "object", "properties": {"language": {"enum": ["es", "en"]}},
                   "required": ["language"], "additionalProperties": False}}}
SERVICES = {
    "video": {"Netflix": ("netflix",), "Disney+": ("disney+", "disney plus", "disney"),
              "Apple TV+": ("apple tv+", "apple tv plus"), "Paramount+": ("paramount+", "paramount plus"),
              "HBO Max": ("hbo max",), "Prime Video": ("prime video", "amazon prime video"),
              "Hulu": ("hulu",)},
    "music": {"Spotify": ("spotify", "spotify premium"), "Apple Music": ("apple music",),
              "YouTube Music": ("youtube music", "youtube music premium"), "Deezer": ("deezer",),
              "Tidal": ("tidal",)},
}
PERIODS = {
    "daily": (365, "al día", "per day"), "weekly": (52, "por semana", "per week"),
    "monthly": (12, "al mes", "per month"), "yearly": (1, "al año", "per year"),
}


def savings_language(text):
    phrase = fold(text.strip()).strip(".!¡?¿ ")
    if phrase in ("necesito ahorrar", "quiero ahorrar", "ayudame a ahorrar"):
        return "es"
    if phrase in ("i need to save money", "i want to save money", "help me save money"):
        return "en"
    return None


def remember_review(conversation):
    if conversation is not None:
        conversation.remember("I asked how to save money on subscriptions.",
                              "We reviewed recurring services. Use fresh saved obligations or the details I give next.")


def subscription_label(label):
    normalized = fold(label).strip()
    normalized = re.sub(r"^(?:suscripcion(?: a| de)?|subscription to|mensualidad(?: de)?)\s+", "", normalized)
    return re.sub(r"\s+(?:mensual|anual|monthly|yearly|subscription)$", "", normalized)


def subscription_review(memory, language):
    english = language == "en"
    obligations = memory.call("list_obligations", {})["obligations"]
    groups = defaultdict(dict)
    aliases = {alias: (category, name) for category, services in SERVICES.items()
               for name, names in services.items() for alias in names}
    for row in obligations:
        service = aliases.get(subscription_label(row["label"]))
        if service and row["recurrence"] in PERIODS:
            category, name = service
            groups[category].setdefault(name, []).append(row)

    lines = []
    for category, members in groups.items():
        if len(members) < 2:
            continue
        category_name = ("video" if category == "video" else ("music" if english else "música"))
        lines.append((f"Your saved {category_name} subscriptions include " if english
                      else f"Entre tus suscripciones guardadas de {category_name} figuran ") + ", ".join(members) + ".")
        costs = {}
        for name, rows in members.items():
            if len(rows) == 1:
                row = rows[0]
                currency, amount = row["currency"], row["amount"]
                frequency, spanish_period, english_period = PERIODS[row["recurrence"]]
                costs[name] = (currency, Fraction(Decimal(amount)) * frequency,
                               f"{amount} {currency} {english_period if english else spanish_period}")
        if len(costs) == len(members) and len({cost[0] for cost in costs.values()}) == 1:
            candidate = max(costs, key=lambda name: costs[name][1])
            cost = costs[candidate][2]
            lines.append((f"If you use them equally, consider dropping {candidate} to save {cost}." if english else
                          f"Si las usas por igual, considera dar de baja {candidate} para ahorrar {cost}."))
        else:
            lines.append(("Consider dropping the one you use least. Which one would you keep?" if english else
                          "Te sugiero dar de baja la que uses menos. ¿Cuál conservarías?"))
    if lines:
        return "\n".join(lines)
    return ("I couldn’t identify two overlapping services in your saved recurring obligations. "
            "Which subscriptions do you pay for, how much, in what currency and how often?" if english else
            "No identifiqué dos servicios que se solapen entre tus obligaciones recurrentes guardadas. "
            "¿Qué suscripciones pagas, cuánto te cobran, en qué moneda y con qué frecuencia?")
