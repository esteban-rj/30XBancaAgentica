import hmac
import http.client
import json
import os
import re
import socket
import socketserver
import stat
import threading
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path

from . import belo
from .balance_data import positive_balance_symbols
from .belo_oauth import SCOPE


GRANT_DIRECTORY = Path("/run/belo-grants")
APPROVAL_DIRECTORY = Path("/run/belo-approvals")
BINDING = re.compile(r"[0-9a-f]{64}")
SOCKET_TIMEOUT = 0.5
RPC_LIMIT = 32768
PRIVATE_REFERENCE_ALIAS = "provided-operation-reference"
UNAVAILABLE = "The authorized belo connection is unavailable."


def socket_path(binding, directory=GRANT_DIRECTORY):
    if not isinstance(binding, str) or not BINDING.fullmatch(binding):
        raise ValueError(UNAVAILABLE)
    metadata = directory.lstat()
    if (not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != os.geteuid()
            or stat.S_IMODE(metadata.st_mode) != 0o700):
        raise OSError(UNAVAILABLE)
    return directory / binding


def connect_to(binding, directory, message, timeout, limit):
    path = socket_path(binding, directory)
    endpoint = path.lstat()
    if (not stat.S_ISSOCK(endpoint.st_mode) or endpoint.st_uid != os.geteuid()
            or stat.S_IMODE(endpoint.st_mode) != 0o600):
        raise OSError(UNAVAILABLE)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(timeout)
        connection.connect(str(path))
        connection.sendall(message + b"\n")
        with connection.makefile("rb") as stream:
            raw = stream.readline(limit + 1)
    if len(raw) > limit or not raw.endswith(b"\n"):
        raise OSError(UNAVAILABLE)
    try:
        return json.loads(raw)
    except (ValueError, UnicodeError, RecursionError):
        raise OSError(UNAVAILABLE) from None


@contextmanager
def grant_broker(binding, token, scope, expires, *, owner_reads=False):
    if (not isinstance(scope, str) or set(scope.split()) != {SCOPE}
            or not isinstance(token, str) or not belo.BEARER.fullmatch(token)):
        raise belo.DiscoveryError("The connector requires a valid account:read authorization.")
    class GrantHandler(socketserver.StreamRequestHandler):
        timeout = SOCKET_TIMEOUT

        def handle(self):
            try:
                if hmac.compare_digest(self.rfile.readline(len(request) + 1), request) and time.monotonic() < expires:
                    self.wfile.write(response)
            except OSError:
                pass

    def market_assets(message):
        if message != {"op": "market_assets"}:
            raise ValueError(UNAVAILABLE)
        assets = positive_balance_symbols(belo.read_balances(token))
        if time.monotonic() >= expires:
            raise ValueError(UNAVAILABLE)
        return {"assets": assets}

    try:
        path = socket_path(binding, GRANT_DIRECTORY)
        listener = socketserver.UnixStreamServer(str(path), GrantHandler)
    except OSError:
        raise belo.DiscoveryError("Could not open the private grant socket. Check the Compose grant volume's permissions.") from None
    with listener as server:
        try:
            path.chmod(0o600)
            request = binding.encode("ascii") + b"\n"
            response = json.dumps({"binding": binding, "scope": SCOPE, "access_token": token}).encode("ascii") + b"\n"
            thread = threading.Thread(target=server.serve_forever, args=(0.1,), daemon=True)
            thread.start()
            try:
                with ExitStack() as sockets:
                    if owner_reads:
                        sockets.enter_context(serve_rpc(binding, APPROVAL_DIRECTORY, expires, market_assets))
                    yield
            finally:
                server.shutdown()
                thread.join()
        finally:
            path.unlink(missing_ok=True)


def current_token(binding):
    if not isinstance(binding, str) or not BINDING.fullmatch(binding):
        raise ValueError(UNAVAILABLE)
    grant = connect_to(binding, GRANT_DIRECTORY, binding.encode("ascii"), SOCKET_TIMEOUT, 9000)
    if (not isinstance(grant, dict) or set(grant) != {"binding", "scope", "access_token"}
            or grant["binding"] != binding or grant["scope"] != SCOPE
            or not isinstance(grant["access_token"], str) or not belo.BEARER.fullmatch(grant["access_token"])):
        raise OSError(UNAVAILABLE)
    return grant["access_token"]


