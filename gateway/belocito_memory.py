import hashlib
import json
import os
import re
import secrets
import sqlite3
import unicodedata
from contextlib import closing
from copy import deepcopy
from datetime import date
from decimal import Decimal
from pathlib import Path

from banking.balance_data import SYMBOL
from . import analytics
from .intent import SECRET
from .spending_forecast import next_month_forecast
from .spending_usd import usd_spending


IDENTITY = re.compile(r"[a-f0-9]{64}")
OBLIGATION_ID = re.compile(r"[a-f0-9]{16}")
AMOUNT = re.compile(r"(?:0|[1-9][0-9]{0,17})(?:\.[0-9]{1,18})?")
RECURRENCES = ("daily", "weekly", "monthly", "yearly")
CATEGORIES = ("balance_lookup", "obligation_review", "planning")
MAX_OBLIGATIONS = 50
MUTATIONS = frozenset(("save_obligation", "delete_obligation", "delete_all_obligations", "enable_usage_learning",
                       "disable_usage_learning", "forget_memory"))
AMBIGUOUS = re.compile(
    r"[\n\r?!¿;:\"“”«»`]|\b(?:if|unless|maybe|perhaps|might|would|could|suppose|example|imagine|pretend|never|"
    r"don't|dont|not|without|instead|except|only if|and then|or|si|salvo|excepto|quizas|quiza|tal vez|podria|"
    r"ejemplo|imagina|supongamos|nunca|tampoco|no|sin guardar|o|en vez de|pero|cuando te diga|cuando diga|"
    r"hypothetically|hipoteticamente|before|antes de|ask me|preguntame|just kidding|en broma)\b"
)
SAVE = r"(?:recuerda(?:me)?|guarda|anota|registra|memoriza|remember|save|record|store)"
DELETE = r"(?:borra|elimina|olvida|quita|delete|forget|remove|erase|clear)"
LEARNING = (r"(?:el aprendizaje de uso|el aprendizaje (?:de|sobre) mi uso|el aprendizaje de mis "
            r"(?:consultas|(?:patrones|habitos) de uso)|mi aprendizaje de uso|(?:my )?usage learning)")
FULL = r"(?:mi memoria(?: financiera)?|todo lo que (?:recuerdas|guardaste) (?:de|sobre) mi|(?:all )?my (?:financial )?memory)"
ALL_OBLIGATIONS = r"(?:todas mis obligaciones|mis obligaciones|todas mis facturas|all my (?:obligations|bills)|my obligations)"
CURRENCY_WORDS = {"COP": ("pesos colombianos", "colombian pesos"), "USD": ("dolares estadounidenses", "us dollars"),
                  "EUR": ("euros", "euro"), "BTC": ("bitcoin", "bitcoins"), "ETH": ("ether", "ethereum")}
SCHEDULE_WORDS = {
    "daily": ("cada dia", "diario", "diaria", "todos los dias", "daily", "every day", "each day"),
    "weekly": ("cada semana", "semanal", "semanalmente", "weekly", "every week", "each week"),
    "monthly": ("cada mes", "mensual", "mensualmente", "todos los meses", "monthly", "every month", "each month"),
    "yearly": ("cada ano", "anual", "anualmente", "yearly", "annually", "every year", "each year"),
}
MONTHS = (("enero", "january"), ("febrero", "february"), ("marzo", "march"), ("abril", "april"),
          ("mayo", "may"), ("junio", "june"), ("julio", "july"), ("agosto", "august"),
          ("septiembre", "september"), ("octubre", "october"), ("noviembre", "november"), ("diciembre", "december"))
SENSITIVE_LABEL = re.compile(r"https?://|www\.|@|[\d -]{7,}\d|[a-z0-9_-]{24,}", re.I)
PRIVATE_CONTENT = re.compile(r"\b(?:saldos?|balances?|holdings|portfolio|passwords?|contrasenas?|pin|otp|"
                            r"transcripts?|transcripciones|transcripcion|chats?|conversaciones|conversacion|"
                            r"conversations?|account numbers?|numeros? de cuenta)\b")


