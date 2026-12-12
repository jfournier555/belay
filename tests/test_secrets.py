"""Tests for OS keychain secrets (v0.20.0).

The keychain backend is faked with a dict-backed keyring module so
the tests run anywhere, including a headless VM with no Secret
Service. The fallback path (no keychain, read from the environment)
is tested by removing the fake backend.
"""

import os
import sys
import tempfile
import types
import unittest

import harness.secrets as secrets


class FakeKeyring:
    """A dict-backed keyring module stand-in."""

    def __init__(self):
        self.store = {}
        self.fail = False

    def get_password(self, service, name):
        if self.fail:
            raise RuntimeError("backend broken")
        return self.store.get((service, name))

    def set_password(self, service, name, value):
        if self.fail:
            raise RuntimeError("backend broken")
        self.store[(service, name)] = value

    def delete_password(self, service, name):
        if self.fail:
            raise RuntimeError("backend broken")
        if (service, name) not in self.store:
            raise RuntimeError("not found")
        del self.store[(service, name)]

    def get_keyring(self):
        class Backend:
            pass

        return Backend()


def _install_fake(fake):
    module = types.ModuleType("keyring")
    module.get_password = fake.get_password
    module.set_password = fake.set_password
    module.delete_password = fake.delete_password
    module.get_keyring = fake.get_keyring
    sys.modules["keyring"] = module
    return module


class TestSecrets(unittest.TestCase):
    def setUp(self):
        self.fake = FakeKeyring()
        _install_fake(self.fake)
        self._saved_env = dict(os.environ)
        for key in secrets.SECRET_KEYS:
            os.environ.pop(key, None)
        secrets.fallback_keys.clear()
        secrets.blocked_keys.clear()
        os.environ.pop("BELAY_ALLOW_ENV_SECRETS", None)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._saved_env)
        sys.modules.pop("keyring", None)
        secrets.fallback_keys.clear()
        # Tests that simulated a missing keyring restore the real one.
        import importlib

        importlib.reload(secrets)

    def test_keychain_available(self):
        self.assertTrue(secrets.keychain_available())

    def test_set_and_get_from_keychain(self):
        secrets.set_secret("SLACK_BOT_TOKEN", "xoxb-test")
        self.assertEqual(secrets.get_secret("SLACK_BOT_TOKEN"), "xoxb-test")

    def test_keychain_wins_over_env(self):
        os.environ["SLACK_BOT_TOKEN"] = "xoxb-env"
        secrets.set_secret("SLACK_BOT_TOKEN", "xoxb-keychain")
        self.assertEqual(secrets.get_secret("SLACK_BOT_TOKEN"), "xoxb-keychain")

    def test_env_fallback_when_keychain_empty(self):
        os.environ["BELAY_ALLOW_ENV_SECRETS"] = "1"
        os.environ["SLACK_BOT_TOKEN"] = "xoxb-env"
        self.assertEqual(
            secrets.get_secret("SLACK_BOT_TOKEN", warn=False), "xoxb-env"
        )
        self.assertIn("SLACK_BOT_TOKEN", secrets.fallback_keys)

    def test_missing_secret_returns_none(self):
        self.assertIsNone(secrets.get_secret("SLACK_BOT_TOKEN", warn=False))

    def test_delete_secret(self):
        secrets.set_secret("SLACK_BOT_TOKEN", "xoxb-test")
        self.assertTrue(secrets.delete_secret("SLACK_BOT_TOKEN"))
        self.assertIsNone(secrets.get_secret("SLACK_BOT_TOKEN", warn=False))
        self.assertFalse(secrets.delete_secret("SLACK_BOT_TOKEN"))

    def test_keychain_unavailable_when_no_backend(self):
        # Simulate keyring not installed: _keyring() returns None.
        real = secrets._keyring
        secrets._keyring = lambda: None
        try:
            self.assertFalse(secrets.keychain_available())
            with self.assertRaises(secrets.KeychainUnavailable):
                secrets.set_secret("SLACK_BOT_TOKEN", "xoxb-test")
        finally:
            secrets._keyring = real

    def test_env_fallback_when_keyring_missing(self):
        real = secrets._keyring
        secrets._keyring = lambda: None
        os.environ["BELAY_ALLOW_ENV_SECRETS"] = "1"
        os.environ["SLACK_BOT_TOKEN"] = "xoxb-env"
        self.assertEqual(
            secrets.get_secret("SLACK_BOT_TOKEN", warn=False), "xoxb-env"
        )

    def test_migrate_env_file(self):
        with tempfile.NamedTemporaryFile(
            "w", delete=False, suffix=".env"
        ) as f:
            f.write("# comment\n")
            f.write("SLACK_BOT_TOKEN=xoxb-migrate\n")
            f.write("HARNESS_LLM_MODEL=llama3.1:8b\n")
            f.write("GONG_ACCESS_TOKEN=gong-token\n")
            path = f.name
        try:
            report = secrets.migrate_env_file(path)
            self.assertEqual(
                sorted(report["migrated"]),
                ["GONG_ACCESS_TOKEN", "SLACK_BOT_TOKEN"],
            )
            self.assertEqual(
                secrets.get_secret("SLACK_BOT_TOKEN", warn=False),
                "xoxb-migrate",
            )
            with open(path, encoding="utf-8") as f:
                remaining = f.read()
            self.assertIn("# comment", remaining)
            self.assertIn("HARNESS_LLM_MODEL=llama3.1:8b", remaining)
            self.assertNotIn("SLACK_BOT_TOKEN", remaining)
            self.assertNotIn("GONG_ACCESS_TOKEN", remaining)
        finally:
            os.unlink(path)

    def test_migrate_refuses_without_keychain(self):
        real = secrets._keyring
        secrets._keyring = lambda: None
        with tempfile.NamedTemporaryFile(
            "w", delete=False, suffix=".env"
        ) as f:
            f.write("SLACK_BOT_TOKEN=xoxb-migrate\n")
            path = f.name
        try:
            with self.assertRaises(secrets.KeychainUnavailable):
                secrets.migrate_env_file(path)
            with open(path, encoding="utf-8") as f:
                self.assertIn("SLACK_BOT_TOKEN", f.read())
        finally:
            os.unlink(path)

    def test_migrate_missing_file(self):
        report = secrets.migrate_env_file("/tmp/definitely-not-here-belay.env")
        self.assertEqual(report["migrated"], [])


if __name__ == "__main__":
    unittest.main()
