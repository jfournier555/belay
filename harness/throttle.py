"""Rate limiting and gather caching (v0.20.7 hardening).

Two small, dependency-free mechanisms:

- ``RateLimiter``: a thread-safe token bucket per key. The registry
  keys it by connector (tool-name prefix), the LLM wrapper keys it
  per model endpoint, so a runaway loop cannot hammer a customer
  system or burn provider quota. ``acquire`` waits for a token up
  to a bounded wait, then raises ``RateLimitExceeded``; callers
  that already degrade on failure (the gather path, the ask path)
  degrade the same way on a rate limit.
- ``TTLCache``: a thread-safe time-to-live cache for gathered
  connector context. Read tools only; write tools are never
  cached. Entries expire on their own, and the whole cache is
  invalidated when a human approves a draft or a writeback runs,
  so a decision never leaves stale records behind it.

Both take an injectable clock (and the limiter an injectable
sleeper) so tests run on fake time, never real sleeps.

Environment knobs (read at construction, so a test or a user can
override without code):
- ``BELAY_CONNECTOR_RATE_PER_MIN`` (default 120, 0 disables)
- ``BELAY_LLM_RATE_PER_MIN`` (default 60, 0 disables)
- ``BELAY_GATHER_CACHE_TTL_SECONDS`` (default 300, 0 disables)
"""

from __future__ import annotations

import copy
import os
import threading
import time
import weakref
from typing import Callable


class RateLimitExceeded(RuntimeError):
    """No token became available within the bounded wait."""


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        return float(raw)
    except (TypeError, ValueError):
        return default


