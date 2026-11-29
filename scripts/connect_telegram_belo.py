import argparse
import json
import re
import secrets
import subprocess
import sys
import webbrowser
from contextlib import suppress
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from banking.belo_oauth import EXPANDED_SCOPES, ISSUER, RESOURCE, SCOPE, missing_permissions_report
from banking.local_connector import CALLBACK, CLIENT_ID, sender_number
from gateway.local_belo_link import HEX_DIGEST


ROOT = Path(__file__).resolve().parents[1]
RECEIPT = re.compile(rb"conecta belo ([0-9a-f]{64})")
INVITE = re.compile(r"[A-Za-z0-9_-]{32}")
PERMISSIONS = re.compile(rb"Granted permissions: ([a-z:, -]{1,512})")
TOOLS = re.compile(rb"Exposed ([1-9][0-9]{0,2}) read and proposal tools to (?:Beli|Ana de Belo|BELOCITO)\.")


def telegram_helper(command, data=None):
    result = subprocess.run(["docker", "compose", "exec", "-T", "telegram", "python", "-m", "gateway.local_belo_link", command],
                            cwd=ROOT, input=json.dumps(data).encode(), capture_output=True, timeout=20, check=False)
    if result.returncode and command == "apply":
        raise ValueError("Could not link the verified grant. Check that the same Telegram owner is still paired.")
    if result.returncode or len(result.stdout) > 512:
        raise ValueError("Could not access the paired Telegram owner. Check that the current Telegram service is running.")
    try:
        return json.loads(result.stdout)
    except (ValueError, RecursionError):
        raise ValueError("Invalid response from the local Telegram service.") from None


def consent_link(line, *, expanded=False):
    if not line.startswith(b"https://"):
        return None
    try:
        url = line.decode("ascii")
        if any(ord(character) <= 32 or ord(character) == 127 for character in url):
            return None
        parsed = urlsplit(url)
        fields = parse_qs(parsed.query, strict_parsing=True, max_num_fields=8)
    except ValueError:
        return None
    scopes = " ".join(EXPANDED_SCOPES) if expanded else SCOPE
    fixed = {"redirect_uri": [CALLBACK], "resource": [RESOURCE], "response_type": ["code"], "scope": [scopes],
             "code_challenge_method": ["S256"]}
    if (parsed.scheme != "https" or parsed.netloc != ISSUER or parsed.path != "/oauth/authorize" or parsed.fragment
            or set(fields) != fixed.keys() | {"client_id", "state", "code_challenge"}
            or any(fields[key] != value for key, value in fixed.items())):
        return None
    for key, pattern in (("client_id", CLIENT_ID), ("state", re.compile(r"[A-Za-z0-9_-]{24,128}")),
                         ("code_challenge", re.compile(r"[A-Za-z0-9_-]{43}"))):
        if len(fields[key]) != 1 or not pattern.fullmatch(fields[key][0]):
            return None
    return url


def verified_grant(output, open_browser, *, expanded=False):
    opened = False
    granted = None if expanded else (SCOPE,)
    tools = None if expanded else 1
    for raw in iter(lambda: output.readline(4097), b""):
        if len(raw) > 4096:
            raise ValueError("The connector produced an invalid local response.")
        line = raw.rstrip(b"\r\n")
        if line.startswith(b"conecta belo "):
            match = RECEIPT.fullmatch(line)
            if not opened or not match or granted is None or tools is None:
                raise ValueError("The connector produced an invalid grant receipt.")
            return match[1].decode("ascii"), granted, tools
        if expanded and opened:
            permission_line = PERMISSIONS.fullmatch(line)
            tool_line = TOOLS.fullmatch(line)
            if permission_line:
                scopes = permission_line[1].decode("ascii").split(", ")
                if granted is not None or SCOPE not in scopes or len(set(scopes)) != len(scopes) or not set(scopes) <= set(EXPANDED_SCOPES):
                    raise ValueError("The connector reported unexpected belo permissions.")
                granted = tuple(scopes)
            if tool_line:
                if tools is not None:
                    raise ValueError("The connector reported an invalid tool count.")
                tools = int(tool_line[1])
        url = consent_link(line, expanded=expanded)
        if url and not opened:
            opened = True
            mode = "expanded" if expanded else "read-only"
            print(f"Review {mode} belo access in the browser on this Mac.", file=sys.stderr, flush=True)
            shown = False
            with suppress(OSError, webbrowser.Error):
                shown = open_browser(url)
            if not shown:
                print(url, file=sys.stderr, flush=True)
    raise ValueError("The connector stopped before verifying a grant. Check OAuth consent and local port 8765.")


def connect(open_browser=webbrowser.open, *, expanded=False):
    snapshot = telegram_helper("inspect")
    if not isinstance(snapshot, dict) or set(snapshot) != {"sender", "proof"}:
        raise ValueError("Invalid paired owner response.")
    sender, proof = snapshot["sender"], snapshot["proof"]
    if sender_number(sender) != sender or not isinstance(proof, str) or not HEX_DIGEST.fullmatch(proof):
        raise ValueError("Invalid paired owner response.")
    name = "banca-30x-telegram-belo-" + secrets.token_hex(8)
    command = ["docker", "compose", "run", "-T", "--no-deps", "--rm", "--service-ports", "--name", name,
               "connector", "--register"]
    if expanded:
        command.append("--expanded")
    process = subprocess.Popen(command, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               start_new_session=True)
    try:
        process.stdin.write(sender.encode("ascii") + b"\n")
        process.stdin.close()
        digest, granted, tools = verified_grant(process.stdout, open_browser, expanded=expanded)
        if process.poll() is not None:
            raise ValueError("The connector stopped before the grant could be linked.")
        response = telegram_helper("apply", {"snapshot": snapshot, "digest": digest})
        code = response.get("code") if isinstance(response, dict) else None
        if not isinstance(code, str) or not INVITE.fullmatch(code):
            raise ValueError("The local Telegram service did not return a valid invitation.")
        print(f"Granted belo permissions: {', '.join(granted)}. Verified tools available: {tools}.", flush=True)
        if expanded:
            print(missing_permissions_report(granted), flush=True)
        print("belo access linked. Send the new invitation in the same private Telegram chat within 10 minutes.",
              flush=True)
        print("/start " + code, flush=True)
        print("Keep this Terminal session open while using belo. Press Ctrl-C to stop the connector.", file=sys.stderr, flush=True)
        for _ in iter(lambda: process.stdout.read(4096), b""):
            pass
        return process.wait()
    finally:
        if process.poll() is None:
            with suppress(OSError, subprocess.SubprocessError):
                subprocess.run(["docker", "stop", "--time", "5", name], cwd=ROOT, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=10, check=False)
            if process.poll() is None:
                with suppress(ProcessLookupError):
                    process.terminate()
        process.stdout.close()
        process.stdin.close()


def main():
    parser = argparse.ArgumentParser(description="Authorize belo access for the paired Telegram owner on this Mac.")
    parser.add_argument("--expanded", action="store_true", help="Request all published belo MCP permissions.")
    args = parser.parse_args()
    try:
        return connect(expanded=args.expanded)
    except KeyboardInterrupt:
        return 0
    except ValueError as error:
        parser.exit(1, str(error) + "\n")
    except (OSError, subprocess.SubprocessError):
        parser.exit(1, "Could not operate the local Compose connector. Check the selected Docker context.\n")


if __name__ == "__main__":
    sys.exit(main())
