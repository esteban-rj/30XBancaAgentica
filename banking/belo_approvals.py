import hashlib
import hmac
import json
import re
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from .owner import RequestError


QUOTE_ID = r"[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}"
PROVIDER_STATES = {"awaiting_approval", "pending", "success", "failed", "expired", "rejected", "unknown"}
FINAL_STATES = {"success", "failed", "expired", "rejected"}
PROCESSING_SECONDS = 30
LIVE_PREVIEWS = frozenset(("belo_preview_transfer", "belo_preview_swap", "belo_preview_pix_payout"))


@dataclass(frozen=True, repr=False)
class LinkedAccount:
    binding: str
    generation: int

    def digest(self):
        return hashlib.sha256(f"{self.binding}:{self.generation}".encode("ascii")).hexdigest()


def current_binding(path):
    try:
        with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
            row = db.execute("SELECT belo_connector, generation FROM binding WHERE sender IS NOT NULL").fetchone()
    except sqlite3.Error as error:
        raise RequestError(503, "The linked account is unavailable.") from error
    if not row or not isinstance(row[0], str) or not re.fullmatch(r"[a-f0-9]{64}", row[0]) or type(row[1]) is not int:
        raise RequestError(409, "Link your belo account in WhatsApp.")
    return LinkedAccount(*row)


def broker_request(binding, payload):
    from .hermes_mcp import approval_request

    return approval_request(binding, payload)


def utc_timestamp(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|\+00:00)", value):
        raise ValueError("Invalid quote expiry.")
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def quote_details(quote, quote_id, operations=LIVE_PREVIEWS):
    if (not isinstance(quote, dict) or set(quote) != {"id", "operation", "expires_at", "details"}
            or quote["id"] != quote_id
            or quote["operation"] not in operations):
        raise ValueError("Invalid quote.")
    utc_timestamp(quote["expires_at"])
    details = quote["details"]
    if (not isinstance(details, list) or not 2 <= len(details) <= 40
            or any(not isinstance(row, list) or len(row) != 2 for row in details)
            or any(not isinstance(text, str) or not 0 < len(text) <= limit or not text.isprintable()
                   for label, value in details for text, limit in ((label, 80), (value, 2048)))):
        raise ValueError("Invalid quote details.")
    return quote


