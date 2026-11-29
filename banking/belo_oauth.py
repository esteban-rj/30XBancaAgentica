import argparse
import base64
import hashlib
import hmac
import http.client
import json
import re
import secrets
import sys
import time
from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

from .belo import DiscoveryError, discover


ISSUER = "bifrost.belo.app"
RESOURCE = "https://b2b.belo.app"
SCOPE = "account:read"
EXPANDED_SCOPES = (
    SCOPE,
    "cards:read",
    "cards:write",
    "contacts:read",
    "deposits:read",
    "end-users:read",
    "end-users:write",
    "payments:read",
    "payments:write",
    "pix:read",
    "pix:write",
    "swaps:execute",
    "transactions:read",
    "transfers:initiate",
    "transfers:read",
    "vaults:read",
    "vaults:write",
)


def missing_permissions_report(granted):
    missing = [scope for scope in EXPANDED_SCOPES if scope not in granted]
    return "Requested permissions not granted by belo: " + (", ".join(missing) if missing else "none") + "."


def requested_scopes(scopes, redirect_uri):
    if scopes is None:
        return (SCOPE,)
    if (not isinstance(scopes, tuple) or not all(isinstance(scope, str) for scope in scopes)
            or SCOPE not in scopes or not set(scopes).issubset(EXPANDED_SCOPES) or len(scopes) != len(set(scopes))):
        raise DiscoveryError("Choose scopes supported by the local belo connector.")
    if len(scopes) > 1 and not re.fullmatch(r"http://127\.0\.0\.1:[0-9]{1,5}/callback", redirect_uri):
        raise DiscoveryError("Expanded authorization requires a loopback callback.")
    return scopes


def register_client(redirect_uri):
    parsed = urlsplit(redirect_uri)
    local = parsed.hostname == "127.0.0.1" and parsed.scheme == "http" and parsed.path == "/callback"
    if not local or parsed.username or parsed.password or parsed.fragment or parsed.query:
        raise DiscoveryError("Use the exact local loopback callback URL.")
    metadata = dict(client_name="30X Agentic Banking", redirect_uris=[redirect_uri],
                    grant_types=["authorization_code"], response_types=["code"], token_endpoint_auth_method="none")
    with closing(http.client.HTTPSConnection(ISSUER, timeout=15)) as connection:
        connection.request("POST", "/oauth/register", json.dumps(metadata),
                           {"Content-Type": "application/json", "Accept": "application/json"})
        with connection.getresponse() as response:
            if response.status not in (200, 201):
                raise DiscoveryError(f"Provider declined public client registration (HTTP {response.status}).")
            raw = response.read(65537)
    try:
        data = json.loads(raw) if len(raw) <= 65536 else None
    except (ValueError, UnicodeError, RecursionError):
        data = None
    if (not isinstance(data, dict) or not isinstance(data.get("client_id"), str) or
            not re.fullmatch(r"[A-Za-z0-9._~:-]{1,512}", data["client_id"]) or
            data.get("redirect_uris") != [redirect_uri] or data.get("token_endpoint_auth_method", "none") != "none"):
        raise DiscoveryError("Provider returned invalid public client metadata.")
    return data["client_id"]


def make_authorization(client_id, redirect_uri, state, verifier, *, scopes=None):
    scopes = requested_scopes(scopes, redirect_uri)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    params = dict(client_id=client_id, redirect_uri=redirect_uri, resource=RESOURCE,
                  response_type="code", scope=" ".join(scopes), state=state,
                  code_challenge=challenge, code_challenge_method="S256")
    return "https://" + ISSUER + "/oauth/authorize?" + urlencode(params)


