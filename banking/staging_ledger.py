import hashlib
import json
import re
import sqlite3
import time
import uuid
from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_DOWN, localcontext

from .balance_data import AMOUNT, SYMBOL
from .belo_capabilities import instant
from .recurring_fixture import STATEMENT, monthly_charges
from .recurring_forecast import month_start
from .staging_catalog import STAGING_PREVIEWS


ACCOUNTS = {"luna": "Luna Vega", "sol": "Sol Ríos"}
USD_VALUE = {"USD": "1", "USDT": "1", "USDC": "1", "DAI": "1", "ARS": "0.001", "ARGT": "0.001",
             "BRL": "0.2", "EUR": "1.1", "BTC": "60000", "ETH": "2500", "COP": "0.00025", "SOL": "150"}
NETWORKS = ("BELOTAG", "ETHEREUM", "SOLANA", "ALIAS")
TURN = re.compile(r"[a-f0-9]{64}")
ASSET_LIMIT = 40
FIXTURE_CARD = "prepaid-fixture"
DAILY_MERCHANTS = (("food", "Panadería"), ("transport", "Metro"), ("food", "Cafetería"),
                   ("leisure", "Biblioteca"), ("transport", "Autobús"))



def binding_for(account):
    if account not in ACCOUNTS:
        raise ValueError("Unknown synthetic account.")
    return hashlib.sha256(("30x-staging:" + account).encode()).hexdigest()


