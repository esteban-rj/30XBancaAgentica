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


def poll_income(channel, *, telegram=False):
    ledger = channel.ledger
    turn_key = "telegram_income_turn" if telegram else "income_turn"
    poll_key = "telegram_next_income_poll" if telegram else "next_income_poll"

    def current_target(state):
        binding = state.binding
        if telegram:
            target = channel.notification_target(state)
            if target:
                chat, session = target
                return chat, binding["agent_profile"], binding["belo_connector"], session, binding.get("telegram_activity")
        else:
            target = recipient(binding, ledger.clock())
            if target:
                sender, profile, connector, generation, activity = target
                return sender, profile, connector, conversation_session(profile, generation), activity
        return None

    with ledger.transaction() as state:
        now = ledger.clock()
        target = current_target(state)
        if target is None or now < (state.binding.get(poll_key) or 0):
            return
        state.binding[poll_key] = int(now) + POLL_INTERVAL
        turn = state.binding.get(turn_key) or secrets.token_hex(32)
        state.binding[turn_key] = turn
    sender, profile, binding, session, _ = target
    notice = channel.agent.income_notification(profile, binding, session, turn)
    with ledger.transaction() as state:
        if state.binding.get(turn_key) != turn or target != current_target(state):
            return
        state.binding[turn_key] = None
    if notice:
        with ledger.transaction() as state:
            latest = current_target(state)
            if target == latest:
                if channel.whatsapp.send(sender, notice) is True:
                    channel.agent.income_notification(profile, binding, session, turn, delivered=True)
            elif latest and latest[:-1] == target[:-1] and not state.binding.get(turn_key):
                state.binding[turn_key] = turn


@contextmanager
def income_worker(channel, *, telegram=False):
    stop = Event()

    def run():
        while not stop.wait(POLL_INTERVAL):
            try:
                poll_income(channel, telegram=telegram)
            except (OSError, HTTPException, ValueError, sqlite3.Error):
                continue

    thread = Thread(target=run, name="income-notifications", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=1)
