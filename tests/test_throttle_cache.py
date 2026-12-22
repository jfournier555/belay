"""Tests for rate limiting and gather caching (v0.20.7 hardening).

Fake clocks throughout: no real sleeps, no network. The limiter
and cache are unit-tested directly, then through the registry
(per-connector throttling, read-tool caching, write tools never
cached) and the approval queue (approval invalidates the cache).
"""

import os
import tempfile
import unittest

from harness.approvals import ApprovalQueue
from harness.llm import GuardedLLM
from harness.registry import Tool, ToolRegistry
from harness.throttle import (
    RateLimitExceeded,
    RateLimiter,
    TTLCache,
    call_with_backoff,
    invalidate_gather_caches,
    is_rate_limit_error,
)


class FakeClock:
    def __init__(self):
        self.now = 1000.0
        self.sleeps = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class TestRateLimiter(unittest.TestCase):
    def test_burst_then_throttle_then_refill(self):
        clock = FakeClock()
        limiter = RateLimiter(60, burst=2, clock=clock, sleeper=clock.sleep)
        self.assertTrue(limiter.try_acquire("gmail"))
        self.assertTrue(limiter.try_acquire("gmail"))
        self.assertFalse(limiter.try_acquire("gmail"))
        # A different connector has its own bucket.
        self.assertTrue(limiter.try_acquire("slack"))
        # 60/min refills one token per second.
        clock.now += 1.0
        self.assertTrue(limiter.try_acquire("gmail"))

    def test_acquire_waits_with_backoff(self):
        clock = FakeClock()
        limiter = RateLimiter(60, burst=1, clock=clock, sleeper=clock.sleep)
        limiter.acquire("llm")
        limiter.acquire("llm", max_wait_seconds=5.0)
        self.assertTrue(clock.sleeps)
        self.assertGreaterEqual(clock.now, 1001.0)

    def test_acquire_raises_past_the_bound(self):
        clock = FakeClock()
        limiter = RateLimiter(1, burst=1, clock=clock, sleeper=clock.sleep)
        limiter.acquire("llm")
        with self.assertRaises(RateLimitExceeded):
            limiter.acquire("llm", max_wait_seconds=0.2)

    def test_zero_rate_disables(self):
        limiter = RateLimiter(0)
        for _ in range(100):
            self.assertTrue(limiter.try_acquire("anything"))
        limiter.acquire("anything", max_wait_seconds=0)


class TestBackoff(unittest.TestCase):
    def test_rate_limit_error_detection(self):
        self.assertTrue(is_rate_limit_error(RuntimeError("HTTP 429")))
        self.assertTrue(is_rate_limit_error(RuntimeError("Rate limit hit")))

        class Resp:
            status_code = 429

        class HttpErr(Exception):
            response = Resp()

        self.assertTrue(is_rate_limit_error(HttpErr()))
        self.assertFalse(is_rate_limit_error(RuntimeError("boom")))

    def test_retries_then_succeeds(self):
        calls = []
        sleeps = []

        def flaky():
            calls.append(1)
            if len(calls) < 3:
                raise RuntimeError("429 too many requests")
            return "ok"

        self.assertEqual(
            call_with_backoff(flaky, sleeper=sleeps.append), "ok"
        )
        self.assertEqual(len(calls), 3)
        self.assertEqual(sleeps, [0.5, 1.0])

    def test_other_errors_propagate_immediately(self):
        calls = []

        def broken():
            calls.append(1)
            raise ValueError("nope")

        with self.assertRaises(ValueError):
            call_with_backoff(broken, sleeper=lambda s: None)
        self.assertEqual(len(calls), 1)


class TestTTLCache(unittest.TestCase):
    def test_hit_expiry_and_invalidate(self):
        clock = FakeClock()
        cache = TTLCache(60, clock=clock)
        cache.put("k", {"v": 1})
        self.assertEqual(cache.get("k"), {"v": 1})
        clock.now += 61
        self.assertIsNone(cache.get("k"))
        cache.put("k", {"v": 2})
        self.assertEqual(cache.invalidate(), 1)
        self.assertIsNone(cache.get("k"))

    def test_values_are_copied(self):
        cache = TTLCache(60)
        cache.put("k", {"items": [1]})
        cache.get("k")["items"].append(2)
        self.assertEqual(cache.get("k"), {"items": [1]})

    def test_zero_ttl_disables(self):
        cache = TTLCache(0)
        cache.put("k", {"v": 1})
        self.assertIsNone(cache.get("k"))