def rpc_request(binding, directory, message):
    encoded = json.dumps({"binding": binding, "request": message}, ensure_ascii=False).encode()
    if len(encoded) >= RPC_LIMIT:
        raise ValueError(UNAVAILABLE)
    result = connect_to(binding, directory, encoded, 11, RPC_LIMIT)
    if not isinstance(result, dict) or set(result) != {"result"} or not isinstance(result["result"], dict):
        raise OSError(UNAVAILABLE)
    return result["result"]


def approval_request(binding, message):
    return rpc_request(binding, APPROVAL_DIRECTORY, message)


@contextmanager
def serve_rpc(binding, directory, expires, dispatch):
    class Handler(socketserver.StreamRequestHandler):
        timeout = 11

        def handle(self):
            try:
                raw = self.rfile.readline(RPC_LIMIT + 1)
                if len(raw) > RPC_LIMIT or not raw.endswith(b"\n") or time.monotonic() >= expires:
                    return
                value = json.loads(raw)
                if (not isinstance(value, dict) or value.keys() != {"binding", "request"}
                        or not isinstance(value["binding"], str) or not value["binding"].isascii()
                        or not hmac.compare_digest(value["binding"], binding)
                        or not isinstance(value["request"], dict)):
                    return
                result = dispatch(value["request"])
                data = json.dumps({"result": result}, ensure_ascii=False).encode() + b"\n"
                if len(data) <= RPC_LIMIT:
                    self.wfile.write(data)
            except (ValueError, OSError, KeyError, TypeError, RecursionError, belo.DiscoveryError, http.client.HTTPException):
                return

    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = socket_path(binding, directory)
    with socketserver.ThreadingUnixStreamServer(str(path), Handler) as server:
        try:
            path.chmod(0o600)
            thread = threading.Thread(target=server.serve_forever, args=(0.1,), daemon=True)
            thread.start()
            try:
                yield
            finally:
                server.shutdown()
                thread.join()
        finally:
            path.unlink(missing_ok=True)


class BeloSession:
    def __init__(self, binding, *, turn=None, private_reference=None):
        self.binding = binding
        self.turn = turn
        self.private_reference = private_reference
        self.expanded = False

    def tools(self):
        try:
            token = current_token(self.binding)
        except (ValueError, OSError):
            try:
                response = rpc_request(self.binding, GRANT_DIRECTORY, {"op": "tools"})
                self.expanded = True
                return response["tools"]
            except (ValueError, OSError, KeyError):
                return []
        try:
            name = belo.discover_balance_tool(token)
            if not hmac.compare_digest(current_token(self.binding), token):
                return []
        except (ValueError, OSError, http.client.HTTPException, belo.DiscoveryError):
            return []
        return [{"name": name, "description": "Read available balances for the linked belo account.",
                 "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}}]

    def call(self, name, arguments):
        if self.expanded:
            args = dict(arguments)
            for field in ("address", "transactionId", "contactId", "vaultId"):
                if self.private_reference and args.get(field) == PRIVATE_REFERENCE_ALIAS:
                    args[field] = self.private_reference
            return rpc_request(self.binding, GRANT_DIRECTORY,
                               {"op": "call", "name": name, "arguments": args, "turn": self.turn})
        if name not in belo.LOCAL_BALANCE_TOOLS or not isinstance(arguments, dict) or arguments:
            raise ValueError("Unsupported belo tool or arguments.")
        try:
            token = current_token(self.binding)
            rows = belo.read_balances(token, expected_tool=name)
            if not hmac.compare_digest(current_token(self.binding), token):
                raise OSError(UNAVAILABLE)
        except (ValueError, OSError, http.client.HTTPException, belo.DiscoveryError):
            raise OSError(UNAVAILABLE) from None
        return {"balances": rows}
