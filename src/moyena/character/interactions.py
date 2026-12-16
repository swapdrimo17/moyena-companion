"""Interaction delivery tracking: did a proactive behaviour actually reach the user?

The behaviour policy decides *whether* the companion may greet the user or
offer a break. Whether the character can show it *now* is a separate question:
it may be held, asleep or already busy. Phase 3 treated a decision as
delivered the moment it was made, so a break offer the character never showed
still started the cooldown and closed the episode.

Every proactive decision is therefore an ``InteractionRequest`` with a unique
id and an explicit outcome. The character side acknowledges what happened to
it; the policy treats a request as delivered only once it was DISPLAYED.

Lifecycle (``TRANSITIONS`` is the authoritative table)::

    REQUESTED --> ACCEPTED --> DISPLAYED --> COMPLETED | INTERRUPTED
        |             |            |       | DISMISSED | CANCELLED
        |             |            |       | ANSWERED (5C.1: an option clicked)
        |             |            |
        +-------------+--> REJECTED (character busy; still pending)
        |                       |
        |                       +--> REQUESTED (retry, attempts + 1)
        |
        +--> EXPIRED | CANCELLED (never shown)

An acknowledgement is applied only if the table allows it from the request's
current status, which makes duplicates and late or stale acknowledgements
harmless no-ops. Terminal requests accept nothing.

Phase 5C.1: check-ins are a third kind. A request may carry a ``topic``, an
opaque label from the issuer (the dialogue topic), so a retry speaks about the
same thing. Ledger entries never hold the words shown or the user's answer
text; ANSWERED's detail is the option id at most.

Milestone 1 adds two kinds: CONTEXT (a natural moment the working memory
proposed, or a follow-up the user asked for) and CONVERSATION (the user
clicked the character). Reasons, details and topics stay categorical: no app
name or bundle id ever enters the ledger, and ``clear`` empties it.

No Qt, no clocks of its own (every call takes ``now``), bounded memory.
"""

from __future__ import annotations

import itertools
from collections import Counter, OrderedDict, deque
from dataclasses import dataclass, replace
from enum import Enum
from typing import Protocol


class InteractionKind(Enum):
    GREET = "greet"
    SUGGEST_BREAK = "suggest_break"
    CHECK_IN = "check_in"  # Phase 5C.1
    CONTEXT = "context"  # M1: a context moment from working memory, or a requested follow-up
    CONVERSATION = "conversation"  # M1: the user clicked the character (never unsolicited)


class InteractionOutcome(Enum):
    REQUESTED = "requested"  # issued by the policy (again, on a retry)
    ACCEPTED = "accepted"  # the character took it on
    DISPLAYED = "displayed"  # actually presented: this is "delivered"
    COMPLETED = "completed"  # shown and ran to its natural end
    DISMISSED = "dismissed"  # shown and dismissed by the user
    INTERRUPTED = "interrupted"  # shown, then cut off (drag, pause, click)
    REJECTED = "rejected"  # the character was busy; not shown (may be retried)
    EXPIRED = "expired"  # never shown: too late, or retry budget used up
    CANCELLED = "cancelled"  # withdrawn without the user acting
    ANSWERED = "answered"  # Phase 5C.1: shown, and the user clicked one of its options


_O = InteractionOutcome

TRANSITIONS: dict[InteractionOutcome, frozenset[InteractionOutcome]] = {
    _O.REQUESTED: frozenset({_O.ACCEPTED, _O.DISPLAYED, _O.REJECTED, _O.EXPIRED, _O.CANCELLED}),
    _O.ACCEPTED: frozenset({_O.DISPLAYED, _O.REJECTED, _O.EXPIRED, _O.CANCELLED}),
    _O.REJECTED: frozenset({_O.REQUESTED, _O.EXPIRED, _O.CANCELLED}),
    _O.DISPLAYED: frozenset(
        {_O.COMPLETED, _O.INTERRUPTED, _O.DISMISSED, _O.CANCELLED, _O.ANSWERED}
    ),
    _O.COMPLETED: frozenset(),
    _O.DISMISSED: frozenset(),
    _O.INTERRUPTED: frozenset(),
    _O.EXPIRED: frozenset(),
    _O.CANCELLED: frozenset(),
    _O.ANSWERED: frozenset(),
}