def exchange_code(client_id, redirect_uri, code, verifier, *, scopes=None):
    allowed = requested_scopes(scopes, redirect_uri)
    body = urlencode(dict(grant_type="authorization_code", client_id=client_id,
                          redirect_uri=redirect_uri, code=code, code_verifier=verifier, resource=RESOURCE))
    with closing(http.client.HTTPSConnection(ISSUER, timeout=15)) as connection:
        connection.request("POST", "/oauth/token", body, {"Content-Type": "application/x-www-form-urlencoded",
                                                         "Accept": "application/json"})
        with connection.getresponse() as response:
            if response.status != 200:
                raise DiscoveryError(f"Provider declined authorization (HTTP {response.status}).")
            raw = response.read(65537)
    if len(raw) > 65536:
        raise DiscoveryError("Provider token response exceeded the size limit.")
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeError, RecursionError):
        raise DiscoveryError("Invalid token response.") from None
    if not isinstance(data, dict) or str(data.get("token_type")).lower() != "bearer":
        raise DiscoveryError("Expected a bearer access token.")
    token = data.get("access_token")
    if not isinstance(token, str) or not 1 <= len(token) <= 8192 or not token.isascii():
        raise DiscoveryError("Invalid access token.")
    scope = data.get("scope", SCOPE if allowed == (SCOPE,) else None)
    if not isinstance(scope, str):
        raise DiscoveryError("Provider did not report the authorized scopes.")
    granted = set(scope.split())
    if SCOPE not in granted or not granted.issubset(allowed):
        raise DiscoveryError("Provider returned an unexpected authorization scope.")
    return data


def read_callback(query, state):
    try:
        values = parse_qs(query, max_num_fields=10)
    except ValueError:
        return None
    states = values.get("state", [])
    codes = values.get("code", [])
    if len(states) != 1 or not hmac.compare_digest(states[0].encode(), state.encode()):
        return None
    if "error" in values:
        raise DiscoveryError("Owner declined or provider could not complete authorization.")
    if len(codes) == 1 and 0 < len(codes[0]) <= 4096:
        return codes[0]
    return None


def authorize_local(client_id, port, open_browser=None, *, compose_callback=False, scopes=None):
    state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
    host = f"127.0.0.1:{port}"
    redirect_uri = f"http://{host}/callback"
    scope_request = requested_scopes(scopes, redirect_uri)
    expanded = len(scope_request) > 1
    if expanded and not compose_callback:
        raise DiscoveryError("Expanded authorization is available in the local Compose connector.")
    scope_options = {"scopes": scope_request} if expanded else {}
    code = None
    error = None

    class Callback(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(3)

        def log_message(self, *args):
            pass

        def do_GET(self):
            nonlocal code, error
            path = urlsplit(self.path)
            if self.headers.get("Host") != host or path.path != "/callback":
                self.send_error(404)
                return
            try:
                code = read_callback(path.query, state)
            except DiscoveryError as exc:
                error = exc
            self.send_response(200 if code or error else 400)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"Return to your terminal for the authorization status.")

    with HTTPServer(("0.0.0.0" if compose_callback else "127.0.0.1", port), Callback) as server:
        server.timeout = 1
        url = make_authorization(client_id, redirect_uri, state, verifier, **scope_options)
        if open_browser is None or not open_browser(url):
            if expanded:
                print("Open this consent link on this Mac and review the requested permissions:", file=sys.stderr)
            else:
                print("Open this read-only consent link in a browser on this computer:", file=sys.stderr)
            print(url, file=sys.stderr, flush=True)
        deadline = time.monotonic() + 300
        while not code and not error and time.monotonic() < deadline:
            server.handle_request()
    if error:
        raise error
    if not code:
        raise DiscoveryError("Authorization expired.")
    return exchange_code(client_id, redirect_uri, code, verifier, **scope_options)


def run_local(client_id, port):
    return discover(authorize_local(client_id, port)["access_token"])


def main():
    parser = argparse.ArgumentParser(description="Authorize read-only belo MCP discovery on this computer.")
    options = parser.add_mutually_exclusive_group(required=True)
    options.add_argument("--client-id")
    options.add_argument("--register", metavar="REDIRECT_URI", help="Register a public client and print its client ID.")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("Choose a callback port between 1024 and 65535.")
    try:
        if args.register:
            print(register_client(args.register))
        else:
            print(json.dumps(run_local(args.client_id, args.port)))
    except (DiscoveryError, OSError, http.client.HTTPException) as error:
        print(str(error) if isinstance(error, DiscoveryError) else "Cannot complete the connection.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
