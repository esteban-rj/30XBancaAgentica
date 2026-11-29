import secrets
import sqlite3
from contextlib import contextmanager
from http.client import HTTPException
from threading import Event, Thread
from urllib.error import HTTPError

from .channel import conversation_session
from .telegram_transport import TelegramError


POLL_INTERVAL = 120
WINDOW_SECONDS = 24 * 60 * 60
SEND_MARGIN = 20


def recipient(binding, now, *, acknowledgement=False):
    if not all(binding.get(field) for field in ("sender", "agent_profile", "belo_connector", "user_message_at")):
        return None
    age = now - binding["user_message_at"]
    if not acknowledgement and not 0 <= age < WINDOW_SECONDS - SEND_MARGIN:
        return None
    return (binding["sender"], binding["agent_profile"], binding["belo_connector"],
            binding["generation"], binding["activity"])


def poll_income(channel, *, telegram=False):
    ledger = channel.ledger
    turn_key = "telegram_income_turn" if telegram else "income_turn"
    poll_key = "telegram_next_income_poll" if telegram else "next_income_poll"

    def current_target(state, *, acknowledgement=False):
        binding = state.binding
        if telegram:
            target = channel.notification_target(state)
            if target:
                chat, session = target
                return chat, binding["agent_profile"], binding["belo_connector"], session, binding.get("telegram_activity")
        else:
            target = recipient(binding, ledger.clock(), acknowledgement=acknowledgement)
            if target:
                sender, profile, connector, generation, activity = target
                return sender, profile, connector, conversation_session(profile, generation), activity
        return None

    def acknowledge(target, turn):
        _, profile, binding, session, _ = target
        channel.agent.income_notification(profile, binding, session, turn, delivered=True)
        with ledger.transaction() as state:
            if state.binding.get(turn_key) == "ack." + turn:
                state.binding[turn_key] = None

    with ledger.transaction() as state:
        now = ledger.clock()
        dispatched = state.binding.get(turn_key) or secrets.token_hex(32)
        ack_only = dispatched.startswith("ack.")
        target = current_target(state, acknowledgement=ack_only)
        if target is None or now < (state.binding.get(poll_key) or 0):
            return
        state.binding[poll_key] = int(now) + POLL_INTERVAL
        if dispatched.startswith("sending."):
            state.binding[turn_key] = None
            return
        state.binding[turn_key] = dispatched
    if ack_only:
        acknowledge(target, dispatched[4:])
        return
    turn = dispatched
    sender, profile, binding, session, _ = target
    notice = channel.agent.income_notification(profile, binding, session, turn)
    with ledger.transaction() as state:
        if state.binding.get(turn_key) != turn or target != current_target(state):
            return
        state.binding[turn_key] = "sending." + turn if notice else None
    if not notice:
        return
    with ledger.transaction() as state:
        if state.binding.get(turn_key) != "sending." + turn:
            return
        latest = current_target(state)
        if target != latest:
            state.binding[turn_key] = turn if latest and latest[:-1] == target[:-1] else None
            return
        try:
            accepted = channel.whatsapp.send(sender, notice)
        except (TelegramError, HTTPError) as error:
            status = error.status if isinstance(error, TelegramError) else error.code
            if status != 429:
                raise
            delay = error.retry_after if isinstance(error, TelegramError) else (
                error.headers.get("Retry-After") if error.headers else None)
            if delay and str(delay).isascii() and str(delay).isdigit() and len(str(delay)) <= 10:
                next_poll = max(state.binding.get(poll_key) or 0, int(ledger.clock()) + int(delay))
                state.binding[poll_key] = next_poll
            state.binding[turn_key] = turn
            return
        if accepted is not True:
            state.binding[turn_key] = None
            return
        state.binding[turn_key] = "ack." + turn
    acknowledge(target, turn)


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