class RateLimiter:
    """Token bucket, one bucket per key.

    ``rate_per_minute`` is the sustained rate; the bucket starts
    full with ``burst`` tokens (default: one minute of rate, at
    least 1) so normal interactive use never waits, while a loop
    is throttled to the sustained rate. A rate of 0 disables the
    limiter entirely.
    """

    def __init__(
        self,
        rate_per_minute: float,
        burst: float | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self.rate_per_minute = float(rate_per_minute or 0)
        self.burst = (
            float(burst)
            if burst is not None
            else max(1.0, self.rate_per_minute)
        )
        self._clock = clock
        self._sleeper = sleeper
        self._lock = threading.Lock()
        # key -> (tokens, last_refill_time)
        self._buckets: dict[str, tuple[float, float]] = {}

    @property
    def enabled(self) -> bool:
        return self.rate_per_minute > 0

    def _refill(self, key: str, now: float) -> float:
        tokens, last = self._buckets.get(key, (self.burst, now))
        elapsed = max(0.0, now - last)
        tokens = min(
            self.burst, tokens + elapsed * self.rate_per_minute / 60.0
        )
        self._buckets[key] = (tokens, now)
        return tokens

    def try_acquire(self, key: str) -> bool:
        """Take one token for ``key`` if available; never waits."""
        if not self.enabled:
            return True
        with self._lock:
            tokens = self._refill(key, self._clock())
            if tokens >= 1.0:
                self._buckets[key] = (tokens - 1.0, self._clock())
                return True
            return False

    def acquire(self, key: str, max_wait_seconds: float = 5.0) -> None:
        """Take one token, waiting with backoff up to the bound.

        The wait between checks grows (50ms doubling to 1s) so a
        throttled caller polls politely instead of spinning. Raises
        RateLimitExceeded when the bound passes with no token.
        """
        if not self.enabled:
            return
        deadline = self._clock() + max(0.0, max_wait_seconds)
        delay = 0.05
        while True:
            if self.try_acquire(key):
                return
            remaining = deadline - self._clock()
            if remaining <= 0:
                raise RateLimitExceeded(
                    "Rate limit for %r: no slot within %.1fs "
                    "(%g/min). Slow down or raise the limit."
                    % (key, max_wait_seconds, self.rate_per_minute)
                )
            self._sleeper(min(delay, remaining))
            delay = min(delay * 2, 1.0)


def connector_limiter() -> RateLimiter:
    """The per-connector limiter, rate from the environment."""
    return RateLimiter(_env_float("BELAY_CONNECTOR_RATE_PER_MIN", 120.0))


def llm_limiter() -> RateLimiter:
    """The per-LLM-endpoint limiter, rate from the environment."""
    return RateLimiter(_env_float("BELAY_LLM_RATE_PER_MIN", 60.0))


def is_rate_limit_error(exc: BaseException) -> bool:
    """True when an exception looks like a provider 429: an HTTP
    status of 429 on the exception or its response, or the words
    in the message. Used for backoff-and-retry on LLM calls."""
    status = getattr(exc, "status_code", None)
    if status is None:
        response = getattr(exc, "response", None)
        status = getattr(response, "status_code", None)
    if status == 429:
        return True
    text = str(exc).lower()
    return "429" in text or "rate limit" in text or "rate_limit" in text


def call_with_backoff(
    fn: Callable[[], object],
    attempts: int = 3,
    base_delay: float = 0.5,
    sleeper: Callable[[float], None] = time.sleep,
):
    """Call ``fn``; on a rate-limit error, wait and retry with
    exponential backoff (base, 2x, 4x...). Any other error, and a
    rate limit on the final attempt, propagates unchanged."""
    delay = base_delay
    for attempt in range(max(1, attempts)):
        try:
            return fn()
        except Exception as exc:
            if attempt + 1 >= attempts or not is_rate_limit_error(exc):
                raise
            sleeper(delay)
            delay *= 2


# ---------------------------------------------------------------------------
# Connector self-healing: error classification, health, safe retries.
# ---------------------------------------------------------------------------

# Error kinds a connector call can fail with. Only transient and
# rate_limit are worth retrying; auth means the token is stale and
# retrying the same token cannot heal it; permanent will fail the
# same way every time.
ERROR_KINDS = ("auth", "rate_limit", "transient", "permanent")

_AUTH_WORDS = (
    "unauthorized", "forbidden", "invalid token", "expired token",
    "token expired", "invalid_grant", "authentication failed",
    "not authenticated", "invalid api key", "invalid credentials",
)
_TRANSIENT_WORDS = (
    "timeout", "timed out", "connection", "temporarily",
    "service unavailable", "bad gateway", "gateway timeout",
    "internal server error", "econnreset", "broken pipe",
)


def _error_status(exc: BaseException) -> int | None:
    for candidate in (
        getattr(exc, "status_code", None),
        getattr(getattr(exc, "response", None), "status_code", None),
        getattr(exc, "status", None),
        getattr(exc, "code", None),
    ):
        if isinstance(candidate, int) and 100 <= candidate <= 599:
            return candidate
    return None


def classify_connector_error(exc: BaseException) -> str:
    """Classify a connector failure: auth | rate_limit | transient
    | permanent. HTTP status wins when present (401/403 auth,
    429 rate limit, 5xx transient); otherwise the message is
    matched. Unknown failures are permanent: retrying an error we
    do not understand is how a read loop becomes a hammer."""
    status = _error_status(exc)
    if status in (401, 403):
        return "auth"
    if status == 429:
        return "rate_limit"
    if status is not None and status >= 500:
        return "transient"
    if is_rate_limit_error(exc):
        return "rate_limit"
    text = str(exc).lower()
    if any(word in text for word in _AUTH_WORDS):
        return "auth"
    if any(word in text for word in _TRANSIENT_WORDS):
        return "transient"
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return "transient"
    return "permanent"


class ConnectorAuthError(RuntimeError):
    """A connector rejected the configured credentials (401/403):
    the token is stale or revoked. Raised instead of the raw
    vendor error so every surface (gather context, writeback
    result, doctor) says the actionable thing: re-authenticate.
    The original exception is chained."""

    def __init__(self, connector: str, original: BaseException) -> None:
        super().__init__(
            "%s authentication failed (stale or revoked token?): %s. "
            "Re-authenticate the connector; retrying will not heal it."
            % (connector, original)
        )
        self.connector = connector
        self.original = original


def call_with_connector_retry(
    fn: Callable[[], object],
    *,
    idempotent: bool,
    attempts: int = 3,
    base_delay: float = 0.5,
    max_delay: float = 8.0,
    sleeper: Callable[[float], None] = time.sleep,
):
    """Call ``fn`` with retry-with-backoff on transient and
    rate-limit failures. Guards:

    - Retries only idempotent/read-safe calls. A non-idempotent
      call (a write) runs exactly once, whatever it fails with:
      writeback exactly-once is preserved by never re-running a
      write whose outcome is unknown.
    - Auth failures are never retried: a stale token stays stale.
    - Permanent failures are never retried.
    """
    if not idempotent:
        return fn()
    delay = base_delay
    for attempt in range(max(1, attempts)):
        try:
            return fn()
        except Exception as exc:
            kind = classify_connector_error(exc)
            if attempt + 1 >= attempts or kind not in (
                "transient",
                "rate_limit",
            ):
                raise
            sleeper(min(delay, max_delay))
            delay *= 2


class ConnectorHealth:
    """Per-connector health from observed calls: last outcome,
    last error kind, consecutive failures, and whether the last
    failure was auth (stale token). Thread-safe; in-memory only,
    rebuilt from live calls each process. A connector with no
    observed call reports "unknown", never green."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state: dict[str, dict] = {}

    def _entry(self, connector: str) -> dict:
        return self._state.setdefault(
            connector,
            {
                "connector": connector,
                "status": "unknown",
                "last_error_kind": None,
                "last_error": None,
                "consecutive_failures": 0,
                "calls": 0,
                "last_checked_at": None,
            },
        )

    def record_success(self, connector: str) -> None:
        with self._lock:
            entry = self._entry(connector)
            entry["status"] = "ok"
            entry["last_error_kind"] = None
            entry["last_error"] = None
            entry["consecutive_failures"] = 0
            entry["calls"] += 1
            entry["last_checked_at"] = time.time()

    def record_failure(self, connector: str, exc: BaseException) -> str:
        """Record a failed call; returns the error kind."""
        kind = classify_connector_error(exc)
        with self._lock:
            entry = self._entry(connector)
            entry["status"] = "stale-token" if kind == "auth" else "failing"
            entry["last_error_kind"] = kind
            entry["last_error"] = str(exc)[:300]
            entry["consecutive_failures"] += 1
            entry["calls"] += 1
            entry["last_checked_at"] = time.time()
        return kind

    def snapshot(self, connectors: list[str] | None = None) -> list[dict]:
        """Health per connector, sorted by name. Connectors named
        but never called report unknown."""
        with self._lock:
            names = sorted(set(connectors or []) | set(self._state))
            return [
                dict(
                    self._state.get(
                        name,
                        {
                            "connector": name,
                            "status": "unknown",
                            "last_error_kind": None,
                            "last_error": None,
                            "consecutive_failures": 0,
                            "calls": 0,
                            "last_checked_at": None,
                        },
                    )
                )
                for name in names
            ]


class TTLCache:
    """Thread-safe TTL cache. Values are deep-copied in and out so
    a caller mutating a gathered result cannot poison the entry
    the next caller reads. A TTL of 0 disables the cache."""

    def __init__(
        self,
        ttl_seconds: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.ttl_seconds = float(ttl_seconds or 0)
        self._clock = clock
        self._lock = threading.Lock()
        self._entries: dict[object, tuple[float, object]] = {}

    @property
    def enabled(self) -> bool:
        return self.ttl_seconds > 0

    def get(self, key):
        """The cached value (a copy), or None on miss/expiry."""
        if not self.enabled:
            return None
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            stored_at, value = entry
            if self._clock() - stored_at >= self.ttl_seconds:
                del self._entries[key]
                return None
            return copy.deepcopy(value)

    def put(self, key, value) -> None:
        if not self.enabled:
            return
        with self._lock:
            self._entries[key] = (self._clock(), copy.deepcopy(value))

    def invalidate(self) -> int:
        """Drop every entry. Returns how many were dropped."""
        with self._lock:
            count = len(self._entries)
            self._entries.clear()
            return count

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


def gather_cache() -> TTLCache:
    """The gathered-context cache, TTL from the environment."""
    return TTLCache(_env_float("BELAY_GATHER_CACHE_TTL_SECONDS", 300.0))


# Live registries register their cache here (weakly, so a dead
# registry drops out on its own) and an approval or writeback
# invalidates all of them: the queue and the executor hold no
# registry reference of their own in every call path, and stale
# gathered context must not survive a human decision.
_live_caches: "weakref.WeakSet[TTLCache]" = weakref.WeakSet()
_live_lock = threading.Lock()


def register_cache(cache: TTLCache) -> None:
    with _live_lock:
        _live_caches.add(cache)


def invalidate_gather_caches() -> int:
    """Invalidate every live gather cache. Returns entries dropped.
    Never raises: invalidation must not break an approval."""
    dropped = 0
    try:
        with _live_lock:
            caches = list(_live_caches)
        for cache in caches:
            try:
                dropped += cache.invalidate()
            except Exception:
                continue
    except Exception:
        return dropped
    return dropped
