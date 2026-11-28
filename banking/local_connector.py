import argparse
import fcntl
import http.client
import json
import os
import re
import secrets
import signal
import sys
import tempfile
import time
import webbrowser
from contextlib import closing, nullcontext, suppress
from pathlib import Path

from .balance_data import pairing_digest
from .belo import AuthorizationRejected, DiscoveryError, UnsupportedBalanceTool, read_balances, verify_balance_tool
from .belo_oauth import EXPANDED_SCOPES, SCOPE, authorize_local, register_client
from .hermes_mcp import grant_broker


AWS_GATEWAY_HOST = "9jc04w8fwh.execute-api.us-east-2.amazonaws.com"
CALLBACK = "http://127.0.0.1:8765/callback"
CLIENT_ID = re.compile(r"[A-Za-z0-9._~:-]{1,512}")
REQUEST_ID = re.compile(r"[0-9a-f]{32}")


class GatewayUnavailable(Exception):
    pass


def select_client(directory, supplied, register, fallback=None):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory.chmod(0o700)
    destination = directory / "belo-client-id"
    with (directory / "registration.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if supplied is None and destination.exists():
            saved = destination.read_text(encoding="utf-8").strip()
            if not CLIENT_ID.fullmatch(saved):
                raise DiscoveryError("Saved client ID is invalid. Supply the registered ID with --client-id.")
            return saved
        supplied = supplied or fallback
        if supplied is None and not register:
            raise DiscoveryError("First run: use --register or --client-id with a registered loopback client.")
        selected = register_client(CALLBACK) if supplied is None else supplied
        if not CLIENT_ID.fullmatch(selected):
            raise DiscoveryError("Invalid public client ID.")
        with tempfile.NamedTemporaryFile(mode="w", dir=directory, delete=False) as saved_file:
            temporary = Path(saved_file.name)
            try:
                saved_file.write(selected + "\n")
                saved_file.flush()
                os.replace(temporary, destination)
            finally:
                temporary.unlink(missing_ok=True)
        return selected


def gateway_call(session_key, operation, data, *, mode="local"):
    endpoints = {"local": (http.client.HTTPConnection, "127.0.0.1:8081"), "compose": (http.client.HTTPConnection, "gateway:8081"),
                 "aws": (http.client.HTTPSConnection, AWS_GATEWAY_HOST)}
    connection_type, host = endpoints[mode]
    headers = {"Authorization": "Bearer " + session_key, "Content-Type": "application/json", "Accept": "application/json"}
    with closing(connection_type(host, timeout=5)) as connection:
        connection.request("POST", "/whatsapp/connector/" + operation, json.dumps(data).encode(), headers)
        with connection.getresponse() as response:
            if operation == "result" and response.status == 409:
                return {"accepted": False}
            if response.status != 200 or response.getheader("Content-Type", "").split(";")[0].strip() != "application/json":
                raise GatewayUnavailable()
            raw = response.read(1025)
    try:
        payload = json.loads(raw) if len(raw) <= 1024 else None
    except (UnicodeError, ValueError, RecursionError):
        payload = None
    if operation == "result":
        if type(payload) is dict and set(payload) == {"accepted"} and payload["accepted"] is True:
            return payload
    elif payload == {} or (type(payload) is dict and set(payload) == {"id"}
                           and isinstance(payload["id"], str) and REQUEST_ID.fullmatch(payload["id"])):
        return payload
    raise GatewayUnavailable()


def balance_result(token, request_id):
    try:
        return {"id": request_id, "balances": read_balances(token)}
    except AuthorizationRejected:
        raise
    except UnsupportedBalanceTool as error:
        message = str(error)
    except ValueError:
        message = "The belo balance tool returned an unsupported currency or amount format."
    except (OSError, http.client.HTTPException):
        message = "Could not reach belo to read the balance. Check the network and retry."
    except DiscoveryError:
        message = "belo did not confirm a successful balance read. Retry or reconnect the account."
    print(message, file=sys.stderr, flush=True)
    return {"id": request_id, "unavailable": True}


def serve(token, lifetime, session_key, *, mode="local"):
    expires = time.monotonic() + lifetime
    backoff = 1
    pending = None
    pending_until = 0
    while time.monotonic() < expires:
        try:
            if pending is None or time.monotonic() >= pending_until:
                pending = None
                request = gateway_call(session_key, "poll", {}, mode=mode)
                if request and time.monotonic() < expires:
                    pending_until = time.monotonic() + 8
                    try:
                        pending = balance_result(token, request["id"])
                    except AuthorizationRejected:
                        with suppress(GatewayUnavailable, OSError, http.client.HTTPException):
                            gateway_call(session_key, "result", {"id": request["id"], "unavailable": True}, mode=mode)
                        raise DiscoveryError("belo authorization ended. Restart the connector to authorize again.") from None
            if pending is not None:
                if time.monotonic() < min(expires, pending_until):
                    ack = gateway_call(session_key, "result", pending, mode=mode)
                    if "balances" in pending and ack["accepted"]:
                        print("The gateway accepted the balance response.", flush=True)
                pending = None
            backoff = 1
        except (GatewayUnavailable, OSError, http.client.HTTPException):
            if backoff == 1:
                print("The gateway is unavailable. Retrying.", file=sys.stderr, flush=True)
            backoff = min(backoff * 2, 8)
        time.sleep(min(backoff, max(0, expires - time.monotonic())))
    raise DiscoveryError("belo authorization expired. Restart the connector to authorize again.")


def sender_number(value):
    if not isinstance(value, str) or not re.fullmatch(r"\+?[0-9 ()\-]+", value.strip()):
        raise ValueError("Enter your WhatsApp number with the country code.")
    digits = re.sub(r"[ ()\-]", "", value.strip()).removeprefix("+")
    if not re.fullmatch(r"[1-9][0-9]{4,14}", digits):
        raise ValueError("Enter your WhatsApp number with the country code.")
    return digits


def select_sender(supplied):
    if supplied is not None:
        try:
            return sender_number(supplied)
        except ValueError as error:
            raise DiscoveryError(str(error)) from None
    while True:
        entered = input("Your paired WhatsApp number with country code (for example +57 300 000 0000): ")
        try:
            return sender_number(entered)
        except ValueError as error:
            print(str(error), file=sys.stderr)


def stop_connector(signum, frame):
    raise KeyboardInterrupt


def main(argv=None):
    parser = argparse.ArgumentParser(description="Connect this Mac to the 30X development WhatsApp balance gateway.")
    options = parser.add_mutually_exclusive_group()
    options.add_argument("--client-id", help="Use an existing public client registered for this Mac's callback.")
    options.add_argument("--register", action="store_true", help="Register a public loopback client if none was saved.")
    parser.add_argument("--sender", help="WhatsApp sender ID, including country code, digits only.")
    parser.add_argument("--expanded", action="store_true", help="Request all ten verified belo permissions.")
    parser.add_argument("--gateway", choices=("local", "aws"), help="Gateway for a native connector (default: local).")
    args = parser.parse_args(argv)
    mode = os.environ.get("BELO_CONNECTOR_MODE", "local")
    if mode not in ("local", "compose") or (mode == "compose" and args.gateway):
        parser.error("Use the Compose connector with its internal gateway, or run natively with --gateway.")
    in_container = mode == "compose"
    if args.expanded and not in_container:
        parser.error("Expanded authorization requires the local Docker Compose connector.")
    destination = args.gateway or mode
    directory = Path("/data") if in_container else Path.home() / "Library" / "Application Support" / "30X Agentic Banking"
    try:
        sender = select_sender(args.sender)
        client_id = select_client(directory, args.client_id, args.register, os.environ.get("BELO_CLIENT_ID") or None)
        print("Review the requested belo permissions in your browser on this Mac.", flush=True)
        authorization = {"compose_callback": in_container}
        if args.expanded:
            authorization["scopes"] = EXPANDED_SCOPES
        grant = authorize_local(client_id, 8765, None if in_container else webbrowser.open, **authorization)
        token = grant["access_token"]
        lifetime = grant.get("expires_in", 900)
        scope = grant.get("scope", SCOPE)
        del grant
        if type(lifetime) is not int or not 0 < lifetime <= 2**31:
            raise DiscoveryError("The provider returned an invalid authorization lifetime.")
        expires = time.monotonic() + lifetime
        try:
            verify_balance_tool(token)
        except (OSError, http.client.HTTPException):
            raise DiscoveryError("Could not reach belo to check this account's read-only balance tool.") from None
        if time.monotonic() >= expires:
            raise DiscoveryError("belo authorization expired. Restart the connector to authorize again.")
        key = secrets.token_urlsafe(32)
        pairing = pairing_digest(sender, key)
        if args.expanded:
            from .belo_broker import expanded_broker
            session = expanded_broker(pairing, token, scope, expires)
        else:
            session = grant_broker(pairing, token, scope, expires) if in_container else nullcontext()
        with session as bridge:
            if args.expanded:
                print("Granted permissions: " + ", ".join(sorted(bridge.scopes)), flush=True)
                print(f"Exposed {len(bridge.available) + 1} read and proposal tools to BELOCITO.", flush=True)
            print("From your paired WhatsApp number, send this text to the agent:", flush=True)
            print("conecta belo " + pairing, flush=True)
            print("Then send saldo. Keep this Mac awake. Press Ctrl-C to stop.", flush=True)
            serve(token, expires - time.monotonic(), key, mode=destination)
    except (DiscoveryError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 1
    except EOFError:
        print("Run the connector in a local terminal to enter your WhatsApp number.", file=sys.stderr)
        return 1
    except (OSError, http.client.HTTPException, webbrowser.Error):
        print("Could not start the local connection. Check your network and that port 8765 is available.", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Local connector stopped.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    if os.environ.get("BELO_CONNECTOR_MODE") == "compose":
        signal.signal(signal.SIGTERM, stop_connector)
    sys.exit(main())
