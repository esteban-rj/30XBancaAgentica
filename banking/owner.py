import hashlib
import hmac
import re
import secrets
import time
from http.cookies import CookieError, SimpleCookie
from urllib.parse import urlsplit


class RequestError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def equal_token(left, right):
    return bool(isinstance(left, str) and isinstance(right, str) and left and right
                and hmac.compare_digest(left.encode(), right.encode()))


def cookie_value(header, name):
    jar = SimpleCookie()
    try:
        jar.load(header)
    except CookieError:
        return ""
    return jar[name].value if name in jar else ""


def public_host(url):
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.path not in ("", "/") or parsed.query
            or parsed.fragment or parsed.username is not None or parsed.password is not None
            or not re.fullmatch(r"[a-z0-9.-]+(?::[0-9]+)?", parsed.netloc)):
        raise ValueError("BANK_PUBLIC_URL must be an exact HTTPS origin")
    return parsed.netloc


class HostedAccess:
    hosted = True
    cookie_name = "__Host-bank_owner"
    session_seconds = 1800

    def __init__(self, owner_secret, service_token, clock=time.time):
        if (not isinstance(owner_secret, str) or len(owner_secret.encode()) < 32 or
                not isinstance(service_token, str) or len(service_token.encode()) < 32 or
                equal_token(owner_secret, service_token)):
            raise ValueError("Provision separate owner and service secrets of at least 32 bytes")
        self.secret = owner_secret.encode()
        self.service_token = service_token
        self.clock = clock

    def _sign(self, text):
        return hmac.new(self.secret, text.encode("ascii"), hashlib.sha256).hexdigest()

    def login(self, key):
        if not isinstance(key, str) or not hmac.compare_digest(key.encode(), self.secret):
            raise RequestError(403, "Invalid owner key.")
        payload = str(int(self.clock()) + self.session_seconds) + "." + secrets.token_hex(24)
        return payload + "." + self._sign("session." + payload)

    def csrf_for(self, session):
        return self._sign("csrf." + session)

    def session_from(self, header):
        value = cookie_value(header, self.cookie_name)
        if not re.fullmatch(r"[0-9]{1,12}\.[a-f0-9]{48}\.[a-f0-9]{64}", value):
            return ""
        payload, signature = value.rsplit(".", 1)
        if int(payload.split(".")[0]) <= self.clock() or not equal_token(signature, self._sign("session." + payload)):
            return ""
        return value