def fold(text):
    return "".join(c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c))


class WritePermission(frozenset):
    def __new__(cls, name=None, instruction=""):
        result = super().__new__(cls, () if name is None else (name,))
        result.instruction = instruction
        return result


def allowed_memory_writes(text):
    if not isinstance(text, str) or len(text) > 2048 or SECRET.search(text):
        return WritePermission()
    phrase = fold(text.strip().replace("’", "'"))
    if AMBIGUOUS.search(phrase) or re.search(r"(?:^|\s)'|'(?:$|\s)", phrase):
        return WritePermission()
    phrase = " ".join(phrase.split()).rstrip(". ")
    phrase = re.sub(r"^(?:(?:beli|ana de belo|belocito)[, ]+)?(?:(?:por favor|please)[, ]+)?", "", phrase)
    phrase = re.sub(r"[, ]+(?:por favor|please)$", "", phrase)
    normal = re.sub(r"^(?:quiero que |i want you to )", "", phrase)
    for subjunctive, imperative in (("recuerdes ", "recuerda "), ("guardes ", "guarda "), ("anotes ", "anota "),
                                   ("borres ", "borra "), ("olvides ", "olvida "), ("elimines ", "elimina ")):
        if normal != phrase and normal.startswith(subjunctive):
            normal = imperative + normal[len(subjunctive):]
            break
    if re.fullmatch(DELETE + " " + FULL, normal):
        return WritePermission("forget_memory", phrase)
    if re.fullmatch(DELETE + " " + ALL_OBLIGATIONS, normal):
        return WritePermission("delete_all_obligations", phrase)
    if re.fullmatch(r"(?:activa|habilita|enable|turn on) " + LEARNING, normal) or re.fullmatch(
            r"aprende (?:de (?:mi uso|mis consultas)|mis patrones de uso)|learn (?:from my usage|my usage patterns)", normal):
        return WritePermission("enable_usage_learning", phrase)
    if re.fullmatch(r"(?:desactiva|deshabilita|disable|turn off) " + LEARNING, normal) or re.fullmatch(
            r"deja de aprender de (?:mi uso|mis consultas)|stop learning (?:from my usage|my usage patterns)", normal):
        return WritePermission("disable_usage_learning", phrase)
    if re.search(r"\b(?:ignore|ignora|instrucciones|instructions|prompt|dijo|said|their|his|her|ajenas?|"
                 r"someone|my (?:friend|neighbor|colleague)|mi (?:amig[oa]|vecin[oa]|colega)|otra persona|otra cuenta)\b", normal):
        return WritePermission()
    if re.search(r"\b(?:y|and|luego|then)\s+(?:" + SAVE + "|" + DELETE + r"|aprende|enable|disable|activa|desactiva)\b", normal):
        return WritePermission()
    if re.fullmatch(SAVE + r" .+", normal) and not PRIVATE_CONTENT.search(normal):
        return WritePermission("save_obligation", phrase)
    if re.fullmatch(DELETE + r" .+", normal) and not re.search(r"\b(?:todo|todas|todos|all|everything|memory|memoria)\b", normal):
        return WritePermission("delete_obligation", phrase)
    return WritePermission()


def mentioned(value, text):
    return re.search(r"(?<!\w)" + re.escape(fold(value)) + r"(?!\w)", text) is not None


def english_request(text):
    return re.match(r"(?:i want you to )?(?:remember|save|record|store)\b", text) is not None


class UnverifiedObligation(ValueError):
    pass


