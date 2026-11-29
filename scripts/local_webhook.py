import argparse
import http.client
import json
import re
import secrets
import subprocess
import sys
from contextlib import closing
from functools import partial
from pathlib import Path
from urllib.parse import urlencode


ROOT = Path(__file__).resolve().parents[1]
QUICK_HOST = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\.trycloudflare\.com")


def compose_output(command, *args):
    result = subprocess.run([*command, "exec", "-T", *args], cwd=ROOT, capture_output=True, timeout=15)
    if result.returncode:
        raise ValueError("Cannot reach the running stack. Check the Docker context and compose ps.")
    return result.stdout.strip()


def public_response(host, method, path, body=None, headers=None):
    with closing(http.client.HTTPSConnection(host, timeout=12)) as conn:
        conn.request(method, path, body=body, headers=headers or {})
        with conn.getresponse() as response:
            return response.status, response.read(2048)


def verify(host, verify_token, signed_probe=None):
    if not QUICK_HOST.fullmatch(host):
        raise ValueError("Tunnel metrics did not return a Cloudflare Quick Tunnel hostname.")
    verify_endpoint(partial(public_response, host), verify_token, signed_probe)


def verify_endpoint(response, verify_token, signed_probe=None):
    path = "/whatsapp/webhook"
    for private in ("/", "/health", "/api/session", "/whatsapp/connector/poll", "/income-notification", "/callback"):
        if response("GET", private)[0] != 404:
            raise ValueError("Public ingress did not isolate the webhook path.")
    challenge = secrets.token_hex(16)
    def challenge_path(token):
        return path + "?" + urlencode({"hub.mode": "subscribe", "hub.verify_token": token, "hub.challenge": challenge})
    if response("GET", challenge_path(secrets.token_urlsafe(24)))[0] != 403:
        raise ValueError("The public endpoint did not reject the incorrect verification token.")
    if response("GET", challenge_path(verify_token)) != (200, challenge.encode()):
        raise ValueError("The public callback did not echo the verification challenge.")
    if signed_probe:
        body, signature = signed_probe
        headers = {"Content-Type": "application/json", "X-Hub-Signature-256": signature}
        if response("POST", path, body.encode(), headers)[0] != 200:
            raise ValueError("The public endpoint did not accept a signed empty Meta event.")
    invalid = {"Content-Type": "application/json", "X-Hub-Signature-256": "sha256=" + "0" * 64}
    rejected = (403,) if signed_probe else (403, 503)
    if response("POST", path, b"{}", invalid)[0] not in rejected:
        raise ValueError("The public endpoint did not reject the invalid event signature.")


def main():
    parser = argparse.ArgumentParser(description="Verify the Mac tunnel and print the callback URL for Meta.")
    parser.add_argument("--context", help="Docker context running the stack.")
    args = parser.parse_args()
    command = ["docker"] + (["--context", args.context] if args.context else []) + ["compose"]
    try:
        metrics = compose_output(command, "ingress", "wget", "-qO-", "-T", "6", "http://tunnel:20241/quicktunnel")
        host = json.loads(metrics)["hostname"].removeprefix("https://")
        probe_code = """
import hashlib,hmac,json,os
token=os.environ["WHATSAPP_CLOUD_VERIFY_TOKEN"]
secret=os.getenv("WHATSAPP_CLOUD_APP_SECRET")
phone=os.getenv("WHATSAPP_CLOUD_PHONE_NUMBER_ID")
body=json.dumps({"object":"whatsapp_business_account","entry":[{"changes":[{"field":"messages","value":{"metadata":{"phone_number_id":phone},"messages":[]}}]}]})
probe=[body,"sha256="+hmac.new(secret.encode(),body.encode(),hashlib.sha256).hexdigest()] if secret and phone else None
print(json.dumps([token,probe]))
"""
        token, probe = json.loads(compose_output(command, "gateway", "python", "-c", probe_code))
        verify(host, token, probe)
    except (ValueError, TypeError, KeyError, AttributeError, OSError, http.client.HTTPException, subprocess.SubprocessError) as error:
        print(str(error) if type(error) is ValueError else "The tunnel is not ready. Check compose ps and retry.",
              file=sys.stderr)
        return 1
    print(f"https://{host}/whatsapp/webhook")
    print("Public verification challenge and webhook-only routing passed.")
    print("Signed empty event accepted." if probe else "Add the Meta app secret and phone ID to verify signed delivery.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