def review_proof(csrf, binding, quote):
    review = json.dumps([binding, quote], ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return hmac.digest(csrf.encode("ascii"), review.encode("ascii"), "sha256").hex()


def provider_outcome(response):
    status = response.get("status") if isinstance(response, dict) else None
    return status if isinstance(status, str) and status in PROVIDER_STATES else "unknown"


def approval_url(result):
    value = result.get("approval_url") if isinstance(result, dict) else None
    if not isinstance(value, str) or len(value) > 4096 or not value.isascii() or not value.isprintable() or any(c.isspace() for c in value):
        return None
    try:
        parsed = urlsplit(value)
        hostname = parsed.hostname or ""
        if (parsed.scheme == "https" and not parsed.username and not parsed.password and parsed.port in (None, 443)
                and re.fullmatch(r"(?:[a-z0-9-]+\.)*belo\.app", hostname) and parsed.path not in ("", "/")):
            return value
    except ValueError:
        pass
    return None


class BeloApprovals:
    def __init__(self, path, *, binding_path, request=broker_request, clock=time.time, staging=False):
        self.path = path
        self.binding_path = binding_path
        self.staging = staging
        self.operations = LIVE_PREVIEWS
        if staging:
            from .staging_catalog import STAGING_PREVIEWS
            self.operations = STAGING_PREVIEWS
        self.request = request
        self.clock = clock
        with closing(self.connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS belo_decisions (
                id TEXT PRIMARY KEY, binding_digest TEXT NOT NULL, status TEXT NOT NULL, started REAL NOT NULL
            )""")

    def connect(self):
        db = sqlite3.connect(self.path, timeout=4)
        db.row_factory = sqlite3.Row
        return db

    def quote(self, binding, quote_id):
        try:
            result = self.request(binding.binding, {"op": "quote", "id": quote_id})
            if result.get("quote") is None:
                raise RequestError(404, "Quote unavailable. Ask Ana de Belo for a new quote.")
            return quote_details(result["quote"], quote_id, self.operations)
        except (OSError, ValueError, AttributeError, KeyError) as error:
            raise RequestError(503, "The linked quote is unavailable.") from error

    def receipt(self, db, quote_id, binding_digest):
        row = db.execute("SELECT * FROM belo_decisions WHERE id=?", (quote_id,)).fetchone()
        if row and not hmac.compare_digest(row["binding_digest"], binding_digest):
            raise RequestError(404, "This quote is unavailable for the linked account.")
        return row

    def resolve(self, binding, quote_id, row):
        status = row["status"]
        if status == "rejecting" and self.staging:
            if current_binding(self.binding_path) == binding:
                try:
                    outcome = provider_outcome(self.request(binding.binding, {"op": "reject", "id": quote_id}))
                except (OSError, ValueError, RequestError):
                    outcome = "unknown"
                if outcome in FINAL_STATES:
                    return {"status": self.record_status(quote_id, outcome)}
            return {"status": "unknown"}
        if status in FINAL_STATES or (status == "processing" and self.clock() < row["started"] + PROCESSING_SECONDS):
            return {"status": status}
        result = self.query_status(binding, quote_id)
        final = self.record_status(quote_id, provider_outcome(result))
        return self.status_response(final, result)

    def query_status(self, binding, quote_id):
        try:
            if current_binding(self.binding_path) == binding:
                return self.request(binding.binding, {"op": "status", "id": quote_id})
        except (OSError, ValueError, RequestError):
            pass
        return {}

    def record_status(self, quote_id, status):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute("SELECT status FROM belo_decisions WHERE id=?", (quote_id,)).fetchone()["status"]
            if current in FINAL_STATES or current == "pending" and status == "awaiting_approval":
                return current
            if status == "unknown" and current in ("awaiting_approval", "pending"):
                return current
            db.execute("UPDATE belo_decisions SET status=? WHERE id=?", (status, quote_id))
            return status

    def status_response(self, status, result):
        reply = {"status": status}
        if status == "awaiting_approval":
            link = approval_url(result)
            if link:
                reply["approval_url"] = link
            until = result.get("approval_expires_at") if isinstance(result, dict) else None
            try:
                utc_timestamp(until)
            except ValueError:
                pass
            else:
                reply["approval_expires_at"] = until
        return reply

    def get(self, quote_id, csrf):
        binding = current_binding(self.binding_path)
        digest = binding.digest()
        with closing(self.connect()) as db:
            row = self.receipt(db, quote_id, digest)
        if row:
            return self.resolve(binding, quote_id, row)
        quote = self.quote(binding, quote_id)
        if utc_timestamp(quote["expires_at"]) <= self.clock():
            return {"status": "expired"}
        if current_binding(self.binding_path) != binding:
            raise RequestError(409, "The linked account changed. Ask for a new quote.")
        return {"status": "review", "quote": quote, "fingerprint": review_proof(csrf, digest, quote)}

    def decide(self, quote_id, csrf, data):
        decision, fingerprint = data.get("decision"), data.get("fingerprint")
        if (set(data) != {"decision", "fingerprint"} or decision not in ("approve", "reject")
                or not isinstance(fingerprint, str) or not re.fullmatch(r"[a-f0-9]{64}", fingerprint)):
            raise RequestError(400, "Choose a decision for the reviewed quote.")
        binding = current_binding(self.binding_path)
        digest = binding.digest()
        with closing(self.connect()) as db:
            row = self.receipt(db, quote_id, digest)
        if row:
            return self.resolve(binding, quote_id, row)
        quote = self.quote(binding, quote_id)
        if not hmac.compare_digest(fingerprint, review_proof(csrf, digest, quote)):
            raise RequestError(409, "The quote changed. Review its latest details.")
        row = self.claim(quote_id, binding, digest, decision, quote)
        if row:
            return self.resolve(binding, quote_id, row)
        try:
            result = (self.request(binding.binding, {"op": "confirm", "id": quote_id})
                      if current_binding(self.binding_path) == binding else {})
        except (OSError, ValueError, RequestError):
            result = {}
        status = self.record_status(quote_id, provider_outcome(result))
        return self.status_response(status, result)

    def claim(self, quote_id, binding, digest, decision, quote):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = self.receipt(db, quote_id, digest)
            if row:
                return row
            if current_binding(self.binding_path) != binding:
                raise RequestError(409, "The linked account changed. Ask for a new quote.")
            now = self.clock()
            status = ("expired" if utc_timestamp(quote["expires_at"]) <= now
                      else "rejected" if decision == "reject" else "processing")
            if status == "rejected" and self.staging:
                status = "rejecting"
            db.execute("INSERT INTO belo_decisions VALUES (?,?,?,?)", (quote_id, digest, status, now))
            return self.receipt(db, quote_id, digest) if status != "processing" else None