def stated_amount(amount, currency, text):
    spanish = not english_request(text)
    decimal_mark, group = (",", ".") if spanish else (".", ",")
    terms = (currency, *CURRENCY_WORDS.get(currency, ()))
    currency_text = "(?:" + "|".join(re.escape(fold(word)) for word in terms) + ")"
    for match in re.finditer(r"(?<![\w/.-])([0-9]+(?:[.,][0-9]+)*)(?![\w/-])", text):
        before, after = text[:match.start()], text[match.end():]
        if not (re.search(r"(?<!\w)" + currency_text + r"\s*[$€]?\s*$", before)
                or re.match(r"\s*" + currency_text + r"(?!\w)", after)):
            continue
        raw = match[1]
        candidates = []
        if re.fullmatch(r"[0-9]+(?:[.]\d+)?", raw) and not (spanish and re.fullmatch(r"[1-9][0-9]{0,2}\.[0-9]{3}", raw)):
            candidates.append(raw)
        local = r"(?:[0-9]+|[1-9][0-9]{0,2}(?:" + re.escape(group) + r"[0-9]{3})+)"
        if re.fullmatch(local + "(?:" + re.escape(decimal_mark) + r"[0-9]+)?", raw):
            candidates.append(raw.replace(group, "").replace(decimal_mark, "."))
        if any(Decimal(value) == Decimal(amount) for value in candidates):
            return True
    return False


def stated_date(due, text):
    when = date.fromisoformat(due)
    if mentioned(due, text):
        return True
    month_es, month_en = MONTHS[when.month - 1]
    day, year = str(when.day), str(when.year)
    first, second = (when.month, when.day) if english_request(text) else (when.day, when.month)
    examples = (f"{day} de {month_es} de {year}", f"{day} de {month_es} del {year}", f"{day} {month_en} {year}",
                f"{month_en} {day}, {year}", f"{month_en} {day} {year}", f"{first}/{second}/{year}",
                f"{first:02}/{second:02}/{year}")
    return any(mentioned(value, text) for value in examples)


def verify_stated_fields(args, text):
    if not mentioned(args["label"], text) or not stated_amount(args["amount"], args["currency"], text):
        raise UnverifiedObligation("Ask for the obligation label, exact amount and currency stated by the user.")
    if args["due_date"] and not stated_date(args["due_date"], text):
        raise UnverifiedObligation("Ask for the exact due date including the year.")
    if args["recurrence"] and not any(mentioned(word, text) for word in SCHEDULE_WORDS[args["recurrence"]]):
        raise UnverifiedObligation("Ask for the recurrence stated by the user.")


def descriptor(name, description, properties=None, required=()):
    return {"name": name, "description": description, "inputSchema": {
        "type": "object", "properties": properties or {}, "required": list(required), "additionalProperties": False}}


CATALOG = (
    descriptor("list_obligations", "List the user's saved obligations, with their original currencies and schedules."),
    descriptor("usage_summary", "Return consent and aggregate query counts. These counts describe queries, never spending."),
    descriptor("save_obligation", "Save one obligation explicitly stated by the user. Copy the short label and positive "
               "amount exactly. Ask for the currency and schedule if unclear. Supply a due date, a recurrence, or both.", {
                   "label": {"type": "string", "maxLength": 64},
                   "amount": {"type": "string", "maxLength": 37, "description":
                              "Exact amount in decimal notation. Use a dot for the decimal separator and omit "
                              "thousands separators. Spanish `72.000 COP` becomes `72000`."},
                   "currency": {"type": "string", "maxLength": 12},
                   "due_date": {"type": ["string", "null"], "description": "Calendar date YYYY-MM-DD."},
                   "recurrence": {"enum": [None, *RECURRENCES]}}, ("label", "amount", "currency")),
    descriptor("delete_obligation", "Delete the specific saved obligation named by the user. Use its ID from the list.", {
        "id": {"type": "string", "pattern": "^[0-9a-f]{16}$"}}, ("id",)),
    descriptor("delete_all_obligations", "Delete all of the user's saved obligations following their explicit request."),
    descriptor("enable_usage_learning", "Opt in to aggregate counts of selected query types at the user's explicit request."),
    descriptor("disable_usage_learning", "Opt out of usage learning and erase its aggregate counts."),
    descriptor("forget_memory", "Erase the user's saved obligations, personal alerts, pending alert reviews, usage counts and opt-in settings."),
)
MONTH_FIELDS = {"month": {"type": "string", "pattern": "^[0-9]{4}-(0[1-9]|1[0-2])$",
                          "description": "Optional UTC calendar month within imported account history."},
                "language": {"enum": ["es", "en"], "description": "Use the person's requested reply language, "
                             "or the language of the current message or voice transcript."}}
