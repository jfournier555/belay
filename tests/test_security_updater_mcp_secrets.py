"""Security tests: updater fail-closed verification, MCP approval
auth, and the plaintext .env secrets gate.

Covers the A2 hardening: verify_asset refuses a missing, empty,
unlisted, or mismatched SHA256SUMS; MCP approve/reject require the
BELAY_MCP_APPROVAL_TOKEN when it is set and warn loudly when it is
not; get_secret reads the plaintext environment only under the
explicit BELAY_ALLOW_ENV_SECRETS=1 opt-in; migrate_env_file leaves
the rewritten file owner-only (0600). The release workflow and
dependency pins are checked as text so the suite stays green
without PyYAML.
"""

import hashlib
import io
import json
import os
import stat
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import harness.secrets as secrets
import harness.updater as updater
from harness.config import Config
from harness.mcp_server import approve_draft, list_approvals, reject_draft, run_agent

REPO = Path(__file__).resolve().parent.parent

# The release-workflow hardening (test gate, pip-audit, SBOM,
# generated SHA256SUMS) is committed locally but cannot push until
# the GitHub token gains workflow scope. Until it lands, the three
# workflow-text tests below skip instead of failing on every clone.
_WORKFLOW = (REPO / ".github" / "workflows" / "release.yml").read_text(
    encoding="utf-8"
)
_WORKFLOW_HARDENED = "pip-audit" in _WORKFLOW


def _write(path, data):
    with open(path, "wb") as f:
        f.write(data)
    return path


