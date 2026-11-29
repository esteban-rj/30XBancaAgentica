from __future__ import annotations

import hashlib
import re
import time
from collections import OrderedDict, deque
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from threading import Condition, Thread

from .intent import CONTROL, SECRET


IDENTIFIER = re.compile(r"[0-9a-f]{64}")
TOPIC = re.compile(r"(?:balance(?::(?=[A-Z0-9]{2,12}$)(?=[A-Z0-9]*[A-Z])[A-Z0-9]+)?"
                   r"|obligations|usage|alerts|vault_movement:(?:es|en)"
                   r"|market:(?:es|en):[A-Z0-9]{2,12}:[A-Z0-9]{2,12}:(?:current|1d|7d|[136]m|1y|ytd|[0-9]{4}-[0-9]{2}-[0-9]{2}/[0-9]{4}-[0-9]{2}-[0-9]{2})"
                   r"|spending_anomalies:(?:es|en):[0-9]{4}-[0-9]{2}"
                   r"|monthly_spending:(?:es|en):(?:current|[0-9]{4}-[0-9]{2}):[a-z_]+:"
                   r"(?:all|[A-Z][A-Z0-9]{1,11}):(?:compare|total))")
TEXT_LIMIT = 4096


def safe_text(value):
    if not isinstance(value, str) or not value.strip() or len(value) > TEXT_LIMIT:
        return False
    if any(not char.isprintable() and char not in "\n\t" for char in value):
        return False
    return len(value.encode("utf-8")) <= TEXT_LIMIT and not (SECRET.search(value) or CONTROL.search(value))


@dataclass(repr=False)
class Exchange:
    at: float
    marker: bytes
    previous: bytes | None
    user: str
    assistant: str
    topic: str | None


@dataclass(frozen=True, repr=False)
class PendingDecision:
    at: float
    marker: bytes
    kind: str
    terms: dict
    language: str


@dataclass
class Scope:
    exchanges: deque = field(default_factory=lambda: deque(maxlen=6))
    issued: int = 0
    completed: int = 0
    previous: bytes | None = None
    pending: PendingDecision | None = None


class ConversationTurn:
    def __init__(self, owner, scope, marker, duplicate, now):
        self._owner = owner
        self._scope = scope
        self._marker = marker
        self._now = now
        self._epoch = owner._epoch
        self._open = True
        self._written = False
        self._cleared = False
        self.duplicate = duplicate

    def _available(self):
        return self._open and not self.duplicate and self._epoch == self._owner._epoch

    def _prior(self):
        self._owner._prune(self._owner._clock())
        if not self._open or self._cleared or self._epoch != self._owner._epoch:
            return [], None
        prior = []
        for entry in self._scope.exchanges:
            if entry.marker == self._marker:
                return prior, entry.previous
            prior.append(entry)
        return ([], None) if self.duplicate else (prior, self._scope.previous)

    def messages(self):
        with self._owner._condition:
            prior, _ = self._prior()
            return [message for entry in prior for message in (
                {"role": "user", "content": entry.user}, {"role": "assistant", "content": entry.assistant})]

    @property
    def last_topic(self):
        with self._owner._condition:
            prior, previous = self._prior()
            return prior[-1].topic if prior and prior[-1].marker == previous else None

    def remember(self, user, assistant, topic=None):
        if not safe_text(user) or not safe_text(assistant):
            return False
        if topic is not None and (not isinstance(topic, str) or not TOPIC.fullmatch(topic)):
            return False
        with self._owner._condition:
            if (not self._available() or self._written or self._cleared
                    or self._now + self._owner._ttl <= self._owner._clock()):
                return False
            self._scope.exchanges.append(Exchange(self._now, self._marker, self._scope.previous, user, assistant, topic))
            self._written = True
            self._owner._condition.notify_all()
            return True

    def clear(self):
        with self._owner._condition:
            if not self._available() or self._cleared:
                return False
            self._scope.exchanges.clear()
            self._scope.pending = None
            self._cleared = True
            self._owner._condition.notify_all()
            return True

    def stage_decision(self, kind, terms, language):
        with self._owner._condition:
            if not self._available() or self._cleared or self._now + self._owner._ttl <= self._owner._clock():
                return None
            draft = PendingDecision(self._now, self._marker, kind, terms.copy(), language)
            self._scope.pending = draft
            self._owner._condition.notify_all()
            return draft

    def pending_decision(self, *, for_current_turn=False):
        with self._owner._condition:
            self._owner._prune(self._owner._clock())
            draft = self._scope.pending
            if not self._open or self._cleared or self._epoch != self._owner._epoch or draft is None:
                return None
            if for_current_turn:
                return draft if draft.marker == self._marker else None
            return draft if self._available() and draft.marker == self._scope.previous else None

    def discard_decision(self, draft):
        with self._owner._condition:
            if self._available() and self._scope.pending is draft:
                self._scope.pending = None
                self._owner._condition.notify_all()

    def keep_decision(self, draft):
        with self._owner._condition:
            if self._available() and self._scope.pending is draft:
                self._scope.pending = replace(draft, marker=self._marker)


