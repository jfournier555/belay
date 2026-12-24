"""Tests for the approval audit log: append-only decisions,
identifiers only, search, CLI, backup inclusion."""

import io
import json
import os
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout

from harness.approvals import ApprovalQueue
from harness.audit import AuditLog
from harness.backups import backup_now
from harness.run import main


class TestAuditLog(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.audit_path = os.path.join(self.tmp.name, "audit.jsonl")
        self.queue = ApprovalQueue(
            os.path.join(self.tmp.name, "approvals.json"),
            audit=AuditLog(self.audit_path),
            audit_actor="cli",
        )

    def _submit(self, agent="briefer", account="Acme Corp"):
        return self.queue.submit(
            agent=agent,
            job={"account": account},
            draft="Secret draft body about %s." % account,
        )

    def test_decisions_appended_with_who_when_what(self):
        item = self._submit()
        self.queue.edit(item.id, "Edited body.")
        self.queue.approve(item.id, note="ship it")
        other = self._submit(agent="renewal-desk", account="Globex Inc")
        self.queue.reject(other.id)
        entries = AuditLog(self.audit_path).entries()
        self.assertEqual(
            [e["decision"] for e in entries],
            ["edited", "approved", "rejected"],
        )
        first = entries[0]
        self.assertEqual(first["draft_id"], item.id)
        self.assertEqual(first["agent"], "briefer")
        self.assertEqual(first["account"], "Acme Corp")
        self.assertEqual(first["actor"], "cli")
        self.assertTrue(first["timestamp"])
        self.assertTrue(first["user"])
        self.assertTrue(entries[1]["has_note"])

    def test_no_draft_or_note_bodies_in_log(self):
        item = self._submit()
        self.queue.approve(item.id, note="private note text")
        raw = open(self.audit_path, encoding="utf-8").read()
        self.assertNotIn("Secret draft body", raw)
        self.assertNotIn("private note text", raw)

    def test_append_only_prior_lines_unchanged(self):
        item = self._submit()
        self.queue.approve(item.id)
        before = open(self.audit_path, encoding="utf-8").read()
        other = self._submit()
        self.queue.reject(other.id)
        after = open(self.audit_path, encoding="utf-8").read()
        self.assertTrue(after.startswith(before))
        self.assertEqual(len(after.strip().splitlines()), 2)

    def test_search_filters_newest_first(self):
        a = self._submit()
        self.queue.approve(a.id)
        b = self._submit(agent="renewal-desk", account="Globex Inc")
        self.queue.reject(b.id)
        log = AuditLog(self.audit_path)
        self.assertEqual(
            [e["decision"] for e in log.search()], ["rejected", "approved"]
        )
        self.assertEqual(len(log.search(decision="approved")), 1)
        self.assertEqual(len(log.search(agent="renewal-desk")), 1)
        self.assertEqual(len(log.search(account="globex inc")), 1)
        self.assertEqual(len(log.search(draft_id=a.id)), 1)
        self.assertEqual(len(log.search(query="acme")), 1)
        self.assertEqual(log.search(query="nonexistent"), [])

    def test_corrupt_lines_skipped(self):
        item = self._submit()
        self.queue.approve(item.id)
        with open(self.audit_path, "a", encoding="utf-8") as f:
            f.write("not json\n")
        self.assertEqual(len(AuditLog(self.audit_path).entries()), 1)

    def test_cli_audit_search(self):
        item = self._submit()
        self.queue.approve(item.id)
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(
                ["audit", "--file", self.audit_path, "--decision", "approved"]
            )
        self.assertEqual(code, 0)
        self.assertIn(item.id, buf.getvalue())
        self.assertIn("approved", buf.getvalue())

    def test_audit_included_in_backup(self):
        item = self._submit()
        self.queue.approve(item.id)
        path = backup_now(self.tmp.name)
        self.assertIsNotNone(path)
        with zipfile.ZipFile(path) as zf:
            self.assertIn("audit.jsonl", zf.namelist())
            entry = json.loads(zf.read("audit.jsonl").decode().strip())
        self.assertEqual(entry["draft_id"], item.id)


if __name__ == "__main__":
    unittest.main()
