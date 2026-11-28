import secrets
import sqlite3
from contextlib import contextmanager
from http.client import HTTPException
from threading import Event, Thread

from .channel import conversation_session


POLL_INTERVAL = 120
WINDOW_SECONDS = 24 * 60 * 60
SEND_MARGIN = 20


def recipient(binding, now):
    if not all(binding.get(field) for field in ("sender", "agent_profile", "belo_connector", "user_message_at")):
        return None
    age = now - binding["user_message_at"]
    if not 0 <= age < WINDOW_SECONDS - SEND_MARGIN:
        return None
    return (binding["sender"], binding["agent_profile"], binding["belo_connector"],
            binding["generation"], binding["activity"])


def poll_income(channel):
    ledger = channel.ledger
    with ledger.transaction() as state:
        now = ledger.clock()
        target = recipient(state.binding, now)
        if target is None or now < (state.binding.get("next_income_poll") or 0):
            return
        state.binding["next_income_poll"] = int(now) + POLL_INTERVAL
        turn = state.binding.get("income_turn") or secrets.token_hex(32)
        state.binding["income_turn"] = turn
    sender, profile, binding, generation, _ = target
    session = conversation_session(profile, generation)
    notice = channel.agent.income_notification(profile, binding, session, turn)
    with ledger.transaction() as state:
        if state.binding.get("income_turn") != turn or target != recipient(state.binding, ledger.clock()):
            return
        state.binding["income_turn"] = None
    if notice:
        with ledger.transaction() as state:
            if target == recipient(state.binding, ledger.clock()):
                if channel.whatsapp.send(sender, notice) is True:
                    channel.agent.income_notification(profile, binding, session, turn, delivered=True)
            elif (state.binding.get("generation") == generation and state.binding.get("sender") == sender
                  and not state.binding.get("income_turn")):
                state.binding["income_turn"] = turn


@contextmanager
def income_worker(channel):
    stop = Event()

    def run():
        while not stop.wait(POLL_INTERVAL):
            try:
                poll_income(channel)
            except (OSError, HTTPException, ValueError, sqlite3.Error):
                continue

    thread = Thread(target=run, name="income-notifications", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=1)