TERMINAL = frozenset(o for o, nxt in TRANSITIONS.items() if not nxt)
# Not yet shown and not finished: the policy may still retry or expire these.
UNDELIVERED = frozenset({_O.REQUESTED, _O.ACCEPTED, _O.REJECTED})
# Outcomes the character side reports. REQUESTED and EXPIRED belong to the policy.
CHARACTER_OUTCOMES = frozenset(
    {
        _O.ACCEPTED,
        _O.DISPLAYED,
        _O.COMPLETED,
        _O.DISMISSED,
        _O.INTERRUPTED,
        _O.REJECTED,
        _O.CANCELLED,
        _O.ANSWERED,
    }
)


@dataclass(frozen=True, slots=True)
class InteractionRequest:
    id: int  # unique per ledger, increasing; never reused
    kind: InteractionKind
    reason: str
    episode: tuple[str, float]  # what this request is about (the policy's episode key)
    created_at: float
    expires_at: float  # not shown by then: EXPIRED
    attempts: int = 1  # times the policy has issued it
    status: InteractionOutcome = _O.REQUESTED
    last_attempt_at: float = 0.0
    displayed_at: float | None = None
    ended_at: float | None = None
    detail: str = ""  # why it last changed (busy state, interruption, expiry reason)
    topic: str = ""  # Phase 5C.1: what it is about, for the dialogue (opaque here)

    @property
    def delivered(self) -> bool:
        """Delivered means displayed, however it ended afterwards."""
        return self.displayed_at is not None

    @property
    def terminal(self) -> bool:
        return self.status in TERMINAL

    @property
    def undelivered(self) -> bool:
        return self.status in UNDELIVERED


@dataclass(frozen=True, slots=True)
class LedgerEntry:
    request_id: int
    kind: InteractionKind
    outcome: InteractionOutcome
    at: float
    attempt: int
    detail: str = ""


@dataclass(frozen=True, slots=True)
class LedgerSnapshot:
    """Cheap, immutable view for a diagnostics tab."""

    open: tuple[InteractionRequest, ...]  # not finished: pending or on screen
    recent: tuple[InteractionRequest, ...]  # finished, newest first
    log: tuple[LedgerEntry, ...]  # latest outcomes, newest first
    totals: dict[str, int]  # outcome value -> count since start
    ignored: int  # acknowledgements dropped (duplicate, stale, unknown)
    delivery: str  # one-line status
    last_interruption: str | None


class Acknowledger(Protocol):
    """What the character side needs from the policy."""

    def acknowledge(
        self, request_id: int, outcome: InteractionOutcome, now: float, detail: str = ""
    ) -> bool: ...


