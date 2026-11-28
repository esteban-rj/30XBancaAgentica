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
from contextlib import contextmanager
from pathlib import Path

from . import belo
from .belo_oauth import SCOPE


GRANT_DIRECTORY = Path("/run/belo-grants")
BINDING = re.compile(r"[0-9a-f]{64}")
SOCKET_TIMEOUT = 0.5
UNAVAILABLE = "The authorized belo connection is unavailable."


def socket_path(binding):
    if not isinstance(binding, str) or not BINDING.fullmatch(binding):
        raise ValueError(UNAVAILABLE)
    directory = GRANT_DIRECTORY.lstat()
    if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.geteuid()
            or stat.S_IMODE(directory.st_mode) != 0o700):
        raise OSError(UNAVAILABLE)
    return GRANT_DIRECTORY / binding


@contextmanager
def grant_broker(binding, token, scope, expires):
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

    try:
        path = socket_path(binding)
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
                yield
            finally:
                server.shutdown()
                thread.join()
        finally:
            path.unlink(missing_ok=True)


def current_token(binding):
    path = socket_path(binding)
    endpoint = path.lstat()
    if (not stat.S_ISSOCK(endpoint.st_mode) or endpoint.st_uid != os.geteuid()
            or stat.S_IMODE(endpoint.st_mode) != 0o600):
        raise OSError(UNAVAILABLE)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(SOCKET_TIMEOUT)
        connection.connect(str(path))
        connection.sendall(binding.encode("ascii") + b"\n")
        with connection.makefile("rb") as stream:
            raw = stream.readline(9000)
    if not raw.endswith(b"\n"):
        raise OSError(UNAVAILABLE)
    try:
        grant = json.loads(raw)
    except (ValueError, UnicodeError, RecursionError):
        raise OSError(UNAVAILABLE) from None
    if (not isinstance(grant, dict) or set(grant) != {"binding", "scope", "access_token"}
            or grant["binding"] != binding or grant["scope"] != SCOPE
            or not isinstance(grant["access_token"], str) or not belo.BEARER.fullmatch(grant["access_token"])):
        raise OSError(UNAVAILABLE)
    return grant["access_token"]


class BeloSession:
    def __init__(self, binding):
        self.binding = binding

    def tools(self):
        try:
            token = current_token(self.binding)
            name = belo.discover_balance_tool(token)
            if not hmac.compare_digest(current_token(self.binding), token):
                return []
        except (ValueError, OSError, http.client.HTTPException, belo.DiscoveryError):
            return []
        return [{"name": name, "description": "Read available balances for the linked belo account.",
                 "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}}]

    def call(self, name, arguments):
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
