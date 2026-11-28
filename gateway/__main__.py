import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
from contextlib import ExitStack
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from .channel import Channel, Ledger, Webhook
from .clients import BankAPI, BedrockIntent, BelocitoClient, Hermes, HermesIntentClient, WhatsApp
from .connector import POLL, RESULT, connector_bearer
from .demo_tools import DEMO_PATH
from .openai_speech import OpenAIDirectTranscriber
from .sol import SolSpeaker, SolTranscriber


MAX_BODY = 1024 * 1024


def handler_for(webhook):
    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(20)

        def log_message(self, format, *args):
            pass

        def respond(self, code, message, content_type="text/plain; charset=utf-8"):
            body = message.encode()
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            url = urlsplit(self.path)
            if url.path == "/health":
                self.respond(200, "OK")
            elif url.path == "/whatsapp/webhook":
                self.respond(*webhook.challenge(url.query))
            else:
                self.respond(404, "Not found")

        def do_POST(self):
            connector_request = self.path in (POLL, RESULT)
            demo_read = self.path == DEMO_PATH
            if not (connector_request or demo_read) and urlsplit(self.path).path != "/whatsapp/webhook":
                return self.respond(404, "Not found")
            limit = MAX_BODY
            if connector_request or demo_read:
                if webhook.channel is None:
                    return self.respond(503, "WhatsApp gateway setup is incomplete")
                authorization = self.headers.get_all("Authorization", [])
                header = authorization[0] if len(authorization) == 1 else ""
                if demo_read:
                    match = re.fullmatch(r"Bearer ([0-9a-f]{64})", header)
                    bearer = match[1] if match else None
                else:
                    bearer = connector_bearer(header)
                if not bearer:
                    return self.respond(401, "Unauthorized")
                if self.headers.get_content_type() != "application/json":
                    return self.respond(415, "Send an application/json request")
                limit = 16384
            try:
                values = self.headers.get_all("Content-Length", [])
                if len(values) != 1 or self.headers.get("Transfer-Encoding"):
                    raise ValueError()
                length = int(values[0])
            except ValueError:
                return self.respond(411, "Content length required")
            if not 0 < length <= limit:
                return self.respond(413, "Invalid body size")
            body = self.rfile.read(length)
            if len(body) != length:
                return self.respond(400, "Incomplete body")
            if connector_request or demo_read:
                try:
                    data = json.loads(body)
                except (ValueError, UnicodeError, RecursionError):
                    return self.respond(400, "Invalid JSON")
                try:
                    if demo_read:
                        code, result = webhook.channel.demo_reads.read(bearer, data)
                    else:
                        code, result = webhook.channel.connector.exchange(self.path, bearer, data)
                except (OSError, HTTPException, ValueError):
                    return self.respond(503, "Read unavailable")
                return self.respond(code, json.dumps(result), "application/json")
            try:
                code, message = webhook.receive(body, self.headers.get("X-Hub-Signature-256"))
            except (OSError, sqlite3.Error, subprocess.SubprocessError, ValueError, KeyError, TypeError):
                return self.respond(503, "Temporarily unavailable")
            self.respond(code, message)

    return Handler


def audit_event(event, **counts):
    print(json.dumps({"event": event, **counts}), flush=True)