def iso(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def asset(value):
    value = value.upper()
    if not SYMBOL.fullmatch(value) or value.isdigit():
        raise ValueError("Use a 2–12 character currency code.")
    return value


def amount(value):
    value = format(Decimal(value), "f")
    value = value.rstrip("0").rstrip(".") if "." in value else value
    if not AMOUNT.fullmatch(value):
        raise ValueError("Unsupported staging balance precision.")
    return value


def convert(quantity, source, target):
    if source == target:
        return quantity
    if source not in USD_VALUE or target not in USD_VALUE:
        raise ValueError("There is no synthetic exchange rate for this pair.")
    value = Decimal(quantity) * Decimal(USD_VALUE[source]) / Decimal(USD_VALUE[target])
    rounded = value.quantize(Decimal("0.000000000000000001"), rounding=ROUND_DOWN)
    if not rounded:
        raise ValueError("Amount is below the synthetic exchange precision.")
    return amount(rounded)


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def peer(account):
    return "sol" if account == "luna" else "luna"


def leg(account, pocket, unit, delta):
    return {"account": account, "pocket": pocket, "currency": unit, "delta": amount(delta)}


def wallet(account, unit, delta):
    return leg(account, "wallet", unit, delta)


def event(account, kind, unit, quantity, direction, category, description, **details):
    return {"account": account, "type": kind, "currency": unit, "amount": quantity, "direction": direction,
            "category": category, "description": description, **details}


class StagingLedger:
    def __init__(self, path, clock=time.time):
        self.path = path
        self.clock = clock
        with closing(self.connect()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS accounts(id TEXT PRIMARY KEY, card TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS recurring_statement_days(account TEXT PRIMARY KEY, through TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS fixture_days(account TEXT PRIMARY KEY, through TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS balances(account TEXT NOT NULL,pocket TEXT NOT NULL,currency TEXT NOT NULL,
                    balance TEXT NOT NULL,PRIMARY KEY(account,pocket,currency));
                CREATE TABLE IF NOT EXISTS vaults(id INTEGER PRIMARY KEY,account TEXT NOT NULL,name TEXT NOT NULL,
                    currency TEXT NOT NULL, UNIQUE(account,name));
                CREATE TABLE IF NOT EXISTS end_users(id INTEGER PRIMARY KEY,account TEXT NOT NULL,name TEXT NOT NULL,
                    UNIQUE(account,name));
                CREATE TABLE IF NOT EXISTS proposals(id TEXT PRIMARY KEY,account TEXT NOT NULL,turn TEXT NOT NULL,
                    fingerprint TEXT NOT NULL,operation TEXT NOT NULL,plan TEXT NOT NULL,quote TEXT NOT NULL,
                    state TEXT NOT NULL, expires REAL NOT NULL,UNIQUE(account,turn));
                CREATE TABLE IF NOT EXISTS collection_links(id TEXT PRIMARY KEY, merchant TEXT NOT NULL,
                    currency TEXT NOT NULL,amount TEXT NOT NULL,expires REAL NOT NULL,pending TEXT,paid TEXT);
                CREATE INDEX IF NOT EXISTS merchant_links ON collection_links(merchant,expires DESC);
                CREATE TABLE IF NOT EXISTS reservations(id TEXT PRIMARY KEY,account TEXT NOT NULL,pocket TEXT NOT NULL,
                    currency TEXT NOT NULL,amount TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS history(id TEXT NOT NULL,account TEXT NOT NULL,created TEXT NOT NULL,
                    currency TEXT NOT NULL,kind TEXT NOT NULL,body TEXT NOT NULL,PRIMARY KEY(id,account));
                CREATE INDEX IF NOT EXISTS history_account_created ON history(account,created DESC,id DESC);
            """)
        with self.transaction() as db:
            db.execute("""UPDATE history SET kind='transfer',body=json_set(body,'$.type','transfer')
                          WHERE kind='deposit' AND json_extract(body,'$.category')='transfer'
                          AND json_extract(body,'$.direction')='credit'""")
            if not db.execute("SELECT 1 FROM accounts").fetchone():
                self.seed(db)
                self.extend_fixture_days(db)
                self.extend_recurring_statement(db)

    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    @contextmanager
    def transaction(self):
        with localcontext() as precision, closing(self.connect()) as db, db:
            precision.prec = 90
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE proposals SET state='expired' WHERE state='awaiting_approval' AND expires<=?",
                       (self.clock(),))
            db.execute("DELETE FROM reservations WHERE id IN (SELECT id FROM proposals WHERE state='expired')")
            db.execute("UPDATE collection_links SET pending=NULL WHERE pending IN "
                       "(SELECT id FROM proposals WHERE state='expired')")
            self.extend_fixture_days(db)
            self.extend_recurring_statement(db)
            yield db

    def extend_fixture_days(self, db):
        now = datetime.fromtimestamp(self.clock(), timezone.utc)
        accounts = db.execute("SELECT a.id,d.through FROM accounts a LEFT JOIN fixture_days d ON a.id=d.account").fetchall()
        for account, through in accounts:
            if through:
                day = date.fromisoformat(through) + timedelta(days=1)
            else:
                first = db.execute("SELECT min(created) FROM history WHERE account=? AND "
                                   "coalesce(json_extract(body,'$.fundingSource'),'') != ?", (account, STATEMENT)).fetchone()[0]
                day = date.fromisoformat(first[:10]).replace(day=1) if first else now.date().replace(day=1)
            latest = None
            while day <= now.date():
                seed = hashlib.sha256(f"prepaid-fixture-v1:{account}:{day}".encode()).digest()
                stamp = datetime(day.year, day.month, day.day, 8 + seed[0] % 12, seed[1] % 60, tzinfo=timezone.utc)
                if stamp > now:
                    break
                if day.day == 1:
                    self.fixture_entry(db, account, stamp, "allowance", "100.00", "other", "Asignación de tarjeta prepaga")
                category, merchant = DAILY_MERCHANTS[seed[2] % len(DAILY_MERCHANTS)]
                cents = 100 + int.from_bytes(seed[3:5], "big") % 201
                self.fixture_entry(db, account, stamp, "payment", f"{cents // 100}.{cents % 100:02}", category, merchant)
                latest = day.isoformat()
                day += timedelta(days=1)
            if latest:
                db.execute("INSERT INTO fixture_days VALUES(?,?) ON CONFLICT(account) DO UPDATE SET through=excluded.through",
                           (account, latest))

    def extend_recurring_statement(self, db):
        today = datetime.fromtimestamp(self.clock(), timezone.utc).date()
        earliest = month_start(today, -12)
        accounts = db.execute("""SELECT a.id,p.through FROM accounts a LEFT JOIN recurring_statement_days p
                                 ON p.account=a.id""").fetchall()
        for account, through in accounts:
            since = max(earliest, date.fromisoformat(through) + timedelta(days=1)) if through else earliest
            if since > today:
                continue
            month = month_start(since, 0)
            while month <= today:
                for charge in monthly_charges(account, month):
                    posted = date.fromisoformat(charge["posted_on"])
                    if since <= posted <= today:
                        row = event(account, "payment", charge["currency"], str(charge["amount"]), "debit",
                                    charge["spending_category"], charge["merchant"], fundingSource=STATEMENT,
                                    obligationId=charge["id"], dueDate=charge["due_date"],
                                    receipt={"counterparty": {"name": charge["merchant"]}})
                        self.record(db, charge["transaction_id"], posted.isoformat() + "T00:00:00.000000Z", [row])
                month = month_start(month, 1)
            db.execute("""INSERT INTO recurring_statement_days VALUES(?,?) ON CONFLICT(account) DO UPDATE
                          SET through=excluded.through""", (account, today.isoformat()))

    def fixture_entry(self, db, account, stamp, kind, quantity, category, label):
        key = str(uuid.uuid5(uuid.NAMESPACE_OID, encode([FIXTURE_CARD, account, stamp.date().isoformat(), kind])))
        delta = -Decimal(quantity) if kind == "payment" else Decimal(quantity)
        self.apply(db, [leg(account, FIXTURE_CARD, "USDT", delta)])
        entry = event(account, kind, "USDT", quantity, "debit" if kind == "payment" else "internal",
                      category, label, fundingSource=FIXTURE_CARD,
                      receipt={"counterparty": {"name": label}, "network": "Tarjeta prepaga simulada"})
        self.record(db, key, iso(stamp.timestamp()), [entry])

    def balance(self, db, account, pocket, unit):
        row = db.execute("SELECT balance FROM balances WHERE account=? AND pocket=? AND currency=?",
                         (account, pocket, unit)).fetchone()
        return Decimal(row["balance"]) if row else Decimal(0)

    def available(self, db, account, pocket, unit):
        rows = db.execute("SELECT amount FROM reservations WHERE account=? AND pocket=? AND currency=?",
                          (account, pocket, unit))
        return self.balance(db, account, pocket, unit) - sum((Decimal(row[0]) for row in rows), Decimal(0))

    def apply(self, db, legs):
        for entry in legs:
            account, pocket, unit = entry["account"], entry["pocket"], entry["currency"]
            value = self.balance(db, account, pocket, unit) + Decimal(entry["delta"])
            if value < 0:
                raise ValueError("Insufficient synthetic funds.")
            db.execute("INSERT INTO balances VALUES(?,?,?,?) ON CONFLICT(account,pocket,currency) "
                       "DO UPDATE SET balance=excluded.balance", (account, pocket, unit, amount(value)))
            if pocket == "wallet" and db.execute("SELECT count(*) FROM balances WHERE account=? AND pocket='wallet'",
                                                  (account,)).fetchone()[0] > ASSET_LIMIT:
                raise ValueError("Staging account currency capacity reached.")

    def record(self, db, identifier, when, events):
        for item in events:
            account = item["account"]
            row = {key: value for key, value in item.items() if key != "account"}
            if row["type"] == "deposit" and row["category"] == "transfer" and row["direction"] == "credit":
                row["type"] = "transfer"
            row.update(id=identifier, status="success", createdAt=when)
            db.execute("INSERT INTO history VALUES(?,?,?,?,?,?)",
                       (identifier, account, when, row["currency"], row["type"], encode(row)))

    def seed(self, db):
        now = datetime.fromtimestamp(self.clock(), timezone.utc)
        for account, name in ACCOUNTS.items():
            db.execute("INSERT INTO accounts VALUES(?,'active')", (account,))
            db.execute("INSERT INTO vaults(account,name,currency) VALUES(?,?,?)", (account, "Viajes", "USDT"))
            db.execute("INSERT INTO end_users(account,name) VALUES(?,?)", (account, name))
            def movement(when, kind, unit, quantity, category, label):
                debit = kind != "deposit"
                change = -Decimal(quantity) if debit else Decimal(quantity)
                key = str(uuid.uuid5(uuid.NAMESPACE_OID, encode([account, when, label, unit])))
                self.apply(db, [wallet(account, unit, change)])
                self.record(db, key, when, [event(account, kind, unit, quantity, "debit" if debit else "credit",
                                                   category, label)])
            for months_ago in reversed(range(7)):
                month_number = now.year * 12 + now.month - 1 - months_ago
                year, month = divmod(month_number, 12)
                month += 1
                entries = [
                    (1, "deposit", "USDT", "2400" if account == "luna" else "1700", "salary", "Nómina simulada"),
                    (2, "payment", "USDT", "750", "housing", "Alquiler"),
                    (5, "payment", "USDT", str(90 + month * 2), "food", "Mercado"),
                    (9, "payment", "USDT", "42", "transport", "Transporte"),
                    (12, "payment", "USDT", str(26 + month), "shopping", "Compras"),
                    (17, "payment", "USDT", "65", "utilities", "Servicios"),
                    (21, "deposit", "USDT", str(180 + month), "freelance", "Proyecto independiente"),
                    (26, "payment", "USDT", str(25 + month), "leisure", "Cine y ocio"),
                ]
                if months_ago == 0:
                    entries.append((1, "payment", "USDT", "1500", "shopping", "Compra extraordinaria"))
                if months_ago == 6:
                    entries.extend((1, "deposit", unit, qty, "deposit", "Saldo inicial")
                                   for unit, qty in (("BRL", "500"), ("BTC", "0.02"), ("ETH", "1.5"),
                                                     ("USDC", "250"), ("ARS", "200000"), ("COP", "900000")))
                for day, kind, unit, qty, category, label in entries:
                    date = datetime(year, month, day, 0, tzinfo=timezone.utc)
                    if date <= now:
                        movement(iso(date.timestamp()), kind, unit, qty, category, label)

    def balances(self, db, account):
        rows = db.execute("SELECT currency FROM balances WHERE account=? AND pocket='wallet' ORDER BY currency",
                          (account,))
        return {"balances": [{"currency": row[0], "amount": amount(self.available(db, account, "wallet", row[0]))}
                             for row in rows]}

    def vault(self, db, account, vault_id):
        row = db.execute("SELECT * FROM vaults WHERE account=? AND id=?", (account, vault_id)).fetchone()
        if not row:
            raise ValueError("Synthetic vault unavailable.")
        return row

    def history(self, db, account, filters, *, include_start=False):
        conditions, values = ["account=?"], [account]
        start_clause = "created>=?" if include_start else "created>?"
        for field, clause in (("from", start_clause), ("to", "created<=?"), ("type", "kind=?"), ("currency", "currency=?")):
            if field in filters:
                value = filters[field]
                if field in ("from", "to"):
                    value = iso(instant(value).timestamp())
                if field == "currency":
                    value = asset(value)
                conditions.append(clause)
                values.append(value)
        clause = " AND ".join(conditions)
        page, limit = filters.get("page", 1), filters.get("limit", 20)
        if type(page) is not int or not 1 <= page <= 9007199254740991 or type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("Invalid history page.")
        count = db.execute("SELECT count(*) FROM history WHERE " + clause, values).fetchone()[0]
        rows = db.execute("SELECT body FROM history WHERE " + clause + " ORDER BY created DESC,id DESC LIMIT ? OFFSET ?",
                          [*values, limit, (page - 1) * limit])
        return {"data": [json.loads(row[0]) for row in rows],
                "pagination": {"currentPage": page, "nextPage": page+1 if page*limit < count else None, "total": count}}

    def plan(self, db, account, name, args):
        description, legs, events, action = "", [], [], None
        details = []
        def debit(unit, qty, kind, category, label):
            legs.append(wallet(account, unit, -Decimal(qty)))
            events.append(event(account, kind, unit, qty, "debit", category, label,
                                receipt={"debits": [{"amount": qty, "currency": unit}],
                                         "fee": "0", "feeCurrency": unit, "counterparty": {"name": label}}))
            details.extend([["Descuento del balance", f"{qty} {unit}"], ["Destino", label], ["Comisión", f"0 {unit}"]])
        if name == "belo_preview_transfer":
            unit = asset(args["currency"])
            qty = convert(args["quoteAmount"], asset(args.get("quoteCurrency", unit)), unit)
            destination, rail = args["address"], args["addressType"]
            if rail not in NETWORKS:
                raise ValueError("Choose an advertised staging network.")
            other = peer(account)
            if rail == "BELOTAG" and destination.lstrip("@").casefold() != other:
                raise ValueError("Use the other synthetic account's belotag.")
            debit(unit, qty, "transfer", "transfer", destination)
            details.append(["Red o vía", rail])
            if asset(args.get("quoteCurrency", unit)) != unit:
                details.append(["Importe solicitado", f"{args['quoteAmount']} {asset(args['quoteCurrency'])}"])
            if rail == "BELOTAG":
                legs.append(wallet(other, unit, qty))
                events.append(event(other, "transfer", unit, qty, "credit", "transfer", "@" + account))
        elif name == "belo_preview_pix_payout":
            debit("BRL", args["amount"], "pix_payout", "pix_payout", args["address"])
            details.append(["Titular simulado", ACCOUNTS[peer(account)]])
        elif name == "belo_preview_pay_collection_link":
            merchant = peer(account)
            link = db.execute("SELECT * FROM collection_links WHERE id=? AND merchant=? AND expires>? "
                              "AND pending IS NULL AND paid IS NULL",
                              (args["transactionId"], merchant, self.clock())).fetchone()
            if not link:
                raise ValueError("This staging collection link is unavailable.")
            qty, unit = link["amount"], link["currency"]
            action = ["collection_payment", link["id"], link["expires"]]
            debit(unit, qty, "payment", "payment", ACCOUNTS[merchant])
            details.extend([["Cobro simulado", link["id"]], ["Cuenta receptora", "@" + merchant]])
            legs.append(wallet(merchant, unit, qty))
            events.append(event(merchant, "deposit", unit, qty, "credit", "deposit", "Cobro de @" + account))
        elif name == "belo_preview_payment":
            debit(asset(args["currency"]), args["amount"], "payment", "payment", args["merchant"])
        elif name == "belo_preview_swap":
            base, quoted = (asset(part) for part in args["pairCode"].split("/"))
            if base == quoted:
                raise ValueError("Choose distinct currencies.")
            source, target = (base, quoted) if args["type"] == "SELL" else (quoted, base)
            denom = asset(args["quoteCurrency"])
            qty = convert(args["quoteAmount"], denom, source)
            credit = convert(args["quoteAmount"], denom, target)
            legs = [wallet(account, source, -Decimal(qty)), wallet(account, target, credit)]
            events.append(event(account, "swap", source, qty, "internal", "swap", f"{source}/{target}",
                                counterAmount=credit, counterCurrency=target))
            details = [["Descuento del balance", f"{qty} {source}"], ["Monto a recibir", f"{credit} {target}"],
                       ["Tipo de cambio simulado", f"1 {source} ≈ {convert('1', source, target)} {target}"],
                       ["Comisión", f"0 {source}"]]
        elif name in ("belo_preview_fund_vault", "belo_preview_withdraw_vault"):
            vault = self.vault(db, account, args["vaultId"])
            qty, unit, pocket = args["amount"], vault["currency"], str(vault["id"])
            source, target = ("wallet", pocket) if name == "belo_preview_fund_vault" else (pocket, "wallet")
            legs = [leg(account, source, unit, -Decimal(qty)), leg(account, target, unit, qty)]
            description = "Depósito en bóveda" if source == "wallet" else "Retiro de bóveda"
            events.append(event(account, "vault", unit, qty, "internal", "vault", description))
            details = [["Operación", description], ["Bóveda", f"{vault['name']} · ID {pocket}"],
                       ["Monto", f"{qty} {unit}"], ["Comisión", f"0 {unit}"]]
        elif name == "belo_preview_create_vault":
            action = ["vault", args["name"], asset(args["currency"])]
            details = [["Operación", "Crear bóveda"], ["Nombre", action[1]], ["Moneda", action[2]]]
        elif name == "belo_preview_set_card_status":
            action = ["card", args["status"]]
            details = [["Tarjeta simulada", ACCOUNTS[account]], ["Estado solicitado", args["status"]]]
        elif name == "belo_preview_create_end_user":
            action = ["end_user", args["name"]]
            details = [["Operación", "Registrar usuario ficticio"], ["Nombre", args["name"]]]
        elif name == "belo_create_collection_link":
            action = ["create_collection", asset(args["currency"]), args["amount"]]
        elif name == "belo_simulate_deposit":
            qty, unit = args["amount"], asset(args["currency"])
            legs = [wallet(account, unit, qty)]
            events.append(event(account, "deposit", unit, qty, "credit", "deposit", "Depósito simulado"))
        else:
            raise ValueError("Unknown synthetic operation.")
        return {"legs": legs, "events": events, "action": action}, details

    def propose(self, db, account, name, args, turn):
        if not isinstance(turn, str) or not TURN.fullmatch(turn):
            raise ValueError("A synthetic movement requires an idempotency key.")
        fingerprint = encode([name, args])
        previous = db.execute("SELECT * FROM proposals WHERE account=? AND turn=?", (account, turn)).fetchone()
        if previous:
            if previous["fingerprint"] != fingerprint:
                raise ValueError("This turn already identified a different operation.")
            return previous
        plan, details = self.plan(db, account, name, args)
        now = self.clock()
        identifier, expires = str(uuid.uuid4()), now + 600
        plan["createdAt"] = iso(now)
        action = plan["action"]
        if action and action[0] == "collection_payment":
            expires = min(expires, action[2])
            db.execute("UPDATE collection_links SET pending=? WHERE id=?", (identifier, action[1]))
        quote = {"id": identifier, "operation": name, "expires_at": iso(expires), "details": details}
        status = "awaiting_approval"
        for entry in plan["legs"]:
            delta = Decimal(entry["delta"])
            if delta < 0:
                if self.available(db, account, entry["pocket"], entry["currency"]) < -delta:
                    raise ValueError("Insufficient available synthetic funds.")
                db.execute("INSERT INTO reservations VALUES(?,?,?,?,?)",
                           (identifier, account, entry["pocket"], entry["currency"], amount(-delta)))
        if name == "belo_create_collection_link":
            db.execute("INSERT INTO collection_links(id,merchant,currency,amount,expires) VALUES(?,?,?,?,?)",
                       (identifier, account, action[1], action[2], now + 86400))
            status = "success"
        if name == "belo_simulate_deposit":
            self.apply(db, plan["legs"])
            self.record(db, identifier, iso(self.clock()), plan["events"])
            status = "success"
        db.execute("INSERT INTO proposals VALUES(?,?,?,?,?,?,?,?,?)",
                   (identifier, account, turn, fingerprint, name, encode(plan), encode(quote), status, expires))
        return db.execute("SELECT * FROM proposals WHERE id=?", (identifier,)).fetchone()

    def settle(self, db, row):
        plan, account = json.loads(row["plan"]), row["account"]
        action = plan["action"]
        if action:
            if action[0] == "vault":
                db.execute("INSERT INTO vaults(account,name,currency) VALUES(?,?,?)", (account, *action[1:]))
            elif action[0] == "card":
                db.execute("UPDATE accounts SET card=? WHERE id=?", (action[1], account))
            elif action[0] == "collection_payment":
                settled = db.execute("UPDATE collection_links SET paid=?,pending=NULL WHERE id=? AND pending=? "
                                     "AND expires>? AND paid IS NULL", (row["id"], action[1], row["id"], self.clock()))
                if settled.rowcount != 1:
                    raise ValueError("The collection link is no longer available.")
            elif action[0] == "end_user":
                db.execute("INSERT INTO end_users(account,name) VALUES(?,?)", (account, action[1]))
        self.apply(db, plan["legs"])
        self.record(db, row["id"], iso(self.clock()), plan["events"])

    def owner(self, account, message):
        if message.keys() != {"op", "id"} or message["op"] not in ("quote", "status", "confirm", "reject"):
            raise ValueError("Unknown owner operation.")
        with self.transaction() as db:
            row = db.execute("SELECT * FROM proposals WHERE account=? AND id=?", (account, message["id"])).fetchone()
            if not row or row["operation"] not in STAGING_PREVIEWS:
                return {"quote": None} if message["op"] == "quote" else {"status": "unknown"}
            if message["op"] == "quote":
                return {"quote": json.loads(row["quote"])}
            state = row["state"]
            if state == "awaiting_approval" and message["op"] in ("confirm", "reject"):
                state = "rejected"
                if message["op"] == "confirm":
                    db.execute("SAVEPOINT settlement")
                    try:
                        self.settle(db, row)
                        state = "success"
                    except (sqlite3.IntegrityError, ValueError):
                        db.execute("ROLLBACK TO settlement")
                        state = "failed"
                    db.execute("RELEASE settlement")
                db.execute("UPDATE proposals SET state=? WHERE id=?", (state, row["id"]))
                db.execute("DELETE FROM reservations WHERE id=?", (row["id"],))
                db.execute("UPDATE collection_links SET pending=NULL WHERE pending=?", (row["id"],))
            return {"status": state, "reference": row["id"]}
