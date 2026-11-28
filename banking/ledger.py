import json
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager


MAX_INTEGER = (1 << 63) - 1
EXCHANGE_RATE = 4000


def _integer(value, label, minimum=0, maximum=MAX_INTEGER):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{label} must be a whole number between {minimum} and {maximum}")
    return value


def _label(value, label):
    if not isinstance(value, str) or not value.strip() or len(value) > 256:
        raise ValueError(f"{label} must contain 1 to 256 characters")
    return value.strip()


def _flag(value):
    if type(value) is not bool:
        raise ValueError("capability must be a boolean")
    return value


class Ledger:
    def __init__(self, path, *, initial_balance=300000, ttl_seconds=900, clock=time.time):
        self.ttl_seconds = _integer(ttl_seconds, "quote lifetime", 1)
        self.clock = clock
        _integer(initial_balance, "initial balance")
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, timeout=10, isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS wallet (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                balance INTEGER NOT NULL, budget_limit INTEGER NOT NULL, spent INTEGER NOT NULL,
                usd_balance INTEGER NOT NULL, tax_reserve INTEGER NOT NULL, card_state TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS operations (
                id TEXT PRIMARY KEY, request_id TEXT NOT NULL UNIQUE, payload TEXT NOT NULL,
                kind TEXT NOT NULL, payee TEXT NOT NULL, amount INTEGER NOT NULL, currency TEXT NOT NULL,
                status TEXT NOT NULL, reason TEXT NOT NULL, shortfall INTEGER NOT NULL,
                remaining_budget INTEGER NOT NULL, details TEXT NOT NULL, created_at INTEGER NOT NULL,
                expires_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS provider_results (
                operation_id TEXT PRIMARY KEY REFERENCES operations(id), outcome TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS receipts (
                id TEXT PRIMARY KEY, operation_id TEXT NOT NULL UNIQUE REFERENCES operations(id),
                created_at INTEGER NOT NULL, balance INTEGER NOT NULL, available_budget INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS pots (name TEXT PRIMARY KEY, balance INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS invoices (
                id TEXT NOT NULL, direction TEXT NOT NULL, operation_id TEXT NOT NULL REFERENCES operations(id),
                PRIMARY KEY (id, direction)
            );
        """)
        self.db.execute("INSERT OR IGNORE INTO wallet VALUES (1, ?, 200000, 80000, 0, 0, 'active')",
                        (initial_balance,))

    def close(self):
        with self.lock:
            self.db.close()

    @contextmanager
    def _transaction(self):
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                self.db.execute("""
                    UPDATE operations SET status='expired', reason='Approval expired'
                    WHERE status='pending' AND expires_at <= ?
                """, (int(self.clock()),))
                yield
                self.db.commit()
            except BaseException:
                self.db.rollback()
                raise

    def _totals(self):
        wallet = dict(self.db.execute("SELECT * FROM wallet WHERE id=1").fetchone())
        del wallet["id"]
        holds = self.db.execute("""
            SELECT
                COALESCE(SUM(CASE WHEN kind='bill' THEN amount ELSE 0 END), 0),
                COALESCE(SUM(CASE WHEN kind IN ('bill','savings') THEN amount ELSE 0 END), 0),
                COALESCE(SUM(CASE WHEN kind='exchange' THEN amount ELSE 0 END), 0)
            FROM operations WHERE status IN ('pending','unknown')
        """).fetchone()
        wallet.update(currency="COP", reserved=holds[0], funds_reserved=holds[1], usd_reserved=holds[2],
                      available_budget=wallet["budget_limit"] - wallet["spent"] - holds[0],
                      available_funds=wallet["balance"] - holds[1],
                      usd_spendable=wallet["usd_balance"] - wallet["tax_reserve"] - holds[2])
        return wallet

    def _read(self, operation_id):
        row = self.db.execute("SELECT * FROM operations WHERE id=?", (operation_id,)).fetchone()
        if row is None:
            raise KeyError(operation_id)
        result = dict(row)
        del result["payload"]
        result["details"] = json.loads(result["details"])
        receipt = self.db.execute("SELECT * FROM receipts WHERE operation_id=?", (operation_id,)).fetchone()
        result["receipt"] = dict(receipt) if receipt is not None else None
        result["fee"] = 0
        if receipt is not None:
            for field in ("kind", "payee", "amount", "currency", "fee"):
                result["receipt"][field] = result[field]
        return result

    def get(self, operation_id):
        with self._transaction():
            return self._read(_label(operation_id, "operation ID"))

    def _state(self):
        result = self._totals()
        rows = self.db.execute("SELECT id FROM operations ORDER BY rowid DESC").fetchall()
        result["operations"] = [self._read(row["id"]) for row in rows]
        result["receipts"] = [op["receipt"] for op in result["operations"] if op["receipt"]]
        result["pots"] = dict(self.db.execute("SELECT name, balance FROM pots"))
        result["invoices"] = [dict(row) for row in self.db.execute("SELECT * FROM invoices ORDER BY rowid")]
        return result

    def state(self):
        with self._transaction():
            return self._state()

    def set_budget(self, limit):
        _integer(limit, "budget limit")
        with self._transaction():
            totals = self._totals()
            if limit < totals["spent"] + totals["reserved"]:
                raise ValueError("The limit must cover settled spending and current reservations")
            self._set_wallet(budget_limit=limit)
            return self._state()

    def _existing(self, request_id, payload):
        _label(request_id, "request ID")
        row = self.db.execute("SELECT id, payload FROM operations WHERE request_id=?", (request_id,)).fetchone()
        if row is None:
            return None
        if json.loads(row["payload"]) != payload:
            raise ValueError("This request ID already belongs to a different event")
        return self._read(row["id"])

    def _create(self, request_id, payload, kind, payee, amount, currency, status, reason,
                *, details=None, shortfall=0):
        operation_id = uuid.uuid4().hex
        now = int(self.clock())
        remaining = self._totals()["available_budget"]
        if status == "pending" and kind == "bill":
            remaining -= amount
        self.db.execute("""
            INSERT INTO operations
            (id,request_id,payload,kind,payee,amount,currency,status,reason,shortfall,
             remaining_budget,details,created_at,expires_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """, (operation_id, request_id, json.dumps(payload), kind, payee, amount, currency, status,
              reason, shortfall, remaining, json.dumps(details or {}), now, now + self.ttl_seconds))
        return self._read(operation_id)

    def propose(self, request_id, payee, amount, currency="COP", *, invoice_id=None):
        payee = _label(payee, "payee")
        _integer(amount, "amount", 1)
        currency = _label(currency, "currency").upper()
        if invoice_id is not None:
            invoice_id = _label(invoice_id, "invoice ID")
        payload = ["bill", payee, amount, currency, invoice_id]
        with self._transaction():
            existing = self._existing(request_id, payload)
            if existing:
                return existing
            totals = self._totals()
            details = {"invoice_id": invoice_id, "funds_shortfall": 0, "budget_shortfall": 0}
            status, reason, shortfall = "pending", "Awaiting approval", 0
            if currency != "COP":
                status, reason = "blocked", "Bills in this wallet require COP"
            elif invoice_id and self._invoice_in_use(invoice_id):
                status, reason = "blocked", "Invoice already has a pending or settled payment"
            else:
                details["funds_shortfall"] = max(0, amount - totals["available_funds"])
                details["budget_shortfall"] = max(0, amount - totals["available_budget"])
                shortfall = max(details["funds_shortfall"], details["budget_shortfall"])
                if shortfall:
                    status = "blocked"
                    reasons = []
                    if details["funds_shortfall"]:
                        reasons.append(f"Wallet shortfall: COP {details['funds_shortfall']:,}")
                    if details["budget_shortfall"]:
                        reasons.append(f"Budget shortfall: COP {details['budget_shortfall']:,}")
                    reason = ". ".join(reasons)
            return self._create(request_id, payload, "bill", payee, amount, currency, status, reason,
                                details=details, shortfall=shortfall)

    def _invoice_in_use(self, invoice_id):
        rows = self.db.execute("""
            SELECT id, details FROM operations WHERE kind='bill' AND status IN ('pending','unknown','approved')
        """)
        return any((json.loads(row["details"])["invoice_id"] or row["id"]) == invoice_id for row in rows)

    def savings_income(self, request_id, amount, percent, pot, funding_enabled=False):
        _integer(amount, "income amount", 1)
        _integer(percent, "savings percentage", 0, 100)
        pot = _label(pot, "pot")
        _flag(funding_enabled)
        payload = ["savings", amount, percent, pot, funding_enabled]
        with self._transaction():
            existing = self._existing(request_id, payload)
            if existing:
                return existing
            self._credit_cop(amount)
            share = amount * percent // 100
            status = "pending" if funding_enabled and share else "preview"
            reason = "Awaiting approval" if status == "pending" else "Preview only"
            return self._create(request_id, payload, "savings", pot, share, "COP", status, reason,
                                details={"income": amount, "percent": percent, "funding_enabled": funding_enabled})

    def _credit_cop(self, amount):
        totals = self._totals()
        _integer(totals["balance"] + amount + totals["usd_reserved"] * EXCHANGE_RATE, "resulting COP balance")
        self._set_wallet(balance=totals["balance"] + amount)

    def allocate_income(self, request_id, invoice, amount, percent, currency="USD", invoice_amount=None):
        invoice = _label(invoice, "invoice")
        _integer(amount, "income amount", 1)
        _integer(percent, "reserve percentage", 0, 100)
        currency = _label(currency, "currency").upper()
        if currency != "USD":
            raise ValueError("This income fixture requires USD")
        expected = amount if invoice_amount is None else _integer(invoice_amount, "invoice amount", 1)
        payload = ["allocation", invoice, amount, percent, currency, expected]
        with self._transaction():
            existing = self._existing(request_id, payload)
            if existing:
                return existing
            matched = self._incoming_invoice(invoice)
            if expected != amount or matched:
                return self._create(request_id, payload, "allocation", invoice, amount, currency, "review",
                                    "Confirm the matching invoice", details={"invoice_amount": expected})
            tax = amount * percent // 100
            totals = self._totals()
            usd = _integer(totals["usd_balance"] + amount, "resulting USD balance")
            self._set_wallet(usd_balance=usd, tax_reserve=totals["tax_reserve"] + tax)
            op = self._create(request_id, payload, "allocation", invoice, amount, currency, "allocated",
                              "Incoming payment matched", details={"tax": tax, "spendable": amount - tax})
            self._record_invoice(invoice, "incoming", op["id"])
            return op

    def propose_exchange(self, request_id, usd_amount):
        _integer(usd_amount, "USD amount", 1, MAX_INTEGER // EXCHANGE_RATE)
        payload = ["exchange", usd_amount]
        with self._transaction():
            existing = self._existing(request_id, payload)
            if existing:
                return existing
            totals = self._totals()
            shortfall = max(0, usd_amount - totals["usd_spendable"])
            status = "blocked" if shortfall else "pending"
            reason = "Insufficient spendable USD" if shortfall else "Awaiting exchange approval"
            if not shortfall:
                reserved_credit = totals["usd_reserved"] * EXCHANGE_RATE
                _integer(totals["balance"] + reserved_credit + usd_amount * EXCHANGE_RATE, "resulting COP balance")
            return self._create(request_id, payload, "exchange", "Synthetic COP wallet", usd_amount, "USD",
                                status, reason, details={"rate": EXCHANGE_RATE, "cop_credit": usd_amount * EXCHANGE_RATE},
                                shortfall=shortfall)

    def review_charge(self, request_id, merchant, expected, observed, freeze_enabled=False):
        merchant = _label(merchant, "merchant")
        _integer(expected, "expected charge")
        _integer(observed, "observed charge")
        _flag(freeze_enabled)
        payload = ["charge", merchant, expected, observed, freeze_enabled]
        with self._transaction():
            existing = self._existing(request_id, payload)
            if existing:
                return existing
            status, reason = "matched", "Posted charge matches the expected amount"
            if expected != observed:
                status = "pending" if freeze_enabled else "review"
                reason = "Awaiting approval to freeze card" if freeze_enabled else "Review the charge with the issuer"
            return self._create(request_id, payload, "freeze", merchant, observed, "COP", status, reason,
                                details={"expected": expected, "observed": observed, "difference": observed - expected,
                                         "freeze_enabled": freeze_enabled})

    def decide(self, operation_id, decision):
        if decision not in ("approve", "reject"):
            raise ValueError("Decision must be approve or reject")
        with self._transaction():
            op = self._read(operation_id)
            if op["status"] != "pending":
                return op
            if decision == "approve":
                self._settle(op)
            else:
                self._finish(op, "rejected", "Rejected by account holder")
            return self._read(operation_id)

    def _finish(self, op, status, reason):
        self.db.execute("UPDATE operations SET status=?,reason=? WHERE id=?", (status, reason, op["id"]))

    def _settle(self, op):
        self._finish(op, "approved", "Confirmed by synthetic wallet")
        amount = op["amount"]
        totals = self._totals()
        if op["kind"] == "bill":
            self._set_wallet(balance=totals["balance"] - amount, spent=totals["spent"] + amount)
            self._record_invoice(op["details"]["invoice_id"] or op["id"], "outgoing", op["id"])
        elif op["kind"] == "savings":
            new_balance = _integer(self._pot_balance(op["payee"]) + amount, "resulting pot balance")
            self._set_wallet(balance=totals["balance"] - amount)
            self._set_pot(op["payee"], new_balance)
        elif op["kind"] == "exchange":
            self._set_wallet(usd_balance=totals["usd_balance"] - amount,
                             balance=totals["balance"] + op["details"]["cop_credit"])
        elif op["kind"] == "freeze":
            self._set_wallet(card_state="frozen")
        else:
            raise ValueError("Unknown operation kind")
        totals = self._totals()
        self._record_receipt(op, uuid.uuid4().hex, int(self.clock()), totals["balance"], totals["available_budget"])

    def _set_wallet(self, **fields):
        assignments = ", ".join(f"{field}=?" for field in fields)
        self.db.execute(f"UPDATE wallet SET {assignments} WHERE id=1", tuple(fields.values()))

    def _incoming_invoice(self, invoice):
        return self.db.execute("SELECT 1 FROM invoices WHERE id=? AND direction='incoming'", (invoice,)).fetchone()

    def _record_invoice(self, invoice, direction, operation_id):
        self.db.execute("INSERT INTO invoices VALUES (?, ?, ?)", (invoice, direction, operation_id))

    def _pot_balance(self, name):
        row = self.db.execute("SELECT balance FROM pots WHERE name=?", (name,)).fetchone()
        return row[0] if row else 0

    def _set_pot(self, name, balance):
        self.db.execute("INSERT OR REPLACE INTO pots VALUES (?, ?)", (name, balance))

    def _record_receipt(self, op, receipt_id, created_at, balance, available_budget):
        self.db.execute("INSERT INTO receipts VALUES (?, ?, ?, ?, ?)",
                        (receipt_id, op["id"], created_at, balance, available_budget))

    def _save_outcome(self, operation_id, outcome):
        self.db.execute("INSERT INTO provider_results VALUES (?, ?)", (operation_id, outcome))

    def _outcome(self, operation_id):
        row = self.db.execute("SELECT outcome FROM provider_results WHERE operation_id=?", (operation_id,)).fetchone()
        return row[0] if row else None

    def simulate_lost_response(self, operation_id, outcome="approved"):
        if outcome not in ("approved", "rejected"):
            raise ValueError("Unknown provider outcome")
        with self._transaction():
            op = self._read(operation_id)
            if op["status"] == "pending":
                self._save_outcome(operation_id, outcome)
                self._finish(op, "unknown", "Provider response unavailable; checking original reference")
            return self._read(operation_id)

    def reconcile(self, operation_id):
        with self._transaction():
            op = self._read(operation_id)
            if op["status"] == "unknown":
                outcome = self._outcome(operation_id)
                if outcome == "approved":
                    self._settle(op)
                elif outcome == "rejected":
                    self._finish(op, "rejected", "Original provider reference confirmed rejection")
            return self._read(operation_id)
