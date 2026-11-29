import argparse
import os
import signal
import time
from contextlib import ExitStack
from pathlib import Path
from threading import Event

from .clients import BelocitoClient, audit_event
from .notifications import income_worker
from .openai_speech import OpenAIDirectTranscriber
from .sol import SolSpeaker, configure_sol, configured_tts_provider
from .store import Ledger
from .telegram_channel import TelegramChannel
from .telegram_transport import TelegramAPI, TelegramError, run_poll


HEARTBEAT = Path("/tmp/telegram-poll")


def setup_channel(ledger, api, bot_id, stack, *, enable_speech=True):
    key = os.getenv("OPENAI_TRANSCRIPTION_API_KEY", "").strip()
    transcriber = OpenAIDirectTranscriber(key) if key else None
    speaker = None
    if enable_speech and configured_tts_provider() == "sol":
        speaker = SolSpeaker(configure_sol(stack, timeout=15), os.getenv("SOL_VOICE_ID"))
    agent = BelocitoClient(os.environ["HERMES_AGENT_URL"], audit=audit_event, channel="telegram")
    return TelegramChannel(ledger, api, bot_id, transcriber, agent, speaker)


def main():
    parser = argparse.ArgumentParser(description="Ana de Belo private Telegram channel")
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("serve")
    actions.add_parser("health")
    actions.add_parser("unlink", help="Revoke this Mac's Telegram binding.")
    link = actions.add_parser("link", help="Pair a private Telegram user with the current local owner.")
    link.add_argument("user_id")
    args = parser.parse_args()
    os.umask(0o077)
    if args.action == "health":
        if not HEARTBEAT.exists() or time.time() - HEARTBEAT.stat().st_mtime > 180:
            parser.exit(1, "Telegram polling is unavailable.\n")
        return
    ledger = Ledger(os.environ["GATEWAY_DB"])
    if args.action == "unlink":
        with ledger.transaction() as state:
            state.clear_telegram()
        print("Telegram unlinked.")
        return
    try:
        with ExitStack() as stack:
            run(ledger, args, stack)
    except TelegramError as error:
        parser.exit(1, f"Telegram {error.operation} failed (status {error.status or 'unavailable'}).\n")
    except (ValueError, RuntimeError) as error:
        parser.exit(1, f"{error}\n")


def run(ledger, args, stack):
    api = TelegramAPI(os.environ.get("TELEGRAM_BOT_TOKEN", ""))
    identity = api.identify()
    expected = os.environ.get("TELEGRAM_EXPECTED_USERNAME")
    if expected and expected.casefold() != identity["username"].casefold():
        raise ValueError("This bot does not match the configured environment.")
    channel = setup_channel(ledger, api, identity["id"], stack, enable_speech=args.action == "serve")
    if args.action == "link":
        print("/start " + channel.invite(args.user_id))
        return
    stop = Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    print(f"Polling for @{identity['username']}.", flush=True)
    with income_worker(channel, telegram=True):
        run_poll(api, identity["id"], ledger, channel.handle, stop=stop.is_set, wait=stop.wait,
                 on_poll=HEARTBEAT.touch, audit=audit_event)


if __name__ == "__main__":
    main()
