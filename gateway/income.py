import hmac
import re
import time
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal

from banking import hermes_mcp
from .analytics import database_path, spending_notice
from .belocito_memory import IDENTITY, fold


def income_command(text):
    phrase = fold(text.strip()).rstrip(".")
    for language, enable, disable, at in (
        ("es", "activa avisos de ingresos", "desactiva avisos de ingresos", "al"),
        ("en", "enable income alerts", "disable income alerts", "at"),
    ):
        if phrase == disable:
            return "disable", language, None
        match = re.fullmatch(enable + r"(?: " + at + r" ([1-9][0-9]?|100) ?%)?", phrase)
        if match:
            return "enable", language, int(match[1]) if match[1] else None
    return None


def connection_scope(memory, binding, session):
    if not isinstance(binding, str) or not IDENTITY.fullmatch(binding):
        return None
    if session is not None and (not isinstance(session, str) or not IDENTITY.fullmatch(session)):
        return None
    identity = f"income:{binding}:{session or ''}".encode("ascii")
    return hmac.digest(bytes.fromhex(memory.profile), identity, "sha256").hex()


def broker(binding, request):
    return hermes_mcp.rpc_request(binding, hermes_mcp.GRANT_DIRECTORY, request)


def now():
    return datetime.now(timezone.utc).isoformat()


def income_preference(command, memory, binding, *, session=None, retry=False, channel="whatsapp"):
    action, language, share = command
    english = language == "en"
    scope = connection_scope(memory, binding, session)
    duplicate = "That request was already received." if english else "Ya recibí esa solicitud."
    token = memory.token("income-preference")
    with closing(memory.connect()) as db, db:
        if retry or db.execute("SELECT 1 FROM receipts WHERE token=?", (token,)).fetchone():
            return duplicate
        if action == "enable":
            try:
                available = scope and broker(binding, {"op": "income_available"}) == {"available": True}
            except (ValueError, OSError):
                available = False
            if not available:
                return ("To enable income alerts, link a belo connector with transaction history access." if english else
                        "Para activar los avisos, vincula un conector de belo con acceso al historial de movimientos.")
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("INSERT OR IGNORE INTO receipts(token) VALUES(?)", (token,)).rowcount:
            return duplicate
        previous = db.execute("SELECT scope FROM income_preferences WHERE profile=?", (memory.profile,)).fetchone()
        if action == "disable" or previous and previous["scope"] != scope:
            db.execute("DELETE FROM income_followups WHERE profile=?", (memory.profile,))
            db.execute("DELETE FROM income_questions WHERE profile=?", (memory.profile,))
            db.execute("DELETE FROM income_preferences WHERE profile=?", (memory.profile,))
        if action == "disable":
            return "Income alerts are off." if english else "Desactivé los avisos de ingresos."
        db.execute("""INSERT INTO income_preferences(profile,scope,since,page,share,language) VALUES(?,?,?,1,?,?)
                      ON CONFLICT(profile) DO UPDATE SET share=excluded.share, language=excluded.language""",
                   (memory.profile, scope, now(), share, language))
        fraction = f"{share}%" if share is not None else ("a percentage" if english else "un porcentaje")
        if channel == "telegram":
            if english:
                return (f"With your Mac and connector online, I’ll message you here when a belo deposit settles "
                        f"and ask whether you want to set aside or convert {fraction}. To stop, write “disable income alerts”.")
            return (f"Con la Mac y el conector en línea, te avisaré por Telegram cuando se acredite un depósito "
                    f"en belo y te preguntaré si quieres apartar o convertir {fraction}. Para desactivarlo, "
                    "escribe «desactiva avisos de ingresos».")
        if english:
            return (f"With your Mac and connector online, I’ll check for new settled belo deposits during the 24 hours "
                    f"after you message me and ask whether you want to set aside or convert {fraction}. "
                    "To stop, write “disable income alerts”.")
        return (f"Con la Mac y el conector en línea, revisaré los depósitos acreditados en belo durante las 24 horas "
                f"posteriores a tu mensaje y te preguntaré si quieres apartar o convertir {fraction}. "
                "Para desactivarlo, escribe «desactiva avisos de ingresos».")