class RecentConversation:
    def __init__(self, *, clock=time.monotonic, ttl=1800, max_scopes=128, max_turns=32768):
        if not 0 < ttl <= 1800 or not 0 < max_scopes <= 128 or not 0 < max_turns <= 32768:
            raise ValueError("Invalid conversation limits.")
        self._clock = clock
        self._ttl = ttl
        self._max_scopes = max_scopes
        self._max_turns = max_turns
        self._condition = Condition()
        self._scopes = OrderedDict()
        self._seen = OrderedDict()
        self._suspended_until = 0
        self._epoch = 0
        self._worker = None

    def _prune(self, now):
        cutoff = now - self._ttl
        while self._seen and next(iter(self._seen.values())) <= cutoff:
            self._seen.popitem(last=False)
        for key, scope in list(self._scopes.items()):
            while scope.exchanges and scope.exchanges[0].at <= cutoff:
                scope.exchanges.popleft()
            if scope.pending and scope.pending.at <= cutoff:
                scope.pending = None
            if not scope.exchanges and scope.pending is None and scope.issued == scope.completed:
                del self._scopes[key]

    def _sweep(self):
        with self._condition:
            while True:
                now = self._clock()
                self._prune(now)
                oldest = [scope.exchanges[0].at for scope in self._scopes.values() if scope.exchanges]
                oldest.extend(scope.pending.at for scope in self._scopes.values() if scope.pending)
                if self._seen:
                    oldest.append(next(iter(self._seen.values())))
                if not oldest:
                    self._worker = None
                    return
                self._condition.wait(max(0.001, min(oldest) + self._ttl - now))

    def _scope(self, key):
        if key in self._scopes:
            self._scopes.move_to_end(key)
        else:
            if len(self._scopes) == self._max_scopes:
                oldest = next((k for k, state in self._scopes.items() if state.issued == state.completed), None)
                if oldest is None:
                    raise RuntimeError("All conversation scopes are busy.")
                evicted = self._scopes.pop(oldest)
                evicted.exchanges.clear()
                evicted.pending = None
            self._scopes[key] = Scope()
        return self._scopes[key]

    def _claim(self, marker, now):
        if now < self._suspended_until:
            self._suspended_until = now + self._ttl
            return False
        if marker in self._seen:
            return False
        if len(self._seen) == self._max_turns:
            self._epoch += 1
            for scope in self._scopes.values():
                scope.exchanges.clear()
                scope.pending = None
            self._seen.clear()
            self._suspended_until = now + self._ttl
            return False
        self._seen[marker] = now
        if self._worker is None:
            self._worker = Thread(target=self._sweep, name="conversation-expiry", daemon=True)
            self._worker.start()
        return True

    def busy_or_pending(self, profile, session):
        with self._condition:
            self._prune(self._clock())
            scope = self._scopes.get((profile, session))
            return scope is not None and (scope.issued != scope.completed or scope.pending is not None)

    @contextmanager
    def turn(self, profile, session, turn_id, *, retry=False):
        if type(retry) is not bool or not all(
                isinstance(value, str) and IDENTIFIER.fullmatch(value) for value in (profile, session, turn_id)):
            raise ValueError("Invalid conversation scope.")
        marker = hashlib.sha256(bytes.fromhex(profile + session + turn_id)).digest()
        with self._condition:
            self._prune(self._clock())
            key = (profile, session)
            known_retry = retry or marker in self._seen
            scope = self._scopes.get(key) if known_retry else self._scope(key)
            if scope is None:
                scope = Scope()
            position = scope.issued
            scope.issued += 1
            self._condition.wait_for(lambda: scope.completed == position)
            now = self._clock()
            self._prune(now)
            duplicate = known_retry or not self._claim(marker, now)
            view = ConversationTurn(self, scope, marker, duplicate, now)
        try:
            yield view
        finally:
            with self._condition:
                if view._available():
                    scope.previous = marker
                    if scope.pending is not None and scope.pending.marker != marker:
                        scope.pending = None
                view._open = False
                scope.completed += 1
                self._prune(self._clock())
                self._condition.notify_all()


recent = RecentConversation()
