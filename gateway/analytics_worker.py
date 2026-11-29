import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from .analytics import database_path, staging_refresh_seconds, sync_history


def run_once(ledger_path, history_path):
    with closing(sqlite3.connect(Path(ledger_path).resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
        binding = db.execute("""SELECT agent_profile,belo_connector FROM binding WHERE singleton=1
                                AND sender IS NOT NULL AND belo_connector IS NOT NULL""").fetchone()
    if binding:
        return sync_history(history_path, *binding, page_budget=12)
    return True


def main():
    while True:
        delay = min(staging_refresh_seconds() or 120, 120)
        try:
            if not run_once(os.getenv("GATEWAY_DB", "/gateway-data/gateway.sqlite3"), database_path()):
                delay = 1
        except (OSError, sqlite3.Error, ValueError):
            pass
        time.sleep(delay)


if __name__ == "__main__":
    main()