class InteractionLedger:
    """Bounded record of recent interaction requests and their outcomes.

    Open requests are never evicted while undelivered (the policy keeps at most
    one per kind), so the ledger cannot lose track of a pending retry; closed
    ones roll off once ``capacity`` is reached.
    """

    def __init__(self, capacity: int = 32, history: int = 128) -> None:
        if capacity < 4 or history < 1:
            raise ValueError("ledger capacity must be >= 4 and history >= 1")
        self._capacity = capacity
        self._ids = itertools.count(1)
        self._requests: OrderedDict[int, InteractionRequest] = OrderedDict()
        self._log: deque[LedgerEntry] = deque(maxlen=history)
        self._totals: Counter[str] = Counter()
        self._ignored = 0
        self._last_interruption: str | None = None

    # -- queries -------------------------------------------------------------

    def __len__(self) -> int:
        return len(self._requests)

    def get(self, request_id: int) -> InteractionRequest | None:
        return self._requests.get(request_id)

    def undelivered(self, kind: InteractionKind | None = None) -> list[InteractionRequest]:
        return [
            r for r in self._requests.values() if r.undelivered and (kind is None or r.kind is kind)
        ]

    def displayed(self) -> list[InteractionRequest]:
        """Requests on screen now: DISPLAYED and not yet ended."""
        return [r for r in self._requests.values() if r.status is _O.DISPLAYED]

    @property
    def log(self) -> tuple[LedgerEntry, ...]:
        return tuple(self._log)

    @property
    def ignored(self) -> int:
        return self._ignored

    # -- changes -------------------------------------------------------------

    def issue(
        self,
        kind: InteractionKind,
        reason: str,
        episode: tuple[str, float],
        now: float,
        ttl: float,
        *,
        topic: str = "",
    ) -> InteractionRequest:
        req = InteractionRequest(
            id=next(self._ids),
            kind=kind,
            reason=reason,
            episode=episode,
            created_at=now,
            expires_at=now + ttl,
            last_attempt_at=now,
            topic=topic,
        )
        self._requests[req.id] = req
        self._note(req, _O.REQUESTED, now, "")
        self._evict()
        return req

    def retry(self, request_id: int, now: float) -> InteractionRequest | None:
        """Issue a REJECTED request again. Returns the updated request."""
        req = self._requests.get(request_id)
        if req is None or _O.REQUESTED not in TRANSITIONS[req.status]:
            return None
        req = replace(
            req, status=_O.REQUESTED, attempts=req.attempts + 1, last_attempt_at=now, detail=""
        )
        self._requests[request_id] = req
        self._note(req, _O.REQUESTED, now, f"retry {req.attempts}")
        return req

    def record(
        self, request_id: int, outcome: InteractionOutcome, now: float, detail: str = ""
    ) -> InteractionRequest | None:
        """Apply ``outcome`` if the lifecycle allows it from the current status.
        Returns the updated request, or None if the outcome was ignored."""
        req = self._requests.get(request_id)
        if req is None or outcome is _O.REQUESTED or outcome not in TRANSITIONS[req.status]:
            self._ignored += 1
            return None
        changes: dict[str, object] = {"status": outcome, "detail": detail}
        if outcome is _O.DISPLAYED:
            changes["displayed_at"] = now
        if outcome in TERMINAL:
            changes["ended_at"] = now
        req = replace(req, **changes)  # type: ignore[arg-type]
        self._requests[request_id] = req
        if outcome is _O.INTERRUPTED or (outcome is _O.REJECTED and detail):
            what = "interrupted" if outcome is _O.INTERRUPTED else "not shown"
            self._last_interruption = f"#{req.id} {req.kind.value} {what}: {detail}".rstrip(": ")
        self._note(req, outcome, now, detail)
        return req

    def _note(
        self, req: InteractionRequest, outcome: InteractionOutcome, now: float, detail: str
    ) -> None:
        self._log.append(LedgerEntry(req.id, req.kind, outcome, now, req.attempts, detail))
        self._totals[outcome.value] += 1

    def _evict(self) -> None:
        while len(self._requests) > self._capacity:
            victim = next(
                (rid for rid, r in self._requests.items() if not r.undelivered),
                None,
            )
            if victim is None:  # cannot happen with one pending request per kind
                return
            del self._requests[victim]

    def clear(self) -> None:
        """Forget every finished request and the outcome log (the user cleared
        what Moyena knows). Open requests stay: the policy still has to end
        them. Ids keep counting up, so an old id is never reused."""
        for rid in [rid for rid, r in self._requests.items() if r.terminal]:
            del self._requests[rid]
        self._log.clear()
        self._totals.clear()
        self._ignored = 0
        self._last_interruption = None

    # -- diagnostics ---------------------------------------------------------

    def snapshot(self, limit: int = 8) -> LedgerSnapshot:
        open_ = tuple(r for r in self._requests.values() if not r.terminal)
        closed = [r for r in reversed(self._requests.values()) if r.terminal][:limit]
        if open_:
            r = open_[-1]
            delivery = f"#{r.id} {r.kind.value}: {r.status.value} (attempt {r.attempts})"
        elif closed:
            r = closed[0]
            shown = "delivered" if r.delivered else "not delivered"
            delivery = f"last #{r.id} {r.kind.value}: {r.status.value}, {shown}"
        else:
            delivery = "no requests yet"
        return LedgerSnapshot(
            open=open_,
            recent=tuple(closed),
            log=tuple(itertools.islice(reversed(self._log), 2 * limit)),
            totals=dict(self._totals),
            ignored=self._ignored,
            delivery=delivery,
            last_interruption=self._last_interruption,
        )
