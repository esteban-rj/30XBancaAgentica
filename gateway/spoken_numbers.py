from decimal import ROUND_HALF_UP


def spoken_percent(change, english):
    magnitude = abs(change)
    if 0 < magnitude < 1:
        return "less than 1 percent" if english else "menos del 1 por ciento"
    whole = magnitude.to_integral_value(rounding=ROUND_HALF_UP)
    if magnitude == whole:
        return f"{whole:f} percent" if english else f"un {whole:f} por ciento"
    return f"about {whole:f} percent" if english else f"cerca de un {whole:f} por ciento"
