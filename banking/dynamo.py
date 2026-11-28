import copy
import hashlib
import json
import random
import time
import uuid
from contextlib import nullcontext
from functools import partial

from .ledger import Ledger, _integer, _label


WALLET = "wallet"
PARTITION = "BANK#SYNTHETIC"
HISTORY_LIMIT = 100
METHODS = frozenset(("state", "get", "propose", "decide", "set_budget", "savings_income", "allocate_income",
                     "review_charge", "propose_exchange", "simulate_lost_response", "reconcile"))


class WalletUnavailable(Exception):
    pass


def named_key(prefix, name):
    return prefix + "#" + hashlib.sha256(name.encode("utf-8")).hexdigest()


def expiry_key(op):
    return f"due#{op['expires_at']:016d}#{op['id']}"


def initial_wallet(balance):
    return dict(balance=balance, budget_limit=200000, spent=80000, usd_balance=0, tax_reserve=0,
                card_state="active", reserved=0, funds_reserved=0, usd_reserved=0)


class DynamoTable:
    def __init__(self, name, client=None):
        if client is None:
            import boto3
            from botocore.config import Config
            client = boto3.client("dynamodb", config=Config(connect_timeout=3, read_timeout=5,
                                                            retries={"mode": "standard", "total_max_attempts": 3}))
        self.client = client
        self.name = name

    def key(self, sort):
        return {"pk": {"S": PARTITION}, "sk": {"S": sort}}

    def _read_call(self, operation, **params):
        try:
            return operation(TableName=self.name, ConsistentRead=True, **params)
        except Exception as exc:
            raise WalletUnavailable("Unable to read the wallet.") from exc

    def read(self, sort):
        item = self._read_call(self.client.get_item, Key=self.key(sort)).get("Item")
        return json.loads(item["data"]["S"]) if item else None

    def range(self, start, end, limit, newest=False):
        result = self._read_call(self.client.query, Limit=limit, ScanIndexForward=not newest,
                                 KeyConditionExpression="pk = :pk AND sk BETWEEN :start AND :end",
                                 ExpressionAttributeValues={":pk": {"S": PARTITION}, ":start": {"S": start},
                                                            ":end": {"S": end}})
        return [json.loads(item["data"]["S"]) for item in result["Items"]]

    def commit(self, version, wallet, writes):
        updated = dict(wallet, version=version + 1)
        item = dict(self.key(WALLET), data={"S": json.dumps(updated)}, revision={"N": str(version + 1)})
        put = {"TableName": self.name, "Item": item, "ConditionExpression": "attribute_not_exists(pk)"}
        if version:
            put.update(ConditionExpression="revision = :rev", ExpressionAttributeValues={":rev": {"N": str(version)}})
        actions = [{"Put": put}]
        for sk, value in writes.items():
            if value is None:
                actions.append({"Delete": {"TableName": self.name, "Key": self.key(sk)}})
            else:
                record = dict(self.key(sk), data={"S": json.dumps(value, separators=(",", ":"))})
                actions.append({"Put": {"TableName": self.name, "Item": record}})
        try:
            self.client.transact_write_items(TransactItems=actions, ClientRequestToken=uuid.uuid4().hex)
        except self.client.exceptions.TransactionCanceledException as exc:
            reasons = {reason.get("Code") for reason in exc.response.get("CancellationReasons", [])}
            if reasons and not reasons.issubset({"None", "ConditionalCheckFailed", "TransactionConflict"}):
                raise WalletUnavailable("Unable to persist the wallet operation.") from exc
            return False
        except Exception as exc:
            raise WalletUnavailable("Unable to confirm the wallet operation.") from exc
        return True


class DynamoLedger:
    def __init__(self, table, *, initial_balance=300000, clock=time.time, ttl_seconds=900):
        self.table = table
        self.initial_balance = _integer(initial_balance, "initial balance")
        self.ttl_seconds = _integer(ttl_seconds, "quote lifetime", 1)
        self.clock = clock

    def close(self):
        return None

    def __getattr__(self, name):
        if name in METHODS:
            return partial(self.run, name)
        raise AttributeError(name)

    def run(self, method, *args, **kwargs):
        for attempt in range(12):
            transaction = WalletTransaction(self)
            expired = transaction.expire_due()
            if expired:
                if transaction.commit():
                    continue
            else:
                try:
                    result = getattr(transaction, method)(*args, **kwargs)
                except (ValueError, KeyError):
                    if transaction.current_version():
                        raise
                else:
                    if transaction.commit():
                        return result
            time.sleep(random.uniform(0, min(0.08, 0.002 * (2 ** attempt))))
        raise WalletUnavailable("The wallet is busy. Retry this request.")


