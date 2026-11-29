import argparse
import os
import secrets
import sqlite3
from contextlib import closing
from datetime import datetime, timezone

from banking.recurring_fixture import active_obligations
from banking.staging_ledger import ACCOUNTS, binding_for
from .belocito_memory import FinancialMemory, MAX_OBLIGATIONS, fold, obligation
from .store import Ledger


def fixture_label(label):
    normalized = fold(label).strip()
    for prefix in ("factura de ", "recibo de ", "factura ", "recibo "):
        if normalized.startswith(prefix):
            normalized = normalized.removeprefix(prefix)
            break
    aliases = {"energia": "electricity", "energia electrica": "electricity",
               "electricidad": "electricity", "luz": "electricity",
               "la luz": "electricity", "agua": "water", "alquiler": "rent", "arriendo": "rent",
               "matricula": "tuition", "disney plus": "disney+"}
    return aliases.get(normalized, normalized)


def _seed_obligations(account, profile):
    memory = FinancialMemory(profile, "0" * 64, path=os.environ["BELOCITO_DB"])
    with closing(memory.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        token = memory.token("staging-recurring-obligations-v1")
        if not db.execute("INSERT OR IGNORE INTO receipts(token) VALUES(?)", (token,)).rowcount:
            return
        rows = db.execute("SELECT label FROM obligations WHERE profile=?", (profile,)).fetchall()
        known = {fixture_label(row["label"]) for row in rows}
        available = MAX_OBLIGATIONS - len(rows)
        today = datetime.now(timezone.utc).date()
        for item in active_obligations(account, today):
            label = fixture_label(item["label"])
            if label in known:
                continue
            if available <= 0:
                break
            fields = obligation(item)
            db.execute("""INSERT INTO obligations(profile,id,label,amount,currency,due_date,recurrence)
                          VALUES(?,?,?,?,?,?,?)""", (profile, secrets.token_hex(8), fields["label"], fields["amount"],
                          fields["currency"], fields["due_date"], fields["recurrence"]))
            known.add(label)
            available -= 1


def initialize(account=None):
    if os.environ.get("BANK_ENVIRONMENT") != "staging":
        raise SystemExit("The fictional owner requires staging.")
    if account is not None and account not in ACCOUNTS:
        raise ValueError("Choose Luna or Sol.")
    ledger = Ledger(os.environ["GATEWAY_DB"])
    identities = {binding_for(name): name for name in ACCOUNTS}
    with closing(sqlite3.connect(ledger.path, timeout=10)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        current, profile = db.execute("SELECT belo_connector,agent_profile FROM binding WHERE singleton=1").fetchone()
        if current and current not in identities:
            raise SystemExit("Staging already contains a different owner binding.")
        db.execute("CREATE TABLE IF NOT EXISTS staging_profiles(account TEXT PRIMARY KEY,profile TEXT NOT NULL UNIQUE)")
        if current and profile:
            db.execute("INSERT OR IGNORE INTO staging_profiles VALUES(?,?)", (identities[current], profile))
        for name in ACCOUNTS:
            db.execute("INSERT OR IGNORE INTO staging_profiles VALUES(?,?)", (name, secrets.token_hex(32)))
        profiles = dict(db.execute("SELECT account,profile FROM staging_profiles"))
    with ledger.transaction() as state:
        current = state.binding.get("belo_connector")
        if current and current not in identities:
            raise SystemExit("Staging already contains a different owner binding.")
        name = account or identities.get(current, "luna")
        _seed_obligations(name, profiles[name])
        state.binding.update(sender="100001" if name == "luna" else "100002", agent_profile=profiles[name])
        state.bind_connector(binding_for(name))
    return name


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Select the fictional account for this staging chat.")
    parser.add_argument("account", choices=ACCOUNTS, nargs="?")
    print("Staging account:", initialize(parser.parse_args().account))
