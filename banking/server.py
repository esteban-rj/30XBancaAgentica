import argparse
import hmac
import json
import os
import re
import secrets
import threading
import time
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from .ledger import Ledger


class RequestError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def equal_token(left, right):
    return bool(left and right and hmac.compare_digest(left.encode(), right.encode()))


class DemoAccess:
    def __init__(self, service_token=""):
        self.service_token = service_token
        self.login_key = secrets.token_urlsafe(32)
        self.login_expiry = time.monotonic() + 600
        self.session = ""
        self.session_expiry = 0
        self.csrf = ""
        self.lock = threading.Lock()

    def login(self, key):
        with self.lock:
            if not isinstance(key, str) or time.monotonic() >= self.login_expiry or not equal_token(key, self.login_key):
                raise RequestError(403, "Invalid or expired demo sign-in link.")
            self.login_key = ""
            self.session = secrets.token_urlsafe(32)
            self.csrf = secrets.token_urlsafe(32)
            self.session_expiry = time.monotonic() + 8 * 3600
            return self.session

    def owner(self, cookie):
        jar = SimpleCookie()
        try:
            jar.load(cookie)
        except CookieError:
            return False
        value = jar.get("demo_session")
        return bool(value and time.monotonic() < self.session_expiry and equal_token(value.value, self.session))


STATIC = Path(__file__).with_name("static")
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}


def operation_response(operation):
    result = dict(operation)
    if result["status"] == "pending":
        result["approval_path"] = "/approve/" + result["id"]
    return result


class BankingHandler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(15)

    def log_message(self, fmt, *args):
        pass

    def reply(self, status, data, kind="application/json", cookie=None):
        raw = json.dumps(data, allow_nan=False).encode() if kind == "application/json" else data
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'self'")
        if cookie:
            self.send_header("Set-Cookie", "demo_session=" + cookie + "; Path=/; HttpOnly; SameSite=Strict; Max-Age=28800")
        self.end_headers()
        self.wfile.write(raw)

    def body(self):
        if self.headers.get_content_type() != "application/json":
            raise RequestError(415, "Use an application/json request.")
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise RequestError(400, "Invalid content length.")
        if not 0 < size <= 16384:
            raise RequestError(413, "Request body is empty or too large.")
        try:
            data = json.loads(self.rfile.read(size))
        except (ValueError, UnicodeError, RecursionError):
            raise RequestError(400, "Invalid JSON.")
        if not isinstance(data, dict):
            raise RequestError(400, "Send a JSON object.")
        return data

    def authorize(self, write=False, owner_only=False):
        access = self.server.access
        if not owner_only and access.service_token:
            if equal_token(self.headers.get("Authorization", ""), "Bearer " + access.service_token):
                return
        if not access.owner(self.headers.get("Cookie", "")):
            raise RequestError(401, "Open the owner's sign-in link from the demo server.")
        if write and not equal_token(self.headers.get("X-CSRF-Token", ""), access.csrf):
            raise RequestError(403, "Invalid browser session token.")

    def route(self):
        host = self.headers.get("Host", "")
        if host not in self.server.allowed_hosts:
            raise RequestError(403, "Invalid demo host.")
        path = urlsplit(self.path).path
        access = self.server.access
        ledger = self.server.ledger
        if self.command == "GET":
            if path == "/health":
                return self.reply(200, {"status": "ok", "mode": "simulator"})
            asset = ASSETS.get(path)
            if re.fullmatch(r"/approve/[a-zA-Z0-9_-]+", path):
                asset = ASSETS["/"]
            if asset:
                return self.reply(200, (STATIC / asset[0]).read_bytes(), asset[1])
            if path == "/api/session":
                self.authorize(owner_only=True)
                return self.reply(200, {"csrf": access.csrf})
            self.authorize()
            if path == "/api/state":
                return self.reply(200, ledger.state())
            if path.startswith("/api/operations/"):
                return self.reply(200, operation_response(ledger.get(path.removeprefix("/api/operations/"))))
            raise RequestError(404, "Unknown route.")
        if path == "/api/login":
            session = access.login(self.body().get("key"))
            return self.reply(200, {"csrf": access.csrf}, cookie=session)
        self.authorize(write=True, owner_only=path != "/api/proposals")
        data = self.body()
        if path == "/api/proposals":
            result = ledger.propose(data.get("request_id"), data.get("payee"), data.get("amount"),
                                    data.get("currency"), invoice_id=data.get("invoice_id"))
            return self.reply(200, operation_response(result))
        decision = re.fullmatch(r"/api/operations/([a-zA-Z0-9_-]+)/decision", path)
        if decision:
            if data.get("decision") not in ("approve", "reject"):
                raise RequestError(400, "Choose approve or reject.")
            return self.reply(200, operation_response(ledger.decide(decision[1], data["decision"])))
        if path == "/api/budget":
            return self.reply(200, ledger.set_budget(data.get("limit")))
        if path == "/api/savings":
            return self.reply(200, ledger.savings_income(data.get("request_id"), data.get("amount"), data.get("percent"), data.get("pot"), data.get("funding_enabled", False)))
        if path == "/api/income":
            return self.reply(200, ledger.allocate_income(data.get("request_id"), data.get("invoice"), data.get("amount"), data.get("percent"), data.get("currency"), data.get("invoice_amount")))
        if path == "/api/exchange":
            return self.reply(200, ledger.propose_exchange(data.get("request_id"), data.get("usd_amount")))
        if path == "/api/charges":
            return self.reply(200, ledger.review_charge(data.get("request_id"), data.get("merchant"), data.get("expected"), data.get("observed"), data.get("freeze_enabled", False)))
        raise RequestError(404, "Unknown route.")

    def handle_request(self):
        try:
            self.route()
        except RequestError as exc:
            self.reply(exc.status, {"error": str(exc)})
        except KeyError:
            self.reply(HTTPStatus.NOT_FOUND, {"error": "Operation not found."})
        except ValueError as exc:
            self.reply(HTTPStatus.BAD_REQUEST, {"error": str(exc)})

    do_GET = handle_request
    do_POST = handle_request


def create_server(path, port=8080, service_token=""):
    ledger = Ledger(str(path))
    server = ThreadingHTTPServer(("127.0.0.1", port), BankingHandler)
    server.ledger = ledger
    server.access = DemoAccess(service_token)
    server.allowed_hosts = {f"{host}:{server.server_port}" for host in ("localhost", "127.0.0.1")}
    return server


def main():
    parser = argparse.ArgumentParser(description="Start the local single-account banking simulator.")
    parser.add_argument("--db", type=Path, default=Path("var/demo.sqlite3"))
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args()
    os.umask(0o077)
    args.db.parent.mkdir(parents=True, exist_ok=True)
    with create_server(args.db, args.port, os.environ.get("BANK_SERVICE_TOKEN", "")) as server:
        print(f"Open the owner sign-in link within 10 minutes:\nhttp://127.0.0.1:{server.server_port}/#login={server.access.login_key}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.ledger.close()


if __name__ == "__main__":
    main()
