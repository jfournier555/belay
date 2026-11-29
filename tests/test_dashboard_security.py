"""Tests for the dashboard security hardening (v0.18.7).

The dashboard is a local server with no login, and any webpage open
in the browser can send it requests, so every launch generates a
random request token, held in memory only and injected into the
served page, and the page's JS sends it back on every POST/DELETE.
A request with a foreign Host or Origin header is rejected. These
tests pin that: the token is per-launch and in the page, a request
without it is a 403, a foreign Host or Origin is a 403, and a
request with the token and a local Host succeeds. The model pull
endpoint is covered too: the model name is validated and the pull
runs as an argument list, never through a shell.
"""

import os
import re
import tempfile
import unittest
from types import SimpleNamespace

from fastapi.testclient import TestClient

from harness import ApprovalQueue, Config
from harness.config import OLLAMA_DEFAULT_MODEL
from harness.dashboard import create_app
from harness.wizard import OllamaSetup


def _sample_queue(path):
    queue = ApprovalQueue(path)
    queue.submit(
        agent="renewal-desk",
        job={"account": "Acme Corp"},
        draft="Renewal plan for Acme Corp.",
        sources=["salesforce_get_account"],
    )
    return queue


class DashboardTokenTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "approvals.json")
        self.queue = _sample_queue(self.path)
        self.app = create_app(Config(), self.queue)
        self.client = TestClient(self.app)

    def tearDown(self):
        self.tmp.cleanup()

    def _token(self):
        return self.app.state.csrf_token

    def _headers(self):
        return {"X-Belay-Token": self._token()}

    def test_index_injects_the_per_launch_token(self):
        res = self.client.get("/")
        self.assertEqual(res.status_code, 200)
        match = re.search(
            r'<meta name="belay-token" content="([^"]+)">', res.text
        )
        self.assertIsNotNone(match, "page carries no belay-token meta tag")
        self.assertEqual(match.group(1), self._token())
        self.assertNotEqual(match.group(1), "__BELAY_TOKEN__")

    def test_two_launches_get_different_tokens(self):
        other = create_app(Config(), self.queue)
        self.assertNotEqual(self._token(), other.state.csrf_token)

    def test_post_without_token_is_403_and_changes_nothing(self):
        item_id = self.queue.list_pending()[0].id
        res = self.client.post("/api/approvals/%s/approve" % item_id)
        self.assertEqual(res.status_code, 403)
        self.assertEqual(self.queue.get(item_id).status, "pending")

    def test_post_with_wrong_token_is_403(self):
        item_id = self.queue.list_pending()[0].id
        res = self.client.post(
            "/api/approvals/%s/approve" % item_id,
            headers={"X-Belay-Token": "not-the-token"},
        )
        self.assertEqual(res.status_code, 403)
        self.assertEqual(self.queue.get(item_id).status, "pending")

    def test_post_with_token_succeeds(self):
        item_id = self.queue.list_pending()[0].id
        res = self.client.post(
            "/api/approvals/%s/approve" % item_id, headers=self._headers()
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["status"], "approved")

    def test_delete_without_token_is_403(self):
        res = self.client.delete("/api/schedules/sched-nope")
        self.assertEqual(res.status_code, 403)

    def test_foreign_host_is_rejected_even_with_token(self):
        item_id = self.queue.list_pending()[0].id
        headers = dict(self._headers())
        headers["Host"] = "evil.example"
        res = self.client.post(
            "/api/approvals/%s/approve" % item_id, headers=headers
        )
        self.assertEqual(res.status_code, 403)
        self.assertEqual(self.queue.get(item_id).status, "pending")

    def test_foreign_origin_is_rejected(self):
        res = self.client.get(
            "/api/state", headers={"Origin": "https://evil.example"}
        )
        self.assertEqual(res.status_code, 403)
        item_id = self.queue.list_pending()[0].id
        headers = dict(self._headers())
        headers["Origin"] = "https://evil.example"
        res = self.client.post(
            "/api/approvals/%s/approve" % item_id, headers=headers
        )
        self.assertEqual(res.status_code, 403)
        self.assertEqual(self.queue.get(item_id).status, "pending")

    def test_local_origin_is_allowed(self):
        res = self.client.get(
            "/api/state", headers={"Origin": "http://127.0.0.1:8000"}
        )
        self.assertEqual(res.status_code, 200)
        res = self.client.get(
            "/api/state", headers={"Origin": "http://localhost:8000"}
        )
        self.assertEqual(res.status_code, 200)


class ModelNameValidationTestCase(unittest.TestCase):
    """The model pull takes its name from the request body, so the
    name is validated before the command is built, and the pull runs
    as an argument list, never through a shell."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.config = Config.from_env()
        self.config.approvals_file = os.path.join(
            self.tmp.name, "approvals.json"
        )
        self.config.memory_file = os.path.join(self.tmp.name, "memory.json")
        self.config.schedules_file = os.path.join(
            self.tmp.name, "schedules.json"
        )
        self.config.escalations_file = os.path.join(
            self.tmp.name, "escalations.json"
        )
        self.config.mcp_servers_file = os.path.join(
            self.tmp.name, "mcp-servers.json"
        )
        self.config.env_path = os.path.join(self.tmp.name, ".env")

    def tearDown(self):
        self.tmp.cleanup()

    def _setup(self, **overrides):
        defaults = {
            "run_fn": lambda cmd: SimpleNamespace(
                returncode=0, stdout="ok\n", stderr=""
            ),
            "reachable_fn": lambda url: True,
            "models_fn": lambda base: [OLLAMA_DEFAULT_MODEL],
            "sleep_fn": lambda s: None,
        }
        defaults.update(overrides)
        return OllamaSetup(self.config, **defaults)

    def test_pull_command_is_an_argument_list(self):
        record = []

        def run(cmd):
            record.append(cmd)
            return SimpleNamespace(returncode=0, stdout="ok\n", stderr="")

        setup = self._setup(run_fn=run)
        job = setup.start_pull("qwen2.5:14b")
        self.assertEqual(job.commands, [["ollama", "pull", "qwen2.5:14b"]])

    def test_pull_accepts_namespaced_model_names(self):
        setup = self._setup()
        job = setup.start_pull("namespace/model:tag")
        self.assertEqual(
            job.commands, [["ollama", "pull", "namespace/model:tag"]]
        )

    def test_pull_rejects_shell_metacharacters(self):
        setup = self._setup()
        for bad in (
            "llama3.1:8b; rm -rf ~",
            "llama3.1:8b && touch /tmp/pwned",
            "llama3.1:8b | cat /etc/passwd",
            "$(touch /tmp/pwned)",
            "`touch /tmp/pwned`",
            "llama3.1:8b\nrm -rf ~",
            "../etc/passwd",
            "llama 3.1",
        ):
            with self.assertRaises(ValueError, msg=bad):
                setup.start_pull(bad)