def question(share, language):
    if language == "en":
        fraction = f"{share}%" if share is not None else "a percentage"
        detail = "Reply yes to calculate it or send another percentage." if share else "Tell me the percentage to calculate."
        return f"A deposit arrived in belo. Would you like to set aside or convert {fraction} of it? {detail}"
    fraction = f"el {share}%" if share is not None else "un porcentaje"
    detail = "Responde sí para calcularlo o dime otro porcentaje." if share else "Dime qué porcentaje quieres calcular."
    return f"Recibiste un depósito en belo. ¿Quieres apartar o convertir {fraction} de ese ingreso? {detail}"


def income_decision(text, configured_share):
    phrase = fold(text.strip()).strip(".!¡ ")
    if re.fullmatch(r"no(?:,? (?:gracias|thanks))?", phrase):
        return "no"
    if re.fullmatch(r"(?:si|yes)(?:,? (?:por favor|please))?", phrase):
        return str(configured_share) if configured_share is not None else "need_percentage"
    match = re.fullmatch(r"(?:(?:si|yes),? )?(?:el )?([1-9][0-9]?|100)\s*(?:%|por ciento|percent)", phrase)
    return match[1] if match else None


def income_followup(text, memory, binding, *, session=None, retry=False, classify=None):
    scope = connection_scope(memory, binding, session)
    if scope is None:
        return None
    with closing(memory.connect()) as db, db:
        row = db.execute("""SELECT f.*, p.since, q.event, q.through, q.page, q.share FROM income_followups f
                            JOIN income_preferences p USING(profile)
                            JOIN income_questions q ON q.profile=f.profile AND q.turn=f.asked_turn
                            WHERE p.profile=? AND p.scope=? AND f.expires>?""",
                         (memory.profile, scope, time.time())).fetchone()
        if row is None or row["asked_turn"] == memory.turn:
            return None
        fingerprint = hmac.digest(bytes.fromhex(scope), text.encode(), "sha256").hex()
        if row["response_turn"] == memory.turn:
            if fingerprint != row["response_fingerprint"]:
                return None
            decision = row["decision"]
        elif retry or row["response_turn"] and row["decision"] not in ("need_percentage", "clarify"):
            return None
        else:
            decision = income_decision(text, row["share"])
            if decision is None and classify is not None:
                choice = classify(text)
                if choice == "accept":
                    decision = str(row["share"]) if row["share"] else "need_percentage"
                elif choice == "decline":
                    decision = "no"
                elif choice != "unrelated":
                    decision = "clarify"
            changed = db.execute("""UPDATE income_followups SET response_turn=?,decision=?,response_fingerprint=?
                                    WHERE profile=? AND asked_turn=? AND response_turn IS ? AND expires>?""",
                                 (memory.turn, decision, fingerprint, memory.profile, row["asked_turn"],
                                  row["response_turn"], time.time()))
            if not changed.rowcount:
                return None
    english = row["language"] == "en"
    if not decision:
        return None
    if decision == "no":
        return "Okay, we’ll skip this deposit." if english else "De acuerdo, omitimos este depósito."
    if decision in ("need_percentage", "clarify"):
        return ("What percentage of this deposit should I calculate? For example, reply “20%”." if english else
                "¿Qué porcentaje de este depósito quieres calcular? Por ejemplo, responde «20%».")
    try:
        share = broker(binding, {"op": "income_share", "share": int(decision), "scope": scope, "event": row["event"],
                                 "from": row["since"], "to": row["through"], "page": row["page"]})
    except (OSError, ValueError):
        share = {}
    with closing(memory.connect()) as db:
        current = db.execute("""SELECT 1 FROM income_followups f JOIN income_preferences p USING(profile)
                                WHERE p.profile=? AND p.scope=? AND f.asked_turn=? AND f.response_turn=?""",
                             (memory.profile, scope, row["asked_turn"], memory.turn)).fetchone()
        if not current:
            return None
    amount, unit = share.get("amount"), share.get("currency")
    if (share.keys() == {"amount", "currency"} and isinstance(amount, str)
            and re.fullmatch(r"(?:0|[1-9][0-9]{0,35})(?:\.[0-9]{1,20})?", amount) and Decimal(amount) > 0
            and isinstance(unit, str) and re.fullmatch(r"[a-zA-Z][a-zA-Z0-9]{0,19}", unit)):
        if english:
            return (f"{decision}% of that deposit is {amount} {unit}. To review a quote, "
                    "send the amount and both currencies for a conversion, or the amount, currency and destination for a transfer.")
        return (f"El {decision}% de ese depósito equivale a {amount} {unit}. Para revisar una cotización, "
                "envíame el importe y ambas monedas para una conversión, o el importe, la moneda y el destino para una transferencia.")
    return ("I couldn’t verify the original amount again. What exact amount, currency and destination would you like "
            "to review?" if english else "No pude verificar de nuevo el importe original. "
            "¿Qué importe exacto, moneda y destino quieres revisar?")


