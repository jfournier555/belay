"""Tests for backups of the local JSON stores (v0.20.0).

All against temp dirs, no real data dir: the stores are written
by hand, the backup zips are inspected directly, and the
refuse-to-overwrite rule is exercised by breaking the safety
backup on purpose.
"""

import io
import json
import os
import tempfile
import unittest
import zipfile
from unittest import mock

import harness.backups as backups


class TestBackupNow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self.stores = {
            "approvals.json": {"queue": ["a1"]},
            "memory.json": {"Acme Corp": ["m1"]},
            "schedules.json": {"jobs": []},
        }
        for name, data in self.stores.items():
            with open(os.path.join(self.dir, name), "w", encoding="utf-8") as f:
                json.dump(data, f)

    def tearDown(self):
        self.tmp.cleanup()

    def test_create_returns_zip_with_stores(self):
        path = backups.backup_now(self.dir)
        self.assertTrue(path.endswith(".zip"))
        self.assertTrue(os.path.isfile(path))
        with zipfile.ZipFile(path, "r") as zf:
            self.assertEqual(sorted(zf.namelist()), sorted(self.stores))
            for name, data in self.stores.items():
                self.assertEqual(json.loads(zf.read(name)), data)

    def test_env_file_is_never_backed_up(self):
        with open(os.path.join(self.dir, ".env"), "w", encoding="utf-8") as f:
            f.write("GMAIL_API_KEY=secret\n")
        path = backups.backup_now(self.dir)
        with zipfile.ZipFile(path, "r") as zf:
            self.assertNotIn(".env", zf.namelist())

    def test_nothing_to_back_up_returns_none(self):
        empty = tempfile.TemporaryDirectory()
        try:
            self.assertIsNone(backups.backup_now(empty.name))
            self.assertFalse(os.path.exists(os.path.join(empty.name, "backups")))
        finally:
            empty.cleanup()

    def test_prunes_to_last_seven(self):
        backups_dir = os.path.join(self.dir, "backups")
        os.makedirs(backups_dir)
        for day in range(1, 10):
            name = "belay-backup-202611%02d-120000.zip" % day
            with open(os.path.join(backups_dir, name), "wb") as f:
                f.write(b"x")
        path = backups.backup_now(self.dir)
        kept = sorted(os.listdir(backups_dir))
        self.assertEqual(len(kept), 7)
        self.assertIn(os.path.basename(path), kept)
        self.assertNotIn("belay-backup-20261101-120000.zip", kept)
        self.assertNotIn("belay-backup-20261102-120000.zip", kept)

    def test_list_newest_first(self):
        first = backups.backup_now(self.dir)
        with open(os.path.join(self.dir, "approvals.json"), "w", encoding="utf-8") as f:
            json.dump({"queue": ["a1", "a2"]}, f)
        # A later timestamp wins: rename the first backup older.
        older = os.path.join(
            os.path.dirname(first), "belay-backup-20260101-000000.zip"
        )
        os.rename(first, older)
        second = backups.backup_now(self.dir)
        listed = backups.list_backups(self.dir)
        self.assertEqual([item[0] for item in listed], [second, older])
        self.assertEqual(listed[0][2], os.path.getsize(second))

    def test_list_empty_dir(self):
        empty = tempfile.TemporaryDirectory()
        try:
            self.assertEqual(backups.list_backups(empty.name), [])
        finally:
            empty.cleanup()

    def test_try_backup_now_never_raises(self):
        with mock.patch.object(
            backups, "backup_now", side_effect=OSError("disk full")
        ):
            with mock.patch("builtins.print") as printed:
                self.assertIsNone(backups.try_backup_now(self.dir))
            self.assertTrue(printed.called)