class TestVerifyAssetFailsClosed(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = b"belay-binary-bytes"
        self.path = _write(os.path.join(self.tmp.name, "belay-linux"), self.data)
        self.digest = hashlib.sha256(self.data).hexdigest()

    def tearDown(self):
        self.tmp.cleanup()

    def test_missing_listing_fails(self):
        self.assertFalse(updater.verify_asset(self.path, None))

    def test_empty_listing_fails(self):
        self.assertFalse(updater.verify_asset(self.path, ""))
        self.assertFalse(updater.verify_asset(self.path, "  \n\n"))

    def test_unlisted_asset_fails(self):
        listing = "%s  belay.exe\n" % self.digest
        self.assertFalse(updater.verify_asset(self.path, listing))

    def test_mismatched_hash_fails(self):
        listing = "%s  belay-linux\n" % ("0" * 64)
        self.assertFalse(updater.verify_asset(self.path, listing))

    def test_matching_hash_passes(self):
        listing = "%s  belay-linux\n" % self.digest
        self.assertTrue(updater.verify_asset(self.path, listing))
        # sha256sum binary-mode marker is accepted too.
        listing = "%s *belay-linux\n" % self.digest
        self.assertTrue(updater.verify_asset(self.path, listing))


class _FakeResponse:
    def __init__(self, payload):
        if isinstance(payload, dict):
            payload = json.dumps(payload).encode("utf-8")
        elif isinstance(payload, str):
            payload = payload.encode("utf-8")
        self._payload = payload

    def read(self, size=-1):
        if size is None or size < 0:
            return self._payload
        chunk, self._payload = self._payload[:size], self._payload[size:]
        return chunk

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class TestUpdateRefusesUnverified(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._orig_data_dir = updater.data_dir
        updater.data_dir = lambda: self.tmp.name
        self.install = _write(os.path.join(self.tmp.name, "belay"), b"old")

    def tearDown(self):
        updater.data_dir = self._orig_data_dir
        self.tmp.cleanup()

    def _run_update(self, assets, sums_body=None):
        def fake(request, timeout=None):
            url = request.full_url if hasattr(request, "full_url") else str(request)
            if "releases/latest" in url:
                return _FakeResponse(
                    {"tag_name": "v99.0.0", "assets": assets}
                )
            if "SHA256SUMS" in url:
                return _FakeResponse(sums_body or "")
            return _FakeResponse(b"new-binary-bytes")

        with mock.patch("sys.platform", "linux"):
            return updater.update(install_path=self.install, urlopen=fake)

    def test_release_without_sha256sums_is_refused(self):
        assets = [
            {
                "name": "belay-linux",
                "browser_download_url": "https://example.invalid/belay-linux",
            }
        ]
        report = self._run_update(assets)
        self.assertEqual(report["status"], "verify-failed")
        self.assertIn("no SHA256SUMS", report["detail"])
        self.assertFalse(os.path.exists(self.install + ".new"))

    def test_empty_sha256sums_is_refused(self):
        assets = [
            {
                "name": "belay-linux",
                "browser_download_url": "https://example.invalid/belay-linux",
            },
            {
                "name": "SHA256SUMS",
                "browser_download_url": "https://example.invalid/SHA256SUMS",
            },
        ]
        report = self._run_update(assets, sums_body="\n")
        self.assertEqual(report["status"], "verify-failed")
        self.assertIn("empty", report["detail"])
        self.assertFalse(os.path.exists(self.install + ".new"))

    def test_staged_without_sidecar_or_sums_is_invalid(self):
        staged = _write(self.install + ".new", b"unverified-bytes")
        self.assertEqual(updater.apply_staged_update(self.install), "invalid")
        self.assertFalse(os.path.exists(staged))
        with open(self.install, "rb") as f:
            self.assertEqual(f.read(), b"old")


class _McpCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._saved = {}
        for key, name in (
            ("HARNESS_APPROVALS_FILE", "approvals.json"),
            ("HARNESS_MEMORY_FILE", "memory.json"),
            ("HARNESS_ESCALATIONS_FILE", "escalations.json"),
            ("HARNESS_MCP_SERVERS_FILE", "mcp-servers.json"),
        ):
            self._saved[key] = os.environ.get(key)
            os.environ[key] = os.path.join(self.tmp.name, name)
        self._saved["HARNESS_STUB"] = os.environ.get("HARNESS_STUB")
        os.environ["HARNESS_STUB"] = "1"
        self._saved["BELAY_MCP_APPROVAL_TOKEN"] = os.environ.get(
            "BELAY_MCP_APPROVAL_TOKEN"
        )
        os.environ.pop("BELAY_MCP_APPROVAL_TOKEN", None)
        self.config = Config.from_env()

    def tearDown(self):
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.tmp.cleanup()

    def _queue(self):
        return run_agent(self.config, agent="briefer", account="Acme Corp")


class TestMcpApprovalAuth(_McpCase):
    def test_missing_token_denied_when_env_set(self):
        os.environ["BELAY_MCP_APPROVAL_TOKEN"] = "s3cret-token"
        draft = self._queue()
        with self.assertRaises(ValueError):
            approve_draft(self.config, item_id=draft["draft_id"])
        self.assertEqual(len(list_approvals(self.config)["pending"]), 1)

    def test_wrong_token_denied_when_env_set(self):
        os.environ["BELAY_MCP_APPROVAL_TOKEN"] = "s3cret-token"
        draft = self._queue()
        with self.assertRaises(ValueError):
            approve_draft(
                self.config,
                item_id=draft["draft_id"],
                approval_token="wrong-token",
            )
        with self.assertRaises(ValueError):
            reject_draft(
                self.config,
                item_id=draft["draft_id"],
                approval_token="wrong-token",
            )
        self.assertEqual(len(list_approvals(self.config)["pending"]), 1)

    def test_correct_token_approves_and_rejects(self):
        os.environ["BELAY_MCP_APPROVAL_TOKEN"] = "s3cret-token"
        draft = self._queue()
        result = approve_draft(
            self.config,
            item_id=draft["draft_id"],
            approval_token="s3cret-token",
        )
        self.assertEqual(result["status"], "approved")
        draft = self._queue()
        result = reject_draft(
            self.config,
            item_id=draft["draft_id"],
            approval_token="s3cret-token",
        )
        self.assertEqual(result["status"], "rejected")

    def test_unset_env_warns_loudly_but_works(self):
        draft = self._queue()
        err = io.StringIO()
        with redirect_stderr(err):
            result = approve_draft(self.config, item_id=draft["draft_id"])
        self.assertEqual(result["status"], "approved")
        warning = err.getvalue()
        self.assertIn("WITHOUT", warning)
        self.assertIn("BELAY_MCP_APPROVAL_TOKEN", warning)


class _FakeKeyring:
    def __init__(self):
        self.store = {}

    def get_password(self, service, name):
        return self.store.get((service, name))

    def set_password(self, service, name, value):
        self.store[(service, name)] = value

    def delete_password(self, service, name):
        if (service, name) not in self.store:
            raise RuntimeError("not found")
        del self.store[(service, name)]

    def get_keyring(self):
        class Backend:
            pass

        return Backend()


class TestEnvSecretsGate(unittest.TestCase):
    def setUp(self):
        self.fake = _FakeKeyring()
        module = types.ModuleType("keyring")
        module.get_password = self.fake.get_password
        module.set_password = self.fake.set_password
        module.delete_password = self.fake.delete_password
        module.get_keyring = self.fake.get_keyring
        sys.modules["keyring"] = module
        self._saved_env = dict(os.environ)
        for key in secrets.SECRET_KEYS:
            os.environ.pop(key, None)
        os.environ.pop("BELAY_ALLOW_ENV_SECRETS", None)
        secrets.fallback_keys.clear()
        secrets.blocked_keys.clear()

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._saved_env)
        sys.modules.pop("keyring", None)
        secrets.fallback_keys.clear()
        secrets.blocked_keys.clear()
        import importlib

        importlib.reload(secrets)

    def test_env_secret_refused_without_opt_in(self):
        os.environ["SLACK_BOT_TOKEN"] = "xoxb-env"
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertIsNone(secrets.get_secret("SLACK_BOT_TOKEN"))
        self.assertIn("SLACK_BOT_TOKEN", secrets.blocked_keys)
        self.assertIn("belay secrets migrate", err.getvalue())
        self.assertIn("BELAY_ALLOW_ENV_SECRETS=1", err.getvalue())

    def test_env_secret_refused_with_wrong_opt_in_value(self):
        os.environ["SLACK_BOT_TOKEN"] = "xoxb-env"
        os.environ["BELAY_ALLOW_ENV_SECRETS"] = "yes"
        self.assertIsNone(secrets.get_secret("SLACK_BOT_TOKEN", warn=False))

    def test_env_secret_read_with_explicit_opt_in(self):
        os.environ["SLACK_BOT_TOKEN"] = "xoxb-env"
        os.environ["BELAY_ALLOW_ENV_SECRETS"] = "1"
        self.assertEqual(
            secrets.get_secret("SLACK_BOT_TOKEN", warn=False), "xoxb-env"
        )
        self.assertIn("SLACK_BOT_TOKEN", secrets.fallback_keys)

    def test_keychain_wins_regardless_of_gate(self):
        os.environ["SLACK_BOT_TOKEN"] = "xoxb-env"
        secrets.set_secret("SLACK_BOT_TOKEN", "xoxb-keychain")
        self.assertEqual(
            secrets.get_secret("SLACK_BOT_TOKEN", warn=False), "xoxb-keychain"
        )
        self.assertNotIn("SLACK_BOT_TOKEN", secrets.blocked_keys)

    def test_summary_warning_names_blocked_keys(self):
        os.environ["SLACK_BOT_TOKEN"] = "xoxb-env"
        secrets.get_secret("SLACK_BOT_TOKEN", warn=False)
        err = io.StringIO()
        with redirect_stderr(err):
            secrets.warn_env_fallback()
        self.assertIn("NOT used", err.getvalue())
        self.assertIn("SLACK_BOT_TOKEN", err.getvalue())

    def test_set_secret_error_does_not_say_keep_in_env(self):
        real = secrets._keyring
        secrets._keyring = lambda: None
        try:
            with self.assertRaises(secrets.KeychainUnavailable) as caught:
                secrets.set_secret("SLACK_BOT_TOKEN", "xoxb-test")
        finally:
            secrets._keyring = real
        message = str(caught.exception)
        self.assertNotIn("Keep it in the .env", message)
        self.assertIn("BELAY_ALLOW_ENV_SECRETS=1", message)

    @unittest.skipIf(os.name != "posix", "POSIX permissions only")
    def test_migrate_rewrites_env_file_owner_only(self):
        with tempfile.NamedTemporaryFile(
            "w", delete=False, suffix=".env"
        ) as f:
            f.write("SLACK_BOT_TOKEN=xoxb-migrate\n")
            f.write("HARNESS_LLM_MODEL=llama3.1:8b\n")
            path = f.name
        os.chmod(path, 0o644)
        try:
            report = secrets.migrate_env_file(path)
            self.assertEqual(report["migrated"], ["SLACK_BOT_TOKEN"])
            mode = stat.S_IMODE(os.stat(path).st_mode)
            self.assertEqual(mode, 0o600)
        finally:
            os.unlink(path)


class TestReleaseWorkflowAndPins(unittest.TestCase):
    def _read(self, *parts):
        return (REPO.joinpath(*parts)).read_text(encoding="utf-8")

    @unittest.skipUnless(
        _WORKFLOW_HARDENED, "workflow hardening awaiting workflow scope"
    )
    def test_build_needs_test_gate(self):
        workflow = self._read(".github", "workflows", "release.yml")
        self.assertIn("\n  test:\n", workflow)
        self.assertIn("unittest discover", workflow)
        build = workflow.split("\n  build:\n", 1)[1]
        self.assertIn("needs: test", build.split("steps:", 1)[0])

    @unittest.skipUnless(
        _WORKFLOW_HARDENED, "workflow hardening awaiting workflow scope"
    )
    def test_audit_and_sbom_steps_present(self):
        workflow = self._read(".github", "workflows", "release.yml")
        self.assertIn("pip-audit", workflow)
        self.assertIn("cyclonedx-json", workflow)
        self.assertIn("sbom.cdx.json", workflow)
        self.assertIn("upload-artifact", workflow)

    @unittest.skipUnless(
        _WORKFLOW_HARDENED, "workflow hardening awaiting workflow scope"
    )
    def test_sha256sums_generated_and_shipped(self):
        workflow = self._read(".github", "workflows", "release.yml")
        self.assertIn("sha256sum", workflow)
        self.assertIn("artifacts/SHA256SUMS", workflow)

    def test_lock_pins_every_direct_dependency(self):
        lock = self._read("requirements.lock")
        for name in (
            "mcp",
            "httpx",
            "fastapi",
            "python-dotenv",
            "keyring",
            "scrapling",
        ):
            self.assertRegex(lock, r"(?m)^%s==" % name)

    def test_requirements_mirror_pyproject_with_bounds(self):
        requirements = self._read("requirements.txt")
        pyproject = self._read("pyproject.toml")
        for spec in (
            "mcp>=1.0,<2",
            "httpx>=0.27,<1",
            "fastapi>=0.110,<1",
            "python-dotenv>=1.0,<2",
            "keyring>=25,<26",
            "scrapling[fetchers]>=0.5.1,<0.6",
        ):
            self.assertIn(spec, requirements)
            self.assertIn('"%s"' % spec, pyproject)


if __name__ == "__main__":
    unittest.main()
