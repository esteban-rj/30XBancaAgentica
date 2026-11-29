import re

from banking.balance_data import SYMBOL


ACTIONS = ("list_balances", "asset_balance", "clarify", "help")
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
REFERENCE_ALIAS = "provided-operation-reference"
STAGING_COLLECTION_SCHEME = "belo-staging://"
STAGING_COLLECTION_URI = STAGING_COLLECTION_SCHEME + "collect/"
STAGING_OPERATION_ID = r"[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}"
STAGING_COLLECTION_REFERENCE = re.compile(
    r"(?<![^\s\"'«(])" + re.escape(STAGING_COLLECTION_URI) + f"({STAGING_OPERATION_ID})"
    r"(?=$|\s|[.,!?;:)\"'»]+(?=\s|$))"
)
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


def prepare_message(text, *, allow_belo_reference=False, allow_staging_collection=False):
    collection = None
    checked = text
    if STAGING_COLLECTION_SCHEME in text.casefold():
        if not allow_staging_collection or not allow_belo_reference:
            return None, None
        collection = STAGING_COLLECTION_REFERENCE.search(text)
        if collection is None or REFERENCE_ALIAS in text:
            return None, None
        checked = text[:collection.start()] + " collection " + text[collection.end():]
        if STAGING_COLLECTION_SCHEME in checked.casefold():
            return None, None
    if CONTROL.search(checked) or SECRET.search(checked) or re.fullmatch(r"\s*\d[\d -]{2,10}\d\s*", checked):
        return None, None
    opaque = [token for token in OPAQUE.findall(checked)
              if re.search(r"[0-9_-]", token) or token == checked.strip() or
              re.fullmatch(r"(?:[a-fA-F0-9]{32}|[a-fA-F0-9]{48})", token) or
              (allow_belo_reference and BELO_PRIVATE_REFERENCE.fullmatch(token)) or
              (len(token) in (32, 43, 64) and len(re.findall(r"(?<=[a-z])[A-Z]", token)) >= 5)]
    if collection:
        if opaque:
            return None, None
        return text[:collection.start()] + REFERENCE_ALIAS + text[collection.end():], collection[1]
    if not opaque:
        return text, None
    if len(opaque) != 1 or REFERENCE_ALIAS in text:
        return None, None
    if not allow_belo_reference or not BELO_PRIVATE_REFERENCE.fullmatch(opaque[0]):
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
    if reference is not None or private_reference:
        return None
    if action in ("list_balances", "asset_balance") and (NEGATION.search(text) or EXCHANGE_OR_TRANSFER.search(text)):
        return None
    return action, currency, reference, language