def configure_webhook(ledger, stack):
    setup = os.getenv("GATEWAY_SETUP_MODE") == "1"
    phone = os.getenv("WHATSAPP_CLOUD_PHONE_NUMBER_ID", "")
    token = os.getenv("WHATSAPP_CLOUD_ACCESS_TOKEN", "")
    version = os.getenv("WHATSAPP_GRAPH_VERSION", "")
    secret = os.getenv("WHATSAPP_CLOUD_APP_SECRET", "")
    verify = os.getenv("WHATSAPP_CLOUD_VERIFY_TOKEN", "")
    audit = audit_event if setup else None
    if not all((phone, token, version, secret)):
        if not setup:
            raise ValueError("Configure the Meta phone ID, API version, access token and app secret.")
        return Webhook(secret, verify, phone, None, setup_mode=True, audit=audit)
    whatsapp = WhatsApp(phone, token, version, audit=audit)
    bank = BankAPI(os.environ["BANK_API_URL"], os.environ["BANK_SERVICE_TOKEN"])
    provider = os.getenv("GATEWAY_STT_PROVIDER", "")
    if setup and provider in ("", "auto"):
        provider = "openai-direct" if os.getenv("OPENAI_TRANSCRIPTION_API_KEY", "").strip() else "off"
    provider = provider or "hermes"
    tts_provider = os.getenv("GATEWAY_TTS_PROVIDER") or "off"
    if provider not in ("hermes", "openai", "openai-direct", "off", "sol") or tts_provider not in ("off", "sol"):
        raise ValueError("Unsupported gateway speech provider.")
    if provider == "openai" and not os.getenv("HERMES_PYTHON"):
        raise ValueError("OpenAI transcription requires the Hermes runtime.")
    hermes = None
    if os.environ.get("HERMES_PYTHON"):
        hermes = Hermes(os.environ["HERMES_PYTHON"], os.environ["HERMES_SOURCE_ROOT"], os.getenv("HERMES_BEDROCK_MODEL"),
                        stt_provider="openai" if provider == "openai" else "hermes")
    classifier = hermes
    if not hermes and os.getenv("GATEWAY_BEDROCK_MODEL"):
        import boto3

        classifier = BedrockIntent(boto3.client("bedrock-runtime"), os.environ["GATEWAY_BEDROCK_MODEL"])
    transcriber = hermes
    speaker = None
    if provider == "openai-direct":
        transcriber = OpenAIDirectTranscriber(os.getenv("OPENAI_TRANSCRIPTION_API_KEY"))
    if "sol" in (provider, tts_provider):
        from buildsol import Sol

        sol = stack.enter_context(Sol(api_key=os.environ["SOL_API_KEY"], timeout=60, max_retries=0))
        if provider == "sol":
            transcriber = SolTranscriber(sol)
        if tts_provider == "sol":
            speaker = SolSpeaker(sol, os.getenv("SOL_VOICE_ID"))
    intent_url = os.getenv("HERMES_INTENT_URL")
    interpreter = HermesIntentClient(intent_url, audit=audit) if intent_url else None
    agent_url = os.getenv("HERMES_AGENT_URL")
    agent = BelocitoClient(agent_url, audit=audit) if agent_url else None
    channel = Channel(ledger, bank, whatsapp, classifier, os.environ["BANK_PUBLIC_URL"], transcriber, speaker,
                      interpreter=interpreter, agent=agent)
    if provider == "off":
        channel.transcriber = None
    return Webhook(secret, verify, phone, channel, audit=audit)


def main():
    parser = argparse.ArgumentParser()
    subcommands = parser.add_subparsers(dest="action", required=True)
    link = subcommands.add_parser("link")
    link.add_argument("wa_id")
    link.add_argument("--code-file", help="Write the invitation to a new owner-only file.")
    subcommands.add_parser("disconnect")
    subcommands.add_parser("serve")
    subcommands.add_parser("verify-meta", help="Verify the token, phone ID and app secret with Meta.")
    args = parser.parse_args()
    os.umask(0o077)
    if args.action == "verify-meta":
        try:
            client = WhatsApp(os.getenv("WHATSAPP_CLOUD_PHONE_NUMBER_ID", ""), os.getenv("WHATSAPP_CLOUD_ACCESS_TOKEN", ""),
                              os.getenv("WHATSAPP_GRAPH_VERSION", ""))
            client.verify_credentials(os.getenv("WHATSAPP_CLOUD_APP_SECRET", ""))
        except ValueError as error:
            parser.exit(1, f"{error}\n")
        except (OSError, HTTPException):
            parser.exit(1, "Meta could not be reached. Retry the credential check.\n")
        print("Meta verified the access token, phone ID and app secret.")
        return
    if os.getenv("GATEWAY_TABLE"):
        import boto3
        from .dynamo import DynamoLedger

        ledger = DynamoLedger(os.environ["GATEWAY_TABLE"], boto3.client("dynamodb"))
    else:
        ledger = Ledger(os.environ["GATEWAY_DB"])
    if args.action == "link":
        if args.code_file:
            with open(args.code_file, "x", opener=lambda path, flags: os.open(path, flags, 0o600)) as destination:
                print(ledger.invite(args.wa_id), file=destination)
        elif os.getenv("GATEWAY_TABLE"):
            if not sys.stdout.isatty():
                parser.error("Use an interactive owner terminal or --code-file to receive the pairing code.")
            print(ledger.invite(args.wa_id))
        else:
            print(ledger.invite(args.wa_id))
        return
    if args.action == "disconnect":
        ledger.disconnect()
        return
    with ExitStack() as stack:
        webhook = configure_webhook(ledger, stack)
        address = (os.getenv("GATEWAY_HOST", "127.0.0.1"), int(os.getenv("GATEWAY_PORT", "8081")))
        server = stack.enter_context(ThreadingHTTPServer(address, handler_for(webhook)))
        server.serve_forever()


if __name__ == "__main__":
    main()