def activate_followup(db, memory, language):
    changed = db.execute("UPDATE income_questions SET delivered=1 WHERE profile=? AND turn=? AND delivered=0",
                         (memory.profile, memory.turn))
    if changed.rowcount:
        db.execute("""INSERT OR REPLACE INTO income_followups(profile,asked_turn,expires,language)
                      VALUES(?,?,?,?)""", (memory.profile, memory.turn, time.time() + 1800, language))
    return bool(changed.rowcount)


def income_delivered(memory, binding, *, session):
    scope = connection_scope(memory, binding, session)
    if scope is None:
        return False
    if spending_notice(database_path(memory.path), memory.profile, binding, session, memory.turn, delivered=True):
        return True
    with closing(memory.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("""SELECT q.language FROM income_questions q JOIN income_preferences p USING(profile)
                            WHERE p.profile=? AND p.scope=? AND q.turn=?""",
                         (memory.profile, scope, memory.turn)).fetchone()
        return bool(row and activate_followup(db, memory, row["language"]))


def awaiting_income_answer(db, profile):
    return db.execute("""SELECT 1 FROM income_followups WHERE profile=? AND expires>?
                         AND (response_turn IS NULL OR decision IN ('need_percentage','clarify'))""",
                      (profile, time.time())).fetchone() is not None


def next_income_prompt(memory, binding, *, session=None, retry=False, background=False):
    scope = connection_scope(memory, binding, session)
    if scope is None:
        return None
    if session and background:
        memory.bind_analytics(binding, session)
        if memory.pending_alert():
            return None
    owner = (memory.profile, scope)
    with closing(memory.connect()) as db, db:
        settings = db.execute("SELECT * FROM income_preferences WHERE profile=? AND scope=?", owner).fetchone()
        if settings:
            prior = db.execute("SELECT share,language FROM income_questions WHERE profile=? AND turn=?",
                               (memory.profile, memory.turn)).fetchone()
            if prior:
                return question(*prior)
        if retry or background and awaiting_income_answer(db, memory.profile):
            return None
        if background:
            notice = spending_notice(database_path(memory.path), memory.profile, binding, session, memory.turn)
            if notice:
                return notice
        if settings is None:
            return None
        if settings["through"] is None:
            db.execute("UPDATE income_preferences SET through=? WHERE profile=? AND scope=? AND through IS NULL",
                       (now(), *owner))
            settings = db.execute("SELECT * FROM income_preferences WHERE profile=? AND scope=?", owner).fetchone()
            if settings is None:
                return None
    since, through, page = settings["since"], settings["through"], settings["page"]
    try:
        result = broker(binding, {"op": "income_page", "from": since, "to": through, "page": page})
    except (OSError, ValueError):
        return None
    deposits, next_page = result.get("deposits"), result.get("next")
    if (result.keys() != {"deposits", "next"} or not isinstance(deposits, list) or len(deposits) > 50
            or any(not isinstance(item, str) or not IDENTITY.fullmatch(item) for item in deposits)
            or next_page is not None and (type(next_page) is not int or next_page != page + 1)):
        return None
    with closing(memory.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        current = db.execute("SELECT * FROM income_preferences WHERE profile=? AND scope=?", owner).fetchone()
        if current is None or current["since"] != since:
            return None
        prior = db.execute("SELECT share,language FROM income_questions WHERE profile=? AND turn=?",
                           (memory.profile, memory.turn)).fetchone()
        if prior:
            return question(*prior)
        if current["through"] != through or current["page"] != page or background and awaiting_income_answer(db, memory.profile):
            return None
        for deposit in deposits:
            event = hmac.digest(bytes.fromhex(scope), bytes.fromhex(deposit), "sha256").hex()
            claimed = db.execute("""INSERT OR IGNORE INTO income_questions(profile,event,turn,share,language,through,page)
                                    VALUES(?,?,?,?,?,?,?)""",
                                 (memory.profile, event, memory.turn, current["share"], current["language"], through, page))
            if claimed.rowcount:
                if not background:
                    activate_followup(db, memory, current["language"])
                return question(current["share"], current["language"])
        db.execute("UPDATE income_preferences SET through=?,page=? WHERE profile=? AND scope=?",
                   (through if next_page else None, next_page or 1, *owner))
    return None