class TestRestore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        with open(os.path.join(self.dir, "approvals.json"), "w", encoding="utf-8") as f:
            json.dump({"queue": ["a1"]}, f)
        self.backup = backups.backup_now(self.dir)
        with open(os.path.join(self.dir, "approvals.json"), "w", encoding="utf-8") as f:
            json.dump({"queue": ["a1", "a2", "a3"]}, f)

    def tearDown(self):
        self.tmp.cleanup()

    def _read(self, name):
        with open(os.path.join(self.dir, name), encoding="utf-8") as f:
            return json.load(f)

    def test_restore_puts_stores_back(self):
        safety = backups.restore_backup(self.backup, self.dir)
        self.assertEqual(self._read("approvals.json"), {"queue": ["a1"]})
        # The pre-restore state survives as a safety backup.
        self.assertTrue(safety and os.path.isfile(safety))
        with zipfile.ZipFile(safety, "r") as zf:
            self.assertEqual(
                json.loads(zf.read("approvals.json")),
                {"queue": ["a1", "a2", "a3"]},
            )

    def test_restore_with_no_current_stores_needs_no_safety(self):
        os.unlink(os.path.join(self.dir, "approvals.json"))
        safety = backups.restore_backup(self.backup, self.dir)
        self.assertIsNone(safety)
        self.assertEqual(self._read("approvals.json"), {"queue": ["a1"]})

    def test_restore_refuses_when_safety_backup_fails(self):
        with mock.patch.object(
            backups, "backup_now", side_effect=backups.BackupError("no disk")
        ):
            with self.assertRaises(backups.BackupError):
                backups.restore_backup(self.backup, self.dir)
        # The current stores are untouched.
        self.assertEqual(self._read("approvals.json"), {"queue": ["a1", "a2", "a3"]})

    def test_restore_missing_file(self):
        with self.assertRaises(backups.BackupError):
            backups.restore_backup(os.path.join(self.dir, "nope.zip"), self.dir)

    def test_restore_not_a_zip(self):
        bad = os.path.join(self.dir, "bad.zip")
        with open(bad, "w", encoding="utf-8") as f:
            f.write("not a zip")
        with self.assertRaises(backups.BackupError):
            backups.restore_backup(bad, self.dir)

    def test_restore_ignores_non_json_members(self):
        evil = os.path.join(self.dir, "evil.zip")
        with zipfile.ZipFile(evil, "w") as zf:
            zf.writestr("approvals.json", json.dumps({"queue": ["a1"]}))
            zf.writestr("../evil.json", json.dumps({"x": 1}))
            zf.writestr("sub/nested.json", json.dumps({"x": 2}))
        backups.restore_backup(evil, self.dir)
        self.assertEqual(self._read("approvals.json"), {"queue": ["a1"]})
        self.assertFalse(os.path.exists(os.path.join(self.dir, "evil.json")))
        self.assertFalse(os.path.exists(os.path.join(self.dir, "sub")))


class TestBackupCli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._orig = os.environ.get("BELAY_DATA_DIR")
        os.environ["BELAY_DATA_DIR"] = self.tmp.name
        with open(os.path.join(self.tmp.name, "approvals.json"), "w", encoding="utf-8") as f:
            json.dump({"queue": ["a1"]}, f)

    def tearDown(self):
        if self._orig is None:
            del os.environ["BELAY_DATA_DIR"]
        else:
            os.environ["BELAY_DATA_DIR"] = self._orig
        self.tmp.cleanup()

    def _run(self, argv):
        import io
        from contextlib import redirect_stdout, redirect_stderr

        from harness.run import main

        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_backup_create_and_list(self):
        code, out, _ = self._run(["backup", "create"])
        self.assertEqual(code, 0)
        self.assertIn("Backup created:", out)
        code, out, _ = self._run(["backup", "list"])
        self.assertEqual(code, 0)
        self.assertIn("belay-backup-", out)

    def test_backup_list_empty(self):
        os.unlink(os.path.join(self.tmp.name, "approvals.json"))
        code, out, _ = self._run(["backup", "list"])
        self.assertEqual(code, 0)
        self.assertIn("No backups yet.", out)

    def test_backup_restore_round_trip(self):
        code, out, _ = self._run(["backup", "create"])
        self.assertEqual(code, 0)
        backup_path = out.strip().split("Backup created: ")[1]
        with open(os.path.join(self.tmp.name, "approvals.json"), "w", encoding="utf-8") as f:
            json.dump({"queue": ["changed"]}, f)
        code, out, _ = self._run(["backup", "restore", backup_path])
        self.assertEqual(code, 0)
        self.assertIn("Restored from", out)
        with open(os.path.join(self.tmp.name, "approvals.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"queue": ["a1"]})

    def test_backup_restore_missing_is_error(self):
        code, _, err = self._run(["backup", "restore", "/nonexistent.zip"])
        self.assertEqual(code, 1)
        self.assertIn("No backup", err)


class TestSwapTakesBackup(unittest.TestCase):
    """The updater's staged swap backs the stores up first."""

    def test_apply_staged_update_backs_up_stores(self):
        import harness.updater as updater

        with tempfile.TemporaryDirectory() as d:
            orig_data_dir = updater.data_dir
            updater.data_dir = lambda: d
            try:
                with open(os.path.join(d, "approvals.json"), "w", encoding="utf-8") as f:
                    json.dump({"queue": ["a1"]}, f)
                install = os.path.join(d, "belay")
                with open(install, "wb") as f:
                    f.write(b"old-binary")
                script = os.path.join(d, "new-belay")
                with open(script, "w", encoding="utf-8") as f:
                    f.write("#!/bin/sh\necho \"Belay 0.21.0\"\n")
                os.chmod(script, 0o755)
                updater.stage_update(script, install)
                self.assertEqual(updater.apply_staged_update(install), "updated")
                stored = backups.list_backups(d)
                self.assertEqual(len(stored), 1)
                with zipfile.ZipFile(stored[0][0], "r") as zf:
                    self.assertEqual(
                        json.loads(zf.read("approvals.json")),
                        {"queue": ["a1"]},
                    )
            finally:
                updater.data_dir = orig_data_dir


if __name__ == "__main__":
    unittest.main()