def _registry(calls, limiter=None, cache=None):
    registry = ToolRegistry(
        limiter=limiter if limiter is not None else RateLimiter(0),
        cache=cache if cache is not None else TTLCache(300),
    )
    registry.register(
        Tool(
            name="gmail_search_messages",
            description="Search.",
            handler=lambda **kw: calls.append(kw) or {"n": len(calls)},
        )
    )
    registry.register(
        Tool(
            name="salesforce_update_record",
            description="Write.",
            write=True,
            handler=lambda **kw: calls.append(kw) or {"n": len(calls)},
        )
    )
    return registry


class TestRegistryCacheAndLimit(unittest.TestCase):
    def test_read_tool_cached_by_args(self):
        calls = []
        registry = _registry(calls)
        first = registry.call("gmail_search_messages", query="Acme")
        second = registry.call("gmail_search_messages", query="Acme")
        self.assertEqual(first, second)
        self.assertEqual(len(calls), 1)
        registry.call("gmail_search_messages", query="Beta")
        self.assertEqual(len(calls), 2)

    def test_write_tool_never_cached(self):
        calls = []
        registry = _registry(calls)
        registry.call("salesforce_update_record", id="1")
        registry.call("salesforce_update_record", id="1")
        self.assertEqual(len(calls), 2)

    def test_invalidate_forces_refetch(self):
        calls = []
        registry = _registry(calls)
        registry.call("gmail_search_messages", query="Acme")
        registry.invalidate_cache()
        registry.call("gmail_search_messages", query="Acme")
        self.assertEqual(len(calls), 2)

    def test_connector_rate_limit_applies(self):
        clock = FakeClock()
        limiter = RateLimiter(1, burst=1, clock=clock, sleeper=clock.sleep)
        calls = []
        registry = _registry(calls, limiter=limiter, cache=TTLCache(0))
        registry.call("gmail_search_messages", query="a")
        with self.assertRaises(RateLimitExceeded):
            # acquire waits up to the registry default bound on
            # fake time; the refill needs 60s, so it raises.
            registry.call("gmail_search_messages", query="b")

    def test_approval_invalidates_gather_cache(self):
        calls = []
        registry = _registry(calls)
        registry.call("gmail_search_messages", query="Acme")
        with tempfile.TemporaryDirectory() as tmp:
            queue = ApprovalQueue(os.path.join(tmp, "approvals.json"))
            item = queue.submit("briefer", {"account": "Acme"}, "draft")
            queue.approve(item.id)
        registry.call("gmail_search_messages", query="Acme")
        self.assertEqual(len(calls), 2)
        invalidate_gather_caches()


class _FakeRealLLM:
    """A non-stub client: base_url set, so the limiter applies."""

    base_url = "https://example.invalid/v1"
    model = "fake"
    last_usage = None

    def __init__(self, failures=0):
        self.calls = 0
        self.failures = failures

    def complete(self, prompt, system=None, model=None, temperature=None):
        self.calls += 1
        if self.calls <= self.failures:
            raise RuntimeError("429 rate limit")
        return "answer"


class TestLLMLimitAndBackoff(unittest.TestCase):
    def test_llm_rate_limit_applies_to_real_endpoints(self):
        clock = FakeClock()
        limiter = RateLimiter(1, burst=1, clock=clock, sleeper=clock.sleep)
        llm = GuardedLLM(
            _FakeRealLLM(), log_usage=False, limiter=limiter
        )
        self.assertEqual(llm.complete("hi"), "answer")
        # Second call waits on fake time; refill is 60s out and
        # the LLM bound is 30s, so it raises instead of hanging.
        with self.assertRaises(RateLimitExceeded):
            llm.complete("hi again")

    def test_llm_429_backs_off_and_retries(self):
        inner = _FakeRealLLM(failures=2)
        llm = GuardedLLM(
            inner, log_usage=False, limiter=RateLimiter(0)
        )
        self.assertEqual(llm.complete("hi"), "answer")
        self.assertEqual(inner.calls, 3)


if __name__ == "__main__":
    unittest.main()
