import re

from banking.balance_data import SYMBOL


REFERENCE = re.compile(r"[A-Za-z0-9_-]{1,100}")
ACTIONS = ("list_balances", "asset_balance", "budget", "status", "payment", "clarify", "help")
CONTROL = re.compile(
    r"\b(?:conecta|desconecta)[\s:_-]*belo\b|^\s*(?:vincular?|desvincular?|disconnect|unlink)\b"
    r"|\b(?:link|vincula)\s*[:=<]\s*\S|\b(?:link|vincula)\s+(?:code|c[oó]digo)\b"
    r"|\b(?:link|vincula)\s+(?=[A-Za-z0-9_-]{4,}\b)(?=[A-Za-z0-9_-]*[0-9_-])[A-Za-z0-9_-]+"
    r"|\b(?:link|vincula)\s+[A-Za-z0-9_-]{32,}\b", re.I)
SECRET = re.compile(
    r"https?://|www\.|\b(?:bearer\s|sk-|gh[pousr]_|AKIA[A-Z0-9]|EAA[A-Za-z0-9]{16})"
    r"|\b(?:password|contrase[ñn]a|api[ _-]?key|secret|access[ _-]?token|refresh[ _-]?token|"
    r"verify[ _-]?token|token|client_secret|login|code|c[oó]digo)\s*[\"']?\s*[:=]"
    r"|\b(?:password|contrase[ñn]a|api[ _-]?key|private[ _-]?key|client[ _-]?secret|passphrase|"
    r"(?:access|refresh|verify|verification)[ _-]?token)\b"
    r"|\b(?:secret|pin|otp|c[oó]digo|code)\s+(?:(?:es|is)\s+)?\S*\d",
    re.I,
)
OPAQUE = re.compile(r"(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{24,}(?![A-Za-z0-9_-])")
STATUS_CONTEXT = re.compile(r"\b(?:estado|operaci[oó]n|referencia|transferencia|movimiento|status|operation|reference|transfer)\b", re.I)
REFERENCE_ALIAS = "provided-operation-reference"
BELO_PRIVATE_REFERENCE = re.compile(
    r"(?:[a-fA-F0-9]{24}|[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}"
    r"|0x[a-fA-F0-9]{40}|(?:bc1|lnbc)[a-z0-9]{20,200}|[1-9A-HJ-NP-Za-km-z]{26,44}"
    r"|000201[0-9A-Za-z_-]{12,400})"
)
NEGATION = re.compile(
    r"\b(?:(?:no|nunca) (?:me )?(?:muestres|digas|consultes|revises|(?:quiero|deseo) (?:ver|saber|consultar|mi saldo))"
    r"|(?:never|don['’]t|do not|not to) (?:show|tell|check|read|share|ask|list|want (?:my balance|to see)))\b", re.I)
EXCHANGE_OR_TRANSFER = re.compile(
    r"\b(?:convert\w*|convi[ée]rt\w*|equival\w*|cotiza\w*|precio|price|worth|exchange|vale[n]?|"
    r"transfi[ée]r\w*|transfer\w*|paga|pagar|pay|buy|sell|compra|vende)\b", re.I)


def prepare_message(text, *, allow_private_reference=False, allow_belo_reference=False):
    if CONTROL.search(text) or SECRET.search(text) or re.fullmatch(r"\s*\d[\d -]{2,10}\d\s*", text):
        return None, None
    opaque = [token for token in OPAQUE.findall(text)
              if re.search(r"[0-9_-]", token) or token == text.strip() or
              (allow_belo_reference and BELO_PRIVATE_REFERENCE.fullmatch(token)) or
              (allow_private_reference and re.fullmatch(r"(?:[0-9a-f]{32}|[0-9a-f]{48})", token)) or
              (len(token) in (32, 43, 64) and len(re.findall(r"(?<=[a-z])[A-Z]", token)) >= 5)]
    if not opaque:
        return text, None
    if len(opaque) != 1 or REFERENCE_ALIAS in text:
        return None, None
    provider_reference = allow_belo_reference and BELO_PRIVATE_REFERENCE.fullmatch(opaque[0])
    demo_reference = (allow_private_reference or STATUS_CONTEXT.search(text)) and re.fullmatch(r"(?:[0-9a-f]{32}|[0-9a-f]{48})", opaque[0])
    if not (provider_reference or demo_reference):
        return None, None
    return text.replace(opaque[0], REFERENCE_ALIAS), opaque[0]


def validate_intent(value, text, private_reference=None):
    if type(value) is not dict or set(value) != {"action", "currency", "reference", "language"}:
        return None
    action, language = value["action"], value["language"]
    currency, reference = value["currency"], value["reference"]
    if action not in ACTIONS or language not in ("es", "en"):
        return None
    if action == "asset_balance":
        if not isinstance(currency, str) or not SYMBOL.fullmatch(currency) or currency.isdigit():
            return None
    elif currency is not None:
        return None
    if action == "status":
        if (not isinstance(reference, str) or not REFERENCE.fullmatch(reference) or
                not re.search(r"(?<![A-Za-z0-9_-])" + re.escape(reference) + r"(?![A-Za-z0-9_-])", text)):
            return None
        if private_reference:
            if reference != REFERENCE_ALIAS:
                return None
            reference = private_reference
    elif reference is not None or private_reference:
        return None
    if (action in ("list_balances", "asset_balance", "budget", "status") and NEGATION.search(text) or
            action in ("list_balances", "asset_balance") and EXCHANGE_OR_TRANSFER.search(text)):
        return None
    return action, currency, reference, language
