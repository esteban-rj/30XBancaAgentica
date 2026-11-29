import argparse
import json
import os
import re
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .belo_approvals import QUOTE_ID, BeloApprovals
from .dashboard import DEFAULT_ANALYTICS, DEFAULT_MEMORY, OwnerDashboard
from .owner import ComposeAccess, RequestError, equal_token
from .portfolio_market import PortfolioMarket


STATIC = Path(__file__).with_name("static")
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/belocito-logo.png": ("belocito-logo.png", "image/png"),
    "/belocito-3d.webp": ("belocito-3d.webp", "image/webp"),
    "/belocito-icon.png": ("belocito-icon.png", "image/png"),
    "/language.js": ("language.js", "text/javascript; charset=utf-8"),
    "/dashboard-i18n.js": ("dashboard-i18n.js", "text/javascript; charset=utf-8"),
    "/dashboard.js": ("dashboard.js", "text/javascript; charset=utf-8"),
    "/dashboard.css": ("dashboard.css", "text/css; charset=utf-8"),
    "/inter-latin.woff2": ("inter-latin.woff2", "font/woff2"),
    "/Inter-OFL.txt": ("Inter-OFL.txt", "text/plain; charset=utf-8"),
    "/belo-approval.js": ("belo-approval.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}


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
        if cookie is not None:
            access = self.server.access
            max_age = access.session_seconds if cookie else 0
            self.send_header("Set-Cookie", f"{access.cookie_name}={cookie}; Path=/; HttpOnly; SameSite=Strict"
                             f"; Max-Age={max_age}")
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

    def authorize(self, write=False):
        access = self.server.access
        session = access.session_from(self.headers.get("Cookie", ""))
        if not session:
            raise RequestError(401, "Sign in with the account owner's key.")
        if write and not equal_token(self.headers.get("X-CSRF-Token", ""), access.csrf_for(session)):
            raise RequestError(403, "Invalid browser session token.")
        return session

    def route(self):
        if self.headers.get("Host", "") not in self.server.allowed_hosts:
            raise RequestError(403, "Invalid owner host.")
        target = urlsplit(self.path)
        path = target.path
        access = self.server.access
        if self.command == "GET":
            if path == "/health":
                return self.reply(200, {"status": "ok"})
            if path == "/api/session":
                return self.reply(200, {"csrf": access.csrf_for(self.authorize()),
                                        "environment": self.server.dashboard.environment})
            if path == "/api/dashboard":
                self.authorize()
                months = parse_qs(target.query, keep_blank_values=True, max_num_fields=20).get("month", [None])
                if len(months) != 1:
                    raise RequestError(400, "Choose one reporting month.")
                return self.reply(200, self.server.dashboard.get(months[0]))
            if path == "/api/belo/market-performance":
                self.authorize()
                return self.reply(200, self.server.portfolio_market.get())
            asset = ASSETS.get(path)
            if re.fullmatch(r"/belo/approve/" + QUOTE_ID, path):
                asset = ("belo-approval.html", "text/html; charset=utf-8")
            if asset:
                return self.reply(200, (STATIC / asset[0]).read_bytes(), asset[1])
        if self.command == "POST" and path == "/api/login":
            session = access.login(self.body().get("key"))
            return self.reply(200, {"csrf": access.csrf_for(session),
                                    "environment": self.server.dashboard.environment}, cookie=session)
        if self.command == "POST" and path == "/api/logout":
            self.authorize(write=True)
            return self.reply(200, {"status": "signed_out"}, cookie="")
        quote = re.fullmatch(r"/api/belo/approvals/(" + QUOTE_ID + ")", path)
        if quote:
            write = self.command == "POST"
            csrf = access.csrf_for(self.authorize(write=write))
            approvals = self.server.belo_approvals
            result = approvals.decide(quote[1], csrf, self.body()) if write else approvals.get(quote[1], csrf)
            return self.reply(200, result)
        raise RequestError(404, "Unknown route.")

    def handle_request(self):
        try:
            self.route()
        except RequestError as exc:
            self.reply(exc.status, {"error": str(exc), "owner_login": exc.status == 401})
        except sqlite3.Error:
            self.reply(503, {"error": "Approval service temporarily unavailable. Retry this request."})
        except KeyError:
            self.reply(404, {"error": "Operation not found."})
        except ValueError as exc:
            self.reply(400, {"error": str(exc)})

    do_GET = handle_request
    do_POST = handle_request


def create_server(port, *, owner_secret, belo_approvals, dashboard=None, portfolio_market=None, host="127.0.0.1"):
    if dashboard is None:
        dashboard = OwnerDashboard(belo_approvals.binding_path)
    staging = dashboard.environment == "staging"
    access = ComposeAccess(owner_secret, staging=staging)
    server = ThreadingHTTPServer((host, port), BankingHandler)
    server.access = access
    server.belo_approvals = belo_approvals
    server.dashboard = dashboard
    server.portfolio_market = portfolio_market if portfolio_market is not None else PortfolioMarket(dashboard.bindings)
    ports = {server.server_port}
    if staging:
        ports.add(18080)
    server.allowed_hosts = {f"{name}:{port}" for name in ("localhost", "127.0.0.1") for port in ports}
    return server


def main():
    parser = argparse.ArgumentParser(description="Start the local belo owner dashboard and approval service.")
    parser.add_argument("--db", type=Path, default=Path("var/belo-decisions.sqlite3"))
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--bindings", type=Path, default=Path("/gateway-data/gateway.sqlite3"))
    parser.add_argument("--memory", type=Path, default=DEFAULT_MEMORY)
    parser.add_argument("--analytics", type=Path, default=DEFAULT_ANALYTICS)
    parser.add_argument("--environment", choices=("production", "staging"),
                        default=os.environ.get("BANK_OWNER_ENVIRONMENT", "production"))
    args = parser.parse_args()
    os.umask(0o077)
    args.db.parent.mkdir(parents=True, exist_ok=True)
    approvals = BeloApprovals(args.db, binding_path=args.bindings, staging=args.environment == "staging")
    dashboard = OwnerDashboard(args.bindings, args.memory, args.analytics, args.environment)
    with create_server(args.port, owner_secret=os.environ["BANK_OWNER_SECRET"], belo_approvals=approvals,
                       dashboard=dashboard, host=args.host) as server:
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