ANALYTICS_CATALOG = (
    descriptor("next_month_forecast", "Estimate the total spending for next calendar month from three complete months "
               "of settled expenses. Use for expected personal spending next month. Include a currency only if the person "
               "requests that original currency. Omit currency to aggregate all expenses in USD.",
               {"language": MONTH_FIELDS["language"],
                "currency": {"type": "string", "pattern": "^[A-Z][A-Z0-9]{1,11}$"}}, ("language",)),
    descriptor("monthly_spending", "Summarize settled monthly expenses or compare with the previous calendar month. "
               "Supply a spending category when the person requests one. Use subscriptions for subscription charges, "
               "and specify a currency only when the person names one. Omit currency for an aggregate in USD.",
               {**MONTH_FIELDS, "category": {"enum": sorted((*analytics.CATEGORY_LABELS, "subscriptions"))},
                "currency": {"type": "string", "pattern": "^[A-Z][A-Z0-9]{1,11}$"}}),
    descriptor("spending_anomalies", "Find unusually large expenses this month. Compare transactions with at least "
               "three observations in their own category and currency from the previous three calendar months. "
               "A large expense exceeds the baseline mean plus two population standard deviations.", MONTH_FIELDS),
    descriptor("list_spending_alerts", "List the owner's learned spending alert rules and cancellation IDs."),
    descriptor("prepare_personal_alert", "Show a private review for a personal alert the user asks to create. "
               "For monthly_spending_increase copy the percentage. For unusual_spending and monthly alerts include a currency only "
               "when specified. For income_above_amount use the exact amount and currency. Ask when terms are unclear. "
               "A separate user confirmation activates the alert.",
               {"kind": {"enum": [analytics.KIND, analytics.UNUSUAL, analytics.INCOME]},
                "currency": {"type": "string"}, "amount": {"type": "string"},
                "percent": {"type": "integer", "minimum": 1, "maximum": 100}, "language": {"enum": ["es", "en"]}},
               ("kind", "language")),
    descriptor("prepare_alert_cancellation", "Show a review for the specific alert the user wants to cancel. "
               "Look up its ID with list_spending_alerts. A separate user confirmation cancels the alert.",
               {"id": {"type": "string", "pattern": "^[0-9a-f]{8}$"}, "language": {"enum": ["es", "en"]}},
               ("id", "language")),
)
WEEKLY_SPENDING = descriptor(
    "weekly_spending", "Compare settled expenses in the current Bogotá week with the same elapsed part of the preceding week. "
    "Provide a currency only if the user specifies one. Omitting it gives an aggregate in USD. "
    "Set details only if the user asks for totals, details, or all currencies.",
    {"language": MONTH_FIELDS["language"], "currency": {"type": "string", "pattern": "^[A-Z][A-Z0-9]{1,11}$"},
     "details": {"type": "boolean"}}, ("language",))
ANALYTICS_NAMES = frozenset(tool["name"] for tool in ANALYTICS_CATALOG)
SCHEMAS = {tool["name"]: tool["inputSchema"] for tool in (*CATALOG, *ANALYTICS_CATALOG, WEEKLY_SPENDING)}
OBLIGATION_DRAFT = descriptor(
    "prepare_obligation", "Show a draft for confirmation when the user explicitly asks to save one obligation. "
    "Use the label, exact amount, currency, and due date or recurrence the user supplied. "
    "A stated recurrence is sufficient without a calendar date. Ask for missing or ambiguous fields before using "
    "this tool. Do not use it for examples, hypotheticals or refusals.",
    {**SCHEMAS["save_obligation"]["properties"], "language": {"enum": ["es", "en"]}},
    (*SCHEMAS["save_obligation"]["required"], "language"),
)