class WalletTransaction(Ledger):
    def __init__(self, ledger):
        self.table = ledger.table
        wallet = self.table.read(WALLET) or initial_wallet(ledger.initial_balance)
        self.version = wallet.pop("version", 0)
        self.wallet = wallet
        self.original = wallet.copy()
        self.clock = ledger.clock
        self.ttl_seconds = ledger.ttl_seconds
        self.now = int(self.clock())
        self.writes = {}

    def _transaction(self):
        return nullcontext()

    def current_version(self):
        wallet = self.table.read(WALLET)
        return (wallet["version"] if wallet else 0) == self.version

    def commit(self):
        if self.writes or self.wallet != self.original or not self.version:
            return self.table.commit(self.version, self.wallet, self.writes)
        return self.current_version()

    def load(self, key):
        if key in self.writes:
            return copy.deepcopy(self.writes[key])
        return self.table.read(key)

    def expire_due(self):
        due = self.table.range("due#", f"due#{self.now:016d}#~", 12)
        for entry in due:
            op = self._read(entry["id"])
            if op["status"] == "pending" and op["expires_at"] <= self.now:
                self._finish(op, "expired", "Approval expired")
        return bool(due)

    def _totals(self):
        w = self.wallet
        return dict(w, currency="COP", available_budget=w["budget_limit"] - w["spent"] - w["reserved"],
                    available_funds=w["balance"] - w["funds_reserved"],
                    usd_spendable=w["usd_balance"] - w["tax_reserve"] - w["usd_reserved"])

    def _state(self):
        result = self._totals()
        operations = self.table.range("op#", "op#~", HISTORY_LIMIT, newest=True)
        result["operations"] = operations
        result["receipts"] = [op["receipt"] for op in operations if op["receipt"]]
        result["pots"] = {pot["name"]: pot["balance"] for pot in self.table.range("pot#", "pot#~", HISTORY_LIMIT)}
        result["invoices"] = self.table.range("invoice#", "invoice#~", HISTORY_LIMIT)
        return result

    def _existing(self, request_id, payload):
        _label(request_id, "request ID")
        previous = self.load(named_key("request", request_id))
        if previous is None:
            return None
        if previous["payload"] != payload:
            raise ValueError("This request ID already belongs to a different event")
        return self._read(previous["id"])

    def _read(self, operation_id):
        op = self.load("op#" + operation_id)
        if op is None:
            raise KeyError(operation_id)
        return op

    def _create(self, request_id, payload, kind, payee, amount, currency, status, reason,
                *, details=None, shortfall=0):
        operation_id = f"{self.version + 1:016x}" + uuid.uuid4().hex
        op = dict(id=operation_id, request_id=request_id, kind=kind, payee=payee, amount=amount,
                  currency=currency, status=status, reason=reason, shortfall=shortfall, details=details or {},
                  created_at=self.now, expires_at=self.now + self.ttl_seconds, fee=0, receipt=None)
        if status == "pending":
            self.adjust_hold(op, 1)
            self.writes[expiry_key(op)] = {"id": operation_id}
            if kind == "bill":
                self.writes[named_key("bill", op["details"]["invoice_id"] or operation_id)] = {"id": operation_id}
        op["remaining_budget"] = self._totals()["available_budget"]
        self.writes["op#" + operation_id] = op
        self.writes[named_key("request", request_id)] = {"id": operation_id, "payload": payload}
        return op

    def adjust_hold(self, op, sign):
        amount = op["amount"] * sign
        if op["kind"] in ("bill", "savings"):
            self.wallet["funds_reserved"] += amount
        if op["kind"] == "bill":
            self.wallet["reserved"] += amount
        if op["kind"] == "exchange":
            self.wallet["usd_reserved"] += amount

    def _finish(self, op, status, reason):
        if op["status"] == "pending":
            self.writes[expiry_key(op)] = None
        if status != "unknown":
            self.adjust_hold(op, -1)
        if op["kind"] == "bill" and status in ("rejected", "expired"):
            self.writes[named_key("bill", op["details"]["invoice_id"] or op["id"])] = None
        op.update(status=status, reason=reason)
        self.writes["op#" + op["id"]] = op

    def _set_wallet(self, **fields):
        self.wallet.update(fields)

    def _invoice_in_use(self, invoice_id):
        return self.load(named_key("bill", invoice_id)) is not None

    def _incoming_invoice(self, invoice):
        return self.load(named_key("invoice#incoming", invoice))

    def _record_invoice(self, invoice, direction, operation_id):
        self.writes[named_key("invoice#" + direction, invoice)] = dict(id=invoice, direction=direction,
                                                                      operation_id=operation_id)

    def _pot_balance(self, name):
        pot = self.load(named_key("pot", name))
        return pot["balance"] if pot else 0

    def _set_pot(self, name, balance):
        self.writes[named_key("pot", name)] = {"name": name, "balance": balance}

    def _record_receipt(self, op, receipt_id, created_at, balance, available_budget):
        receipt = {field: op[field] for field in ("kind", "payee", "amount", "currency", "fee")}
        receipt.update(id=receipt_id, operation_id=op["id"], created_at=created_at, balance=balance,
                       available_budget=available_budget)
        self.writes["op#" + op["id"]]["receipt"] = receipt

    def _save_outcome(self, operation_id, outcome):
        self.writes["outcome#" + operation_id] = outcome

    def _outcome(self, operation_id):
        return self.load("outcome#" + operation_id)
