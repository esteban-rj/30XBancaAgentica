import hmac
import json
import os
import re
import secrets
import sqlite3
import sys

from banking.local_connector import sender_number

from .store import Ledger
from .telegram_channel import TelegramChannel


HEX_DIGEST = re.compile(r"[0-9a-f]{64}")


def current_owner(ledger, state):
    binding = state.binding
    sender = binding.get("sender")
    bot = binding.get("telegram_bot")
    if not sender or not bot:
        raise ValueError("Pair Telegram with the local owner first.")
    channel = TelegramChannel(ledger, None, bot)
    session = channel.session(binding)
    if not session or sender_number(sender) != sender:
        raise ValueError("Pair Telegram with the current local owner first.")
    user = binding["telegram_user"]
    identity = [sender, bot, user, session, binding["telegram_link_message"], binding.get("belo_connector")]
    proof = hmac.digest(bytes.fromhex(binding["agent_profile"]), json.dumps(identity).encode(), "sha256").hex()
    return channel, user, {"sender": sender, "proof": proof}


def owner_snapshot(ledger):
    with ledger.transaction() as state:
        return current_owner(ledger, state)[2]


def bind_verified_grant(ledger, snapshot, digest):
    if not isinstance(digest, str) or not HEX_DIGEST.fullmatch(digest):
        raise ValueError("Invalid verified connector receipt.")
    with ledger.transaction() as state:
        channel, user, current = current_owner(ledger, state)
        if snapshot != current or digest == state.binding.get("belo_connector"):
            raise ValueError("The owner or connector changed. Start a new local authorization.")
        state.bind_connector(digest)
        binding = state.binding
        code = secrets.token_urlsafe(24)
        binding.update(telegram_bot=channel.bot_id, telegram_user=user, telegram_owner=channel.owner_scope(binding),
                       telegram_digest=channel.invite_digest(binding["agent_profile"], user, code),
                       telegram_expires=int(ledger.clock()) + 600)
        return code


def main():
    os.umask(0o077)
    try:
        command, = sys.argv[1:]
        ledger = Ledger(os.environ["GATEWAY_DB"])
        if command == "inspect":
            response = owner_snapshot(ledger)
        elif command == "apply":
            request = json.loads(sys.stdin.buffer.read(513))
            if not isinstance(request, dict) or set(request) != {"snapshot", "digest"}:
                raise ValueError("Invalid local connector handoff.")
            response = {"code": bind_verified_grant(ledger, request["snapshot"], request["digest"])}
        else:
            raise ValueError("Invalid local connector operation.")
        print(json.dumps(response), flush=True)
    except (ValueError, OSError, sqlite3.Error, KeyError):
        raise SystemExit("The local connector handoff could not be completed.") from None


if __name__ == "__main__":
    main()