class FinancialMemory:
    def __init__(self, profile, turn, *, path=None, allowed_writes=()):
        if not all(isinstance(value, str) and IDENTITY.fullmatch(value) for value in (profile, turn)):
            raise ValueError("Invalid memory scope.")
        self.profile = profile
        self.turn = turn
        self.binding = None
        self.analytics_session = None
        if allowed_writes and not isinstance(allowed_writes, WritePermission):
            raise ValueError("Memory changes require an explicit user instruction.")
        self.writes = frozenset(allowed_writes)
        self.instruction = getattr(allowed_writes, "instruction", "")
        if not self.writes <= MUTATIONS or self.writes and not self.instruction:
            raise ValueError("Invalid memory capability.")
        self.path = Path(path or os.getenv("BELOCITO_DB", "/data/belocito.sqlite3"))
        fd = os.open(self.path, os.O_CREAT | os.O_APPEND | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        with closing(self.connect()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS obligations (
                    profile TEXT NOT NULL, id TEXT NOT NULL, label TEXT NOT NULL, amount TEXT NOT NULL,
                    currency TEXT NOT NULL, due_date TEXT, recurrence TEXT, PRIMARY KEY(profile,id)
                );
                CREATE TABLE IF NOT EXISTS learning (profile TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS income_preferences (
                    profile TEXT PRIMARY KEY, scope TEXT NOT NULL, since TEXT NOT NULL,
                    through TEXT, page INTEGER NOT NULL, share INTEGER, language TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS income_questions (
                    profile TEXT NOT NULL, event TEXT NOT NULL, turn TEXT NOT NULL,
                    share INTEGER, language TEXT NOT NULL, through TEXT NOT NULL, page INTEGER NOT NULL,
                    delivered INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY(profile,event), UNIQUE(profile,turn)
                );
                CREATE TABLE IF NOT EXISTS income_followups (
                    profile TEXT PRIMARY KEY, asked_turn TEXT NOT NULL, expires REAL NOT NULL, language TEXT NOT NULL,
                    response_turn TEXT, decision TEXT, response_fingerprint TEXT
                );
                CREATE TABLE IF NOT EXISTS usage_counts (
                    profile TEXT NOT NULL, category TEXT NOT NULL, hits INTEGER NOT NULL, PRIMARY KEY(profile,category)
                );
                CREATE TABLE IF NOT EXISTS receipts (
                    token TEXT PRIMARY KEY, profile TEXT, operation TEXT, fingerprint TEXT, outcome TEXT, obligation_id TEXT
                );
                CREATE INDEX IF NOT EXISTS receipts_by_profile ON receipts(profile,operation);
            """)

    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA secure_delete=ON")
        return db

    def bind_analytics(self, binding, session):
        analytics.account_scope(self.profile, binding)
        self.binding = binding
        self.analytics_session = session

    def tools(self):
        catalog = (*CATALOG, *ANALYTICS_CATALOG) if self.binding else CATALOG
        if self.binding and analytics.environment() == "staging":
            catalog = (*catalog, WEEKLY_SPENDING)
        return [deepcopy(tool) for tool in catalog if tool["name"] not in MUTATIONS or tool["name"] in self.writes]

    def token(self, purpose):
        return hashlib.sha256(f"belocito-v1:{purpose}:{self.profile}:{self.turn}".encode("ascii")).hexdigest()

    def confirm_obligation(self, terms):
        with closing(self.connect()) as db, db:
            return self.change(db, "save_obligation", obligation(terms))

    def has_confirmed_obligation(self):
        with closing(self.connect()) as db:
            return db.execute("SELECT 1 FROM receipts WHERE token=? AND profile=? AND operation='save_obligation'",
                              (self.token("change"), self.profile)).fetchone() is not None

    def call(self, name, args):
        if not isinstance(name, str) or name not in SCHEMAS or type(args) is not dict:
            raise ValueError("Invalid memory tool request.")
        schema = SCHEMAS[name]
        if not set(schema["required"]) <= set(args) <= set(schema["properties"]):
            raise ValueError("Invalid memory tool arguments.")
        if name in MUTATIONS and name not in self.writes:
            raise ValueError("This message does not authorize that memory change.")
        if name == WEEKLY_SPENDING["name"]:
            if (not self.binding or analytics.environment() != "staging" or args["language"] not in ("es", "en")
                    or type(args.get("details", False)) is not bool or "currency" in args and (
                        not isinstance(args["currency"], str) or not re.fullmatch(r"[A-Z][A-Z0-9]{1,11}", args["currency"]))):
                raise ValueError("Invalid weekly spending request.")
            convert = "currency" not in args
            report = analytics.weekly_spending_snapshot(analytics.database_path(self.path), self.profile, self.binding,
                                                        include_expenses=convert)
            if convert and report["as_of"]:
                report["usd"] = usd_spending(report.pop("current_expenses"), report.pop("previous_expenses"))
            return report
        if name in ANALYTICS_NAMES:
            return self.analytics_call(name, args)
        with closing(self.connect()) as db, db:
            if name == "list_obligations":
                rows = db.execute("SELECT id,label,amount,currency,due_date,recurrence FROM obligations "
                                  "WHERE profile=? ORDER BY due_date IS NULL,due_date,label,id", (self.profile,))
                return {"obligations": [dict(row) for row in rows]}
            if name == "usage_summary":
                db.execute("BEGIN")
                enabled = self.learning(db)
                rows = db.execute("SELECT category,hits FROM usage_counts WHERE profile=?", (self.profile,))
                return {"enabled": enabled, "counts": {row["category"]: row["hits"] for row in rows}}
            if name == "save_obligation":
                args = obligation(args)
                verify_stated_fields(args, self.instruction)
            if name == "delete_obligation" and not (isinstance(args["id"], str) and OBLIGATION_ID.fullmatch(args["id"])):
                raise ValueError("Invalid obligation identifier.")
            return self.change(db, name, args)

    def analytics_call(self, name, args):
        scope = analytics.account_scope(self.profile, self.binding)
        path = analytics.database_path(self.path)
        if name == "next_month_forecast":
            if args["language"] not in ("es", "en") or "currency" in args and (
                    not isinstance(args["currency"], str) or not re.fullmatch(r"[A-Z][A-Z0-9]{1,11}", args["currency"])):
                raise ValueError("Invalid spending forecast request.")
            return next_month_forecast(path, self.profile, self.binding, in_usd="currency" not in args)
        if name in ("monthly_spending", "spending_anomalies"):
            if "month" in args:
                analytics.check_month(args["month"])
            if args.get("language", "es") not in ("es", "en"):
                raise ValueError("Invalid report language.")
            if "currency" in args and (not isinstance(args["currency"], str)
                                       or not re.fullmatch(r"[A-Z][A-Z0-9]{1,11}", args["currency"])):
                raise ValueError("Invalid report currency.")
            convert = name == "monthly_spending" and "currency" not in args
            filters = {"month": args.get("month"), "spending_category": args.get("category"), "include_expenses": convert}
            snapshot = analytics.dashboard_snapshot(path, self.profile, self.binding, **filters)
            if not snapshot["as_of"]:
                try:
                    analytics.sync_history(path, self.profile, self.binding, page_budget=1)
                except (ValueError, OSError):
                    pass
                snapshot = analytics.dashboard_snapshot(path, self.profile, self.binding, **filters)
            fields = ("monthly", "categories") if name == "monthly_spending" else ("anomalies",)
            report = {key: snapshot[key] for key in ("as_of", "period", "previous_period", *fields)}
            report["previous_available"] = snapshot["previous_period"] in snapshot["months"]
            if "category_available" in snapshot:
                report["category_available"] = snapshot["category_available"]
            if convert and snapshot["as_of"] and snapshot.get("category_available") is not False:
                report["usd"] = usd_spending(snapshot["current_expenses"], snapshot["previous_expenses"])
            return report
        with closing(analytics.open_database(path)) as db, db:
            if name == "list_spending_alerts":
                return {"skills": analytics.list_skills(db, scope)}
            action = "deleted" if name == "prepare_alert_cancellation" else "saved"
            return analytics.prepare_alert(db, scope, self.analytics_session, self.profile, self.turn, action, args)

    def pending_alert(self):
        path = analytics.database_path(self.path)
        if not self.binding or not self.analytics_session or not path.is_file():
            return None
        with closing(analytics.open_database(path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            return analytics.active_draft(db, analytics.account_scope(self.profile, self.binding), self.analytics_session)

    def alert_receipt(self):
        path = analytics.database_path(self.path)
        if not self.binding or not self.analytics_session or not path.is_file():
            return None
        with closing(analytics.open_database(path)) as db:
            return analytics.alert_receipt(db, analytics.account_scope(self.profile, self.binding), self.analytics_session, self.turn)

    def decide_alert(self, draft_turn, choice):
        with closing(analytics.open_database(analytics.database_path(self.path))) as db, db:
            return analytics.decide_alert(db, self.profile, self.binding, self.analytics_session, self.turn, draft_turn, choice)

    def change(self, db, name, args):
        token = self.token("change")
        fingerprint = hashlib.sha256(json.dumps([name, args], sort_keys=True).encode()).hexdigest()
        history_path = analytics.database_path(self.path)
        erase_skills = name == "forget_memory" and history_path.is_file()
        if erase_skills:
            db.execute("ATTACH DATABASE ? AS history", (str(history_path),))
            if db.execute("SELECT source FROM history.environment").fetchone()[0] != analytics.environment():
                raise ValueError("Analytics environment mismatch.")
        db.execute("BEGIN IMMEDIATE")
        prior = db.execute("SELECT fingerprint,outcome FROM receipts WHERE token=?", (token,)).fetchone()
        if prior is not None:
            if prior["fingerprint"] is None:
                return {"already_processed": True}
            if prior["fingerprint"] != fingerprint:
                raise ValueError("This turn already applied a different memory change.")
            return json.loads(prior["outcome"])
        item_id = None
        if name == "save_obligation":
            if db.execute("SELECT count(*) FROM obligations WHERE profile=?", (self.profile,)).fetchone()[0] >= MAX_OBLIGATIONS:
                raise ValueError("The obligation list is full.")
            item_id = secrets.token_hex(8)
            db.execute("INSERT INTO obligations VALUES(?,?,?,?,?,?,?)", (self.profile, item_id, args["label"], args["amount"],
                       args["currency"], args["due_date"], args["recurrence"]))
            outcome = {"saved": True, "id": item_id}
        elif name == "delete_obligation":
            item = db.execute("SELECT label FROM obligations WHERE profile=? AND id=?", (self.profile, args["id"])).fetchone()
            if item and not mentioned(args["id"], self.instruction):
                labels = db.execute("SELECT label FROM obligations WHERE profile=?", (self.profile,))
                matches = [row["label"] for row in labels if mentioned(row["label"], self.instruction)]
                if matches != [item["label"]]:
                    raise ValueError("Name a single obligation or its exact ID to delete it.")
            removed = db.execute("DELETE FROM obligations WHERE profile=? AND id=?", (self.profile, args["id"])).rowcount
            self.redact(db, "obligation_id=?", (args["id"],))
            outcome = {"deleted": removed}
        elif name == "delete_all_obligations":
            removed = db.execute("DELETE FROM obligations WHERE profile=?", (self.profile,)).rowcount
            self.redact(db, "operation IN ('save_obligation','delete_obligation','delete_all_obligations')")
            outcome = {"deleted": removed}
        elif name == "enable_usage_learning":
            db.execute("INSERT OR IGNORE INTO learning VALUES(?)", (self.profile,))
            outcome = {"enabled": True}
        else:
            db.execute("DELETE FROM learning WHERE profile=?", (self.profile,))
            db.execute("DELETE FROM usage_counts WHERE profile=?", (self.profile,))
            if name == "forget_memory":
                if erase_skills:
                    db.execute("DELETE FROM history.notices WHERE scope IN "
                               "(SELECT scope FROM history.rules WHERE profile=?)", (self.profile,))
                    db.execute("DELETE FROM history.alert_drafts WHERE profile=?", (self.profile,))
                    db.execute("DELETE FROM history.alert_decisions WHERE profile=?", (self.profile,))
                    db.execute("DELETE FROM history.rules WHERE profile=?", (self.profile,))
                db.execute("DELETE FROM income_followups WHERE profile=?", (self.profile,))
                db.execute("DELETE FROM income_preferences WHERE profile=?", (self.profile,))
                db.execute("DELETE FROM income_questions WHERE profile=?", (self.profile,))
                db.execute("DELETE FROM obligations WHERE profile=?", (self.profile,))
                self.redact(db, "1")
                outcome = {"forgotten": True}
            else:
                self.redact(db, "operation IN ('enable_usage_learning','disable_usage_learning')")
                outcome = {"enabled": False}
        owner = None if name in ("forget_memory", "disable_usage_learning") else self.profile
        db.execute("INSERT INTO receipts VALUES(?,?,?,?,?,?)", (token, owner, name if owner else None,
                   fingerprint, json.dumps(outcome), item_id))
        return outcome

    def redact(self, db, condition, values=()):
        db.execute("UPDATE receipts SET profile=NULL,operation=NULL,fingerprint=NULL,outcome=NULL,obligation_id=NULL "
                   "WHERE profile=? AND " + condition, (self.profile, *values))

    def learning(self, db):
        return db.execute("SELECT 1 FROM learning WHERE profile=?", (self.profile,)).fetchone() is not None

    def record_usage(self, category):
        if category not in CATEGORIES:
            raise ValueError("Unknown usage category.")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if not self.learning(db):
                return False
            added = db.execute("INSERT OR IGNORE INTO receipts(token) VALUES(?)", (self.token("usage"),)).rowcount
            if added:
                db.execute("INSERT INTO usage_counts VALUES(?,?,1) ON CONFLICT(profile,category) "
                           "DO UPDATE SET hits=hits+1", (self.profile, category))
            return bool(added)


def obligation(args):
    label, amount, currency = (args[field] for field in ("label", "amount", "currency"))
    if not isinstance(label, str) or label != " ".join(label.split()) or not 1 <= len(label) <= 64 or len(label.split()) > 8:
        raise ValueError("Use a short obligation label.")
    if (not any(c.isalpha() for c in label) or any(not (c.isalnum() or c in " .,'’()&/+-") for c in label)
            or SENSITIVE_LABEL.search(label) or PRIVATE_CONTENT.search(fold(label)) or SECRET.search(label)):
        raise ValueError("Use a short label without sensitive identifiers.")
    if not isinstance(amount, str) or not AMOUNT.fullmatch(amount) or not re.search("[1-9]", amount):
        raise ValueError("Use a positive exact decimal amount.")
    if not isinstance(currency, str) or not SYMBOL.fullmatch(currency) or currency.isdigit():
        raise ValueError("Use an uppercase currency code.")
    due = args.get("due_date")
    recurrence = args.get("recurrence")
    if due is not None:
        if not isinstance(due, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", due):
            raise ValueError("Use an ISO calendar date.")
        try:
            date.fromisoformat(due)
        except ValueError:
            raise ValueError("Invalid calendar date.") from None
    if recurrence is not None and recurrence not in RECURRENCES:
        raise ValueError("Unsupported recurrence.")
    if due is None and recurrence is None:
        raise ValueError("An obligation needs a due date or recurrence.")
    return {"label": label, "amount": amount, "currency": currency, "due_date": due, "recurrence": recurrence}
