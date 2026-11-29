import re


ACCENTS = str.maketrans("áéíóúüÁÉÍÓÚÜ’", "aeiouuAEIOUU'")
SEPARATOR = r"(?:^|(?<=[.!?¿¡,;:\n])|\b(?:y|and|pero|but)\s+)\s*"
POLITE = r"(?:por favor|porfa|please|si puedes|if you can|mejor|esta vez|this time|instead)"
PREFIX = rf"{SEPARATOR}(?:{POLITE}[,\s]+)*"
SUFFIX = rf"(?:[,\s]+{POLITE})*"
BOUNDARY = rf"{SUFFIX}(?=$|[.!?¿¡,;:\n]|\s+(?:y|and|pero|but)\b)"
QUESTION = r"\s+(?:como|cual(?:es)?|cuanto[s]?|que|whether|how|what|which|when|why)\b"
PUNCTUATION = " \t\r\n.,;:!?¿¡…"

SPANISH_REQUEST = (
    r"(?:(?:me\s+)?(?:puedes|podrias|puede|podria)\s+)?"
    r"(?:respondeme|contestame|responde|contesta|responder(?:me)?|contestar(?:me)?|"
    r"dime|decirme|cuentame|contarme|hablame|hablarme|mandamelo|enviamelo|"
    r"(?:quiero|quisiera|prefiero)\s+que\s+me\s+(?:respondas|contestes|digas)|"
    r"me\s+(?:respondes|contestas|responda|conteste|dices|puedes\s+(?:responder|contestar|decir)))"
)
ENGLISH_REQUEST = (
    r"(?:(?:can|could|would|will)\s+you\s+|(?:i'd|i would)\s+like\s+you\s+to\s+)?"
    r"(?:(?:reply|respond)(?:\s+to\s+me)?|answer(?:\s+me)?|tell\s+me|say\s+it|read\s+it)"
)
SPANISH_AUDIO = r"(?:(?:en|por|con)\s+(?:(?:un|una)\s+)?(?:voz(?:\s+alta)?|audio|(?:nota|mensaje)\s+de\s+voz))"
ENGLISH_AUDIO = r"(?:out\s+loud|aloud|(?:by|in|as|with|via)\s+(?:an?\s+)?(?:voice(?:\s+(?:note|reply|message))?|audio(?:\s+(?:reply|message))?))"
SPANISH_TEXT = r"(?:por\s+escrito|(?:en|por|con)\s+(?:un\s+)?(?:texto|mensaje\s+de\s+texto))"
ENGLISH_TEXT = r"(?:in\s+writing|(?:by|in|as|with|via)\s+(?:a\s+)?(?:text(?:\s+(?:reply|message))?|written\s+(?:reply|message)))"
SPANISH_SEND = r"(?:mandame|enviame|grabame|prefiero|me\s+(?:mandas|envias|puedes\s+(?:mandar|enviar)))"
ENGLISH_SEND = r"(?:(?:can|could|would|will)\s+you\s+)?(?:(?:send|record)(?:\s+me)?|i\s+prefer|i'd\s+like)"
SPANISH_NOTE = r"(?:un\s+(?:audio|mensaje\s+de\s+voz)|una\s+nota\s+de\s+voz)"
ENGLISH_NOTE = r"(?:a\s+voice\s+(?:note|message|reply)|an\s+audio\s+(?:reply|message))"


def format_patterns(language, request, audio, written, send, note, negative, inline):
    return (
        (language, "text", re.compile(rf"{PREFIX}{negative}\s+(?:{request}\s+)?{audio}{BOUNDARY}", re.I)),
        (language, "omit", re.compile(rf"{PREFIX}{negative}\s+(?:{request}\s+)?{written}{BOUNDARY}", re.I)),
        (language, "text", re.compile(rf"{PREFIX}(?:{request}\s+)?{written}{BOUNDARY}", re.I)),
        (language, "voice", re.compile(
            rf"{PREFIX}(?:(?:{request}\s+{audio}|{send}\s+{note})(?:{BOUNDARY}|(?={QUESTION}))"
            rf"|{audio}{BOUNDARY})", re.I)),
        (language, "voice", re.compile(rf"^\s*[¿¡]?{inline}\s+[^.!?\n]+?\s+(?P<inline>{audio}){BOUNDARY}", re.I)),
    )


PATTERNS = (
    *format_patterns("es", SPANISH_REQUEST, SPANISH_AUDIO, SPANISH_TEXT, SPANISH_SEND, SPANISH_NOTE,
                     r"(?:no|nunca)(?:\s+(?:quiero\s+que\s+|hace\s+falta\s+que\s+)?"
                     r"me\s+(?:respondas|contestes|digas|mandes|envies))?",
                     r"(?:dime|cuentame|explicame|(?:puedes|podrias)\s+(?:decirme|explicarme))"),
    *format_patterns("en", ENGLISH_REQUEST, ENGLISH_AUDIO, ENGLISH_TEXT, ENGLISH_SEND, ENGLISH_NOTE,
                     r"(?:do\s+not|don't|never|not)",
                     r"(?:(?:can|could|would)\s+you\s+)?(?:tell\s+me|explain)"),
)


def reply_format(text):
    normalized = text.translate(ACCENTS)
    matches = [(match.start("inline") if "inline" in match.re.groupindex else match.start(),
                match.end(), language, mode)
               for language, mode, pattern in PATTERNS for match in pattern.finditer(normalized)]
    if not matches:
        return text, False, None
    matches.sort()
    parts = []
    cursor = last_end = 0
    modes = set()
    for start, end, _, mode in matches:
        if start < last_end:
            continue
        modes.add(mode)
        left = text[cursor:start].rstrip(" \t,:;¿¡")
        if left:
            parts.append(left)
        punctuation = re.match(r"[.!?;:,\s]*", text[end:])
        cursor = end + punctuation.end()
        last_end = end
    tail = text[cursor:].strip()
    if tail:
        parts.append(tail)
    content = " ".join(parts)
    if content.strip(PUNCTUATION).casefold() in ("", "beli", "ana de belo", "belocito"):
        content = ""
    return content, "voice" in modes and "text" not in modes, matches[0][2]
