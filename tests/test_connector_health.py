"""Tests for connector self-healing: error classification,
stale-token detection, retry-with-backoff on read-safe calls
only, write exactly-once, and the health snapshot."""

import unittest

from harness.registry import Tool, ToolRegistry
from harness.throttle import (
    ConnectorAuthError,
    RateLimiter,
    TTLCache,
    call_with_connector_retry,
    classify_connector_error,
)


class HttpError(Exception):
    def __init__(self, status, message=""):
        super().__init__(message or "HTTP %d" % status)
        self.status_code = status


def _registry(handler, write=False, sleeps=None):
    registry = ToolRegistry(
        limiter=RateLimiter(0),
        cache=TTLCache(0),
        retry_sleeper=(sleeps.append if sleeps is not None else lambda s: None),
    )
    registry.register(
        Tool(
            name="salesforce_get_account",
            description="Get an account.",
            handler=handler,
            write=write,
        )
    )
    return registry


class TestClassify(unittest.TestCase):
    def test_status_classification(self):
        self.assertEqual(classify_connector_error(HttpError(401)), "auth")
        self.assertEqual(classify_connector_error(HttpError(403)), "auth")
        self.assertEqual(
            classify_connector_error(HttpError(429)), "rate_limit"
        )
        self.assertEqual(
            classify_connector_error(HttpError(503)), "transient"
        )
        self.assertEqual(
            classify_connector_error(HttpError(404)), "permanent"
        )

    def test_message_classification(self):
        self.assertEqual(
            classify_connector_error(Exception("invalid token")),
            "auth",
        )
        self.assertEqual(
            classify_connector_error(TimeoutError("timed out")),
            "transient",
        )
        self.assertEqual(
            classify_connector_error(ValueError("bad arg")), "permanent"
        )


class TestRetry(unittest.TestCase):
    def test_read_retries_transient_then_succeeds(self):
        calls = {"n": 0}
        sleeps = []

        def handler(**kw):
            calls["n"] += 1
            if calls["n"] < 3:
                raise HttpError(503)
            return {"name": "Acme Corp"}

        registry = _registry(handler, sleeps=sleeps)
        result = registry.call("salesforce_get_account", account="Acme")
        self.assertEqual(result["name"], "Acme Corp")
        self.assertEqual(calls["n"], 3)
        self.assertEqual(sleeps, [0.5, 1.0])

    def test_write_never_retried(self):
        calls = {"n": 0}

        def handler(**kw):
            calls["n"] += 1
            raise HttpError(503)

        registry = _registry(handler, write=True)
        with self.assertRaises(HttpError):
            registry.call("salesforce_get_account", account="Acme")
        self.assertEqual(calls["n"], 1)

    def test_non_idempotent_helper_runs_once(self):
        calls = {"n": 0}

        def fn():
            calls["n"] += 1
            raise HttpError(503)

        with self.assertRaises(HttpError):
            call_with_connector_retry(
                fn, idempotent=False, sleeper=lambda s: None
            )
        self.assertEqual(calls["n"], 1)

    def test_permanent_not_retried(self):
        calls = {"n": 0}

        def handler(**kw):
            calls["n"] += 1
            raise HttpError(404)

        registry = _registry(handler)
        with self.assertRaises(HttpError):
            registry.call("salesforce_get_account", account="Acme")
        self.assertEqual(calls["n"], 1)


class TestStaleTokenAndHealth(unittest.TestCase):
    def test_auth_surfaces_as_stale_token_and_is_not_retried(self):
        calls = {"n": 0}

        def handler(**kw):
            calls["n"] += 1
            raise HttpError(401, "Session expired")

        registry = _registry(handler)
        with self.assertRaises(ConnectorAuthError) as caught:
            registry.call("salesforce_get_account", account="Acme")
        self.assertIn("Re-authenticate", str(caught.exception))
        self.assertEqual(calls["n"], 1)
        health = registry.health_check()
        self.assertEqual(health[0]["connector"], "salesforce")
        self.assertEqual(health[0]["status"], "stale-token")
        self.assertEqual(health[0]["last_error_kind"], "auth")

    def test_health_unknown_before_any_call_ok_after(self):
        registry = _registry(lambda **kw: {"name": "Acme"})
        self.assertEqual(registry.health_check()[0]["status"], "unknown")
        registry.call("salesforce_get_account", account="Acme")
        health = registry.health_check()[0]
        self.assertEqual(health["status"], "ok")
        self.assertEqual(health["tools"], 1)
        self.assertEqual(health["consecutive_failures"], 0)


if __name__ == "__main__":
    unittest.main()
