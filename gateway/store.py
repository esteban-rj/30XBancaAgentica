import hashlib
import hmac
import re
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass
from typing import Callable, Optional


SENDER = re.compile(r"[0-9]{5,20}")


@dataclass
class GatewayState:
    binding: dict
    delivery: Optional[dict]
    check: Callable = lambda: None

    def revoke(self):
        self.binding = {"generation": self.binding.get("generation", 0) + 1}

    def bind_connector(self, digest):
        if digest != self.binding.get("belo_connector"):
            self.binding["belo_connector"] = digest
            self.binding.pop("legacy_connector", None)
            self.binding["generation"] = self.binding.get("generation", 0) + 1

    def redeem(self, sender, code, now):
        digest = hashlib.sha256(code.encode()).hexdigest()
        if (self.binding.get("invite") == sender and self.binding.get("expires", 0) > now
                and hmac.compare_digest(self.binding["digest"], digest) and not self.binding.get("sender")):
            self.binding = {"sender": sender, "generation": self.binding.get("generation", 0),
                            "agent_profile": secrets.token_hex(32)}
            return True
        return False


class BindingStore:
    def invite(self, sender):
        if not SENDER.fullmatch(sender):
            raise ValueError("Use the WhatsApp sender ID including country code, digits only.")
        code = secrets.token_urlsafe(24)
        with self.transaction() as state:
            if state.binding.get("sender"):
                raise ValueError("Disconnect the current wallet binding before issuing another invitation.")
            state.binding.update(invite=sender, digest=hashlib.sha256(code.encode()).hexdigest(),
                                 expires=int(self.clock()) + 600)
        return code

    def disconnect(self):
        with self.transaction() as state:
            state.revoke()


class Ledger(BindingStore):
    def __init__(self, path, clock=time.time):
        self.path = path
        self.clock = clock
        with closing(sqlite3.connect(path, timeout=10)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS binding (
                singleton INTEGER PRIMARY KEY CHECK (singleton=1), sender TEXT, invite TEXT, digest TEXT, expires INTEGER
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS deliveries (
                message_id TEXT PRIMARY KEY, sender TEXT NOT NULL, reply TEXT
            )""")
            for table in ("binding", "deliveries"):
                columns = {column[1] for column in db.execute(f"PRAGMA table_info({table})")}
                if "generation" not in columns:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN generation INTEGER NOT NULL DEFAULT 0")
                if table == "binding" and "belo_connector" not in columns:
                    db.execute("ALTER TABLE binding ADD COLUMN belo_connector TEXT")
                if table == "binding" and "agent_profile" not in columns:
                    db.execute("ALTER TABLE binding ADD COLUMN agent_profile TEXT")
                if table == "binding" and "legacy_connector" not in columns:
                    db.execute("ALTER TABLE binding ADD COLUMN legacy_connector TEXT")
                    db.execute("UPDATE binding SET legacy_connector=belo_connector WHERE sender IS NOT NULL")
            db.execute("UPDATE binding SET agent_profile=lower(hex(randomblob(32))) WHERE sender IS NOT NULL AND agent_profile IS NULL")
            db.execute("INSERT OR IGNORE INTO binding(singleton) VALUES(1)")

    @contextmanager
    def transaction(self, message_id=None):
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            binding = dict(db.execute("SELECT sender,invite,digest,expires,generation,belo_connector,agent_profile,legacy_connector FROM binding").fetchone())
            row = db.execute("SELECT sender,reply,generation FROM deliveries WHERE message_id=?", (message_id,)).fetchone()
            delivery = dict(row) if row else None
            state = GatewayState(binding.copy(), delivery.copy() if delivery else None)
            yield state
            if state.binding != binding:
                fields = ("sender", "invite", "digest", "expires", "generation", "belo_connector", "agent_profile", "legacy_connector")
                db.execute("UPDATE binding SET sender=?,invite=?,digest=?,expires=?,generation=?,belo_connector=?,agent_profile=?,legacy_connector=?",
                           [state.binding.get(field) for field in fields])
                if state.binding["generation"] != binding["generation"]:
                    db.execute("UPDATE deliveries SET reply=NULL WHERE reply IS NOT NULL")
            if state.delivery != delivery:
                item = state.delivery
                db.execute("INSERT OR REPLACE INTO deliveries(message_id,sender,reply,generation) VALUES(?,?,?,?)",
                           (message_id, item["sender"], item["reply"], item["generation"]))
