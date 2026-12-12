"""Tests for the updater (v0.20.0).

The GitHub API is faked with an injectable urlopen that returns a
canned latest-release payload, so no network is needed. The
once-a-day cap, version comparison, SHA256 verification, staging,
and rollback are all exercised against temp files.
"""

import hashlib
import io
import json
import os
import tempfile
import unittest
from unittest import mock

import harness.updater as updater


def _release(tag="v0.21.0", assets=None):
    return {
        "tag_name": tag,
        "published_at": "2026-12-05T00:00:00Z",
        "assets": assets if assets is not None else [],
    }


class FakeResponse:
    def __init__(self, payload):
        if isinstance(payload, (dict, list)):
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


def _urlopen_for(release, asset_bytes=None):
    def fake(request, timeout=None):
        url = request.full_url if hasattr(request, "full_url") else str(request)
        if "releases/latest" in url:
            return FakeResponse(release)
        if asset_bytes is not None:
            return FakeResponse(asset_bytes)
        return FakeResponse(b"")

    return fake


class TestVersionCompare(unittest.TestCase):
    def test_newer(self):
        self.assertTrue(updater.is_newer(_release("v0.21.0"), "0.19.0"))
        self.assertTrue(updater.is_newer(_release("0.21.0"), "0.20.0"))

    def test_not_newer(self):
        self.assertFalse(updater.is_newer(_release("v0.19.0"), "0.19.0"))
        self.assertFalse(updater.is_newer(_release("v0.18.0"), "0.19.0"))

    def test_missing_tag_never_newer(self):
        self.assertFalse(updater.is_newer({}))


class TestCheckForUpdate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._orig = updater._check_file_path
        updater._check_file_path = lambda: os.path.join(self.tmp.name, "update-check.json")

    def tearDown(self):
        updater._check_file_path = self._orig
        self.tmp.cleanup()

    def test_newer_release_returned(self):
        release = updater.check_for_update(
            urlopen=_urlopen_for(_release("v0.21.0")), now=1000000.0
        )
        self.assertIsNotNone(release)
        self.assertEqual(release["tag_name"], "v0.21.0")

    def test_up_to_date_returns_none(self):
        release = updater.check_for_update(
            urlopen=_urlopen_for(_release("v0.19.0")), now=1000000.0
        )
        self.assertIsNone(release)

    def test_once_a_day_cap(self):
        urlopen = _urlopen_for(_release("v0.21.0"))
        self.assertIsNotNone(updater.check_for_update(urlopen=urlopen, now=1000000.0))
        # One second later: still within the day, no second check.
        self.assertIsNone(updater.check_for_update(urlopen=urlopen, now=1000001.0))
        # A day later: due again.
        self.assertIsNotNone(
            updater.check_for_update(urlopen=urlopen, now=1000000.0 + 86401)
        )

    def test_failed_fetch_returns_none_but_counts(self):
        def failing(request, timeout=None):
            raise ConnectionError("no network")

        self.assertIsNone(updater.check_for_update(urlopen=failing, now=1000000.0))
        self.assertIsNone(updater.check_for_update(urlopen=failing, now=1000001.0))


class TestVerifyAsset(unittest.TestCase):
    def test_no_listing_fails_closed(self):
        with tempfile.NamedTemporaryFile("wb", delete=False) as f:
            f.write(b"data")
            path = f.name
        try:
            self.assertFalse(updater.verify_asset(path, None))
        finally:
            os.unlink(path)

    def test_matching_hash_passes(self):
        data = b"belay-binary"
        digest = hashlib.sha256(data).hexdigest()
        with tempfile.NamedTemporaryFile("wb", delete=False, suffix=".tar.gz") as f:
            f.write(data)
            path = f.name
        try:
            listing = "%s  %s\n" % (digest, os.path.basename(path))
            self.assertTrue(updater.verify_asset(path, listing))
            self.assertFalse(updater.verify_asset(path, "0" * 64 + "  " + os.path.basename(path)))
        finally:
            os.unlink(path)

    def test_unlisted_asset_fails_closed(self):
        with tempfile.NamedTemporaryFile("wb", delete=False) as f:
            f.write(b"data")
            path = f.name
        try:
            self.assertFalse(updater.verify_asset(path, "abc  other-file.tar.gz\n"))
        finally:
            os.unlink(path)


class TestStageAndRollback(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.install = os.path.join(self.tmp.name, "belay")
        with open(self.install, "wb") as f:
            f.write(b"old-binary")
        self.asset = os.path.join(self.tmp.name, "belay.tar.gz")
        with open(self.asset, "wb") as f:
            f.write(b"new-binary")

    def tearDown(self):
        self.tmp.cleanup()

    def test_stage_creates_new_and_backup(self):
        staged = updater.stage_update(self.asset, self.install)
        self.assertTrue(staged.endswith(".new"))
        with open(staged, "rb") as f:
            self.assertEqual(f.read(), b"new-binary")
        with open(self.install + ".bak", "rb") as f:
            self.assertEqual(f.read(), b"old-binary")
        # The running install is untouched until launch.
        with open(self.install, "rb") as f:
            self.assertEqual(f.read(), b"old-binary")

    def test_rollback_restores_backup(self):
        updater.stage_update(self.asset, self.install)
        with open(self.install, "wb") as f:
            f.write(b"broken-new")
        self.assertTrue(updater.rollback(self.install))
        with open(self.install, "rb") as f:
            self.assertEqual(f.read(), b"old-binary")

    def test_rollback_without_backup_is_false(self):
        self.assertFalse(updater.rollback(os.path.join(self.tmp.name, "nope")))

    def test_apply_staged_update_swaps_in(self):
        updater.stage_update(self.asset, self.install)
        # The staged file is a tarball, not an executable: the
        # --version start check fails, so it rolls back.
        result = updater.apply_staged_update(self.install)
        self.assertEqual(result, "rolled-back")
        with open(self.install, "rb") as f:
            self.assertEqual(f.read(), b"old-binary")

    def test_apply_with_nothing_staged(self):
        self.assertEqual(updater.apply_staged_update(self.install), "none")


class TestApplyStagedUpdate(unittest.TestCase):
    """The hardened swap: verification, backup-first, deferred locks."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._orig_data_dir = updater.data_dir
        updater.data_dir = lambda: self.tmp.name
        self.install = os.path.join(self.tmp.name, "belay")
        with open(self.install, "wb") as f:
            f.write(b"old-binary")
        # A staged file that actually runs: a shell script answering
        # --version with exit 0, the way a real Belay binary does.
        self.script = os.path.join(self.tmp.name, "new-belay")
        with open(self.script, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\necho \"Belay 0.21.0\"\n")
        os.chmod(self.script, 0o755)

    def tearDown(self):
        updater.data_dir = self._orig_data_dir
        self.tmp.cleanup()

    def _stage_script(self):
        return updater.stage_update(self.script, self.install)

    def test_apply_swaps_in_valid_executable(self):
        self._stage_script()
        self.assertEqual(updater.apply_staged_update(self.install), "updated")
        with open(self.install, "rb") as f:
            self.assertIn(b"Belay 0.21.0", f.read())
        with open(self.install + ".bak", "rb") as f:
            self.assertEqual(f.read(), b"old-binary")
        self.assertFalse(os.path.exists(self.install + ".new"))

    def test_apply_rejects_empty_staged_file(self):
        staged = self.install + ".new"
        with open(staged, "wb"):
            pass
        self.assertEqual(updater.apply_staged_update(self.install), "invalid")
        with open(self.install, "rb") as f:
            self.assertEqual(f.read(), b"old-binary")
        self.assertFalse(os.path.exists(staged))

    def test_apply_rejects_hash_mismatch(self):
        staged = self._stage_script()
        with open(staged, "wb") as f:
            f.write(b"tampered-bytes")
        self.assertEqual(updater.apply_staged_update(self.install), "invalid")
        with open(self.install, "rb") as f:
            self.assertEqual(f.read(), b"old-binary")
        self.assertFalse(os.path.exists(staged))

    def test_apply_creates_backup_when_missing(self):
        # Stage by hand, no .bak: the swap must make one first.
        staged = self.install + ".new"
        import shutil

        shutil.copy2(self.script, staged)
        digest = updater._sha256_file(staged)
        with open(staged + ".sha256", "w", encoding="utf-8") as f:
            f.write(digest + "\n")
        self.assertEqual(updater.apply_staged_update(self.install), "updated")
        with open(self.install + ".bak", "rb") as f:
            self.assertEqual(f.read(), b"old-binary")

    def test_apply_sums_fallback_accepts_listed_hash(self):
        # No sidecar: the release SHA256SUMS in the data dir is the check.
        staged = self.install + ".new"
        import shutil

        shutil.copy2(self.script, staged)
        digest = updater._sha256_file(staged)
        with open(os.path.join(self.tmp.name, "SHA256SUMS"), "w", encoding="utf-8") as f:
            f.write("%s  belay-linux\n" % digest)
        self.assertEqual(updater.apply_staged_update(self.install), "updated")

    def test_apply_sums_fallback_rejects_unlisted_hash(self):
        staged = self.install + ".new"
        import shutil

        shutil.copy2(self.script, staged)
        with open(os.path.join(self.tmp.name, "SHA256SUMS"), "w", encoding="utf-8") as f:
            f.write("%s  belay-linux\n" % ("0" * 64))
        self.assertEqual(updater.apply_staged_update(self.install), "invalid")
        with open(self.install, "rb") as f:
            self.assertEqual(f.read(), b"old-binary")

    def test_apply_deferred_when_install_locked(self):
        self._stage_script()
        with mock.patch("os.replace", side_effect=PermissionError("locked")):
            self.assertEqual(
                updater.apply_staged_update(self.install), "deferred"
            )
        with open(self.install, "rb") as f:
            self.assertEqual(f.read(), b"old-binary")
        self.assertTrue(os.path.exists(self.install + ".new"))


class TestUpdateFlow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._orig_data_dir = updater.data_dir
        updater.data_dir = lambda: self.tmp.name
        self.install = os.path.join(self.tmp.name, "belay")
        with open(self.install, "wb") as f:
            f.write(b"old-binary")

    def tearDown(self):
        updater.data_dir = self._orig_data_dir
        self.tmp.cleanup()

    def test_up_to_date(self):
        report = updater.update(
            install_path=self.install,
            urlopen=_urlopen_for(_release("v0.19.0")),
        )
        self.assertEqual(report["status"], "up-to-date")

    def test_no_asset(self):
        report = updater.update(
            install_path=self.install,
            urlopen=_urlopen_for(_release("v0.21.0", assets=[])),
        )
        self.assertEqual(report["status"], "no-asset")

    def test_staged_with_verified_asset(self):
        asset_bytes = b"new-binary-bytes"
        digest = hashlib.sha256(asset_bytes).hexdigest()
        sums = "%s  belay-linux.tar.gz\n" % digest
        assets = [
            {"name": "belay-linux.tar.gz", "browser_download_url": "https://example.invalid/belay-linux.tar.gz"},
            {"name": "SHA256SUMS", "browser_download_url": "https://example.invalid/SHA256SUMS"},
        ]

        def fake(request, timeout=None):
            url = request.full_url if hasattr(request, "full_url") else str(request)
            if "releases/latest" in url:
                return FakeResponse(_release("v0.21.0", assets=assets))
            if "SHA256SUMS" in url:
                return FakeResponse(sums)
            return FakeResponse(asset_bytes)

        report = updater.update(install_path=self.install, urlopen=fake)
        self.assertEqual(report["status"], "staged")
        self.assertTrue(os.path.exists(report["staged"]))

    def test_verify_failure_discards(self):
        asset_bytes = b"tampered-bytes"
        sums = "%s  belay-linux.tar.gz\n" % ("0" * 64)
        assets = [
            {"name": "belay-linux.tar.gz", "browser_download_url": "https://example.invalid/belay-linux.tar.gz"},
            {"name": "SHA256SUMS", "browser_download_url": "https://example.invalid/SHA256SUMS"},
        ]

        def fake(request, timeout=None):
            url = request.full_url if hasattr(request, "full_url") else str(request)
            if "releases/latest" in url:
                return FakeResponse(_release("v0.21.0", assets=assets))
            if "SHA256SUMS" in url:
                return FakeResponse(sums)
            return FakeResponse(asset_bytes)

        report = updater.update(install_path=self.install, urlopen=fake)
        self.assertEqual(report["status"], "verify-failed")
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "belay-linux.tar.gz")))


class TestMacDmgUpdate(unittest.TestCase):
    """The macOS dmg flow: a .dmg is mounted, the new .app is
    verified and copied over, the dmg is unmounted. No real dmg
    is mounted and /Applications is never touched: hdiutil is
    faked, and the .app lives in a temp dir."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._orig_data_dir = updater.data_dir
        updater.data_dir = lambda: self.tmp.name
        # The installed .app, with the old binary.
        self.app_dir = os.path.join(self.tmp.name, "Belay.app")
        self.install = os.path.join(
            self.app_dir, "Contents", "MacOS", "belay"
        )
        self._write_app(self.app_dir, "Belay 0.20.0")
        # The "mounted" dmg contents: a new .app.
        self.mount_dir = os.path.join(self.tmp.name, "mount")
        self.new_app = os.path.join(self.mount_dir, "Belay.app")
        self._write_app(self.new_app, "Belay 0.21.0")
        # A fake .dmg file to stage.
        self.dmg = os.path.join(self.tmp.name, "Belay-macos.dmg")
        with open(self.dmg, "wb") as f:
            f.write(b"fake-dmg-bytes")
        self.hdiutil_calls = []

    def tearDown(self):
        updater.data_dir = self._orig_data_dir
        self.tmp.cleanup()

    def _write_app(self, app_dir, version_line):
        binary = os.path.join(app_dir, "Contents", "MacOS", "belay")
        os.makedirs(os.path.dirname(binary), exist_ok=True)
        with open(binary, "w", encoding="utf-8") as f:
            f.write('#!/bin/sh\necho "%s"\n' % version_line)
        os.chmod(binary, 0o755)

    def _write_failing_app(self, app_dir):
        binary = os.path.join(app_dir, "Contents", "MacOS", "belay")
        os.makedirs(os.path.dirname(binary), exist_ok=True)
        with open(binary, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\nexit 1\n")
        os.chmod(binary, 0o755)

    def _fake_hdiutil(self, attach_ok=True, detach_ok=True, mount=None):
        import plistlib
        import subprocess

        mount = mount if mount is not None else self.mount_dir
        plist = plistlib.dumps(
            {
                "system-entities": [
                    {
                        "mount-point": mount,
                        "dev-entry": "/dev/disk2",
                        "volume-kind": "hfs",
                    }
                ]
            }
        )

        def fake(args, timeout=None):
            self.hdiutil_calls.append(list(args))
            if args[0] == "attach":
                if attach_ok:
                    return subprocess.CompletedProcess(
                        args, 0, stdout=plist, stderr=b""
                    )
                return subprocess.CompletedProcess(
                    args, 1, stdout=b"", stderr=b"no mount"
                )
            if args[0] == "detach":
                code = 0 if detach_ok else 1
                return subprocess.CompletedProcess(
                    args, code, stdout=b"", stderr=b""
                )
            raise AssertionError("unexpected hdiutil call: %r" % (args,))

        return fake

    def _stage_dmg(self):
        return updater.stage_update(self.dmg, self.install)

    def _installed_version(self):
        with open(self.install, "rb") as f:
            return f.read()

    def test_stage_dmg_uses_new_dmg_suffix(self):
        staged = self._stage_dmg()
        self.assertTrue(staged.endswith(".new.dmg"))
        self.assertTrue(os.path.exists(staged + ".sha256"))
        # No binary backup: the whole .app is backed up at swap time.
        self.assertFalse(os.path.exists(self.install + ".bak"))

    def test_dmg_happy_path(self):
        self._stage_dmg()
        with mock.patch.object(
            updater, "_hdiutil", self._fake_hdiutil()
        ), mock.patch("sys.platform", "darwin"):
            result = updater.apply_staged_update(self.install)
        self.assertEqual(result, "updated")
        self.assertIn(b"Belay 0.21.0", self._installed_version())
        with open(self.app_dir + ".bak" + "/Contents/MacOS/belay", "rb") as f:
            self.assertIn(b"Belay 0.20.0", f.read())
        self.assertFalse(os.path.exists(self.install + ".new.dmg"))
        self.assertFalse(os.path.exists(self.install + ".new.dmg.sha256"))
        verbs = [c[0] for c in self.hdiutil_calls]
        self.assertEqual(verbs, ["attach", "detach"])
        self.assertEqual(
            self.hdiutil_calls[1][1], self.mount_dir
        )  # detach got the mount point

    def test_dmg_version_check_failure_leaves_old_app(self):
        self._stage_dmg()
        self._write_failing_app(self.new_app)
        with mock.patch.object(
            updater, "_hdiutil", self._fake_hdiutil()
        ), mock.patch("sys.platform", "darwin"):
            result = updater.apply_staged_update(self.install)
        self.assertEqual(result, "invalid")
        self.assertIn(b"Belay 0.20.0", self._installed_version())
        self.assertFalse(os.path.exists(self.app_dir + ".bak"))
        self.assertFalse(os.path.exists(self.install + ".new.dmg"))
        verbs = [c[0] for c in self.hdiutil_calls]
        self.assertEqual(verbs, ["attach", "detach"])

    def test_dmg_mount_failure_defers_and_leaves_staged(self):
        self._stage_dmg()
        with mock.patch.object(
            updater, "_hdiutil", self._fake_hdiutil(attach_ok=False)
        ), mock.patch("sys.platform", "darwin"):
            result = updater.apply_staged_update(self.install)
        self.assertEqual(result, "deferred")
        self.assertIn(b"Belay 0.20.0", self._installed_version())
        self.assertTrue(os.path.exists(self.install + ".new.dmg"))
        self.assertEqual(self.hdiutil_calls, [["attach", self.install + ".new.dmg", "-nobrowse", "-readonly", "-plist"]])

    def test_dmg_missing_app_is_invalid_and_unmounts(self):
        self._stage_dmg()
        empty_mount = os.path.join(self.tmp.name, "empty-mount")
        os.makedirs(empty_mount, exist_ok=True)
        with mock.patch.object(
            updater,
            "_hdiutil",
            self._fake_hdiutil(mount=empty_mount),
        ), mock.patch("sys.platform", "darwin"):
            result = updater.apply_staged_update(self.install)
        self.assertEqual(result, "invalid")
        self.assertIn(b"Belay 0.20.0", self._installed_version())
        self.assertFalse(os.path.exists(self.install + ".new.dmg"))
        verbs = [c[0] for c in self.hdiutil_calls]
        self.assertEqual(verbs, ["attach", "detach"])

    def test_dmg_hash_mismatch_never_mounts(self):
        staged = self._stage_dmg()
        with open(staged, "wb") as f:
            f.write(b"tampered-dmg-bytes")
        with mock.patch.object(
            updater, "_hdiutil", self._fake_hdiutil()
        ), mock.patch("sys.platform", "darwin"):
            result = updater.apply_staged_update(self.install)
        self.assertEqual(result, "invalid")
        self.assertEqual(self.hdiutil_calls, [])
        self.assertIn(b"Belay 0.20.0", self._installed_version())

    def test_dmg_copy_failure_rolls_back(self):
        self._stage_dmg()
        import shutil

        real_copytree = shutil.copytree

        def flaky_copytree(src, dst, *args, **kwargs):
            # Fail only the top-level new-app copy: copytree recurses
            # into subdirs, so a call counter would also catch the
            # backup's own recursion.
            if os.path.abspath(src) == os.path.abspath(self.new_app):
                raise OSError("disk full")
            return real_copytree(src, dst, *args, **kwargs)

        with mock.patch.object(
            updater, "_hdiutil", self._fake_hdiutil()
        ), mock.patch("sys.platform", "darwin"), mock.patch(
            "shutil.copytree", side_effect=flaky_copytree
        ):
            result = updater.apply_staged_update(self.install)
        self.assertEqual(result, "rolled-back")
        self.assertIn(b"Belay 0.20.0", self._installed_version())
        verbs = [c[0] for c in self.hdiutil_calls]
        self.assertEqual(verbs, ["attach", "detach"])

    def test_dmg_detach_failure_still_updated(self):
        self._stage_dmg()
        with mock.patch.object(
            updater, "_hdiutil", self._fake_hdiutil(detach_ok=False)
        ), mock.patch("sys.platform", "darwin"):
            result = updater.apply_staged_update(self.install)
        # The copy succeeded; a stuck mount is untidy, not a broken
        # install, and the user can eject the dmg in Finder.
        self.assertEqual(result, "updated")
        self.assertIn(b"Belay 0.21.0", self._installed_version())

    def test_update_picks_dmg_on_macos(self):
        asset_bytes = b"fake-dmg-bytes"
        digest = hashlib.sha256(asset_bytes).hexdigest()
        sums = "%s  Belay-macos.dmg\n" % digest
        assets = [
            {"name": "belay.exe", "browser_download_url": "https://example.invalid/belay.exe"},
            {"name": "Belay-macos.dmg", "browser_download_url": "https://example.invalid/Belay-macos.dmg"},
            {"name": "belay-linux", "browser_download_url": "https://example.invalid/belay-linux"},
            {"name": "SHA256SUMS", "browser_download_url": "https://example.invalid/SHA256SUMS"},
        ]

        def fake(request, timeout=None):
            url = request.full_url if hasattr(request, "full_url") else str(request)
            if "releases/latest" in url:
                return FakeResponse(_release("v0.21.0", assets=assets))
            if "SHA256SUMS" in url:
                return FakeResponse(sums)
            return FakeResponse(asset_bytes)

        with mock.patch("sys.platform", "darwin"):
            report = updater.update(
                install_path=self.install, urlopen=fake
            )
        self.assertEqual(report["status"], "staged")
        self.assertTrue(report["staged"].endswith(".new.dmg"))
        self.assertTrue(os.path.exists(report["staged"]))

    def test_update_rejects_zip_only_release_on_macos(self):
        # A .zip can never pass the --version check, so it must not
        # be staged as an executable on darwin.
        assets = [
            {"name": "Belay-macos.zip", "browser_download_url": "https://example.invalid/Belay-macos.zip"},
            {"name": "SHA256SUMS", "browser_download_url": "https://example.invalid/SHA256SUMS"},
        ]

        def fake(request, timeout=None):
            url = request.full_url if hasattr(request, "full_url") else str(request)
            if "releases/latest" in url:
                return FakeResponse(_release("v0.21.0", assets=assets))
            return FakeResponse(b"")

        with mock.patch("sys.platform", "darwin"):
            report = updater.update(
                install_path=self.install, urlopen=fake
            )
        self.assertEqual(report["status"], "no-asset")

    def test_app_dir_for_executable(self):
        self.assertEqual(
            updater._app_dir_for_executable(
                "/Applications/Belay.app/Contents/MacOS/belay"
            ),
            "/Applications/Belay.app",
        )
        self.assertEqual(
            updater._app_dir_for_executable(
                "/tmp/foo/Belay.app/Contents/MacOS/belay"
            ),
            "/tmp/foo/Belay.app",
        )
        self.assertEqual(
            updater._app_dir_for_executable("/usr/local/bin/belay"),
            "/Applications/Belay.app",
        )

    def test_non_darwin_ignores_staged_dmg(self):
        # A stray .new.dmg on Linux must not break the executable flow.
        script = os.path.join(self.tmp.name, "new-belay")
        with open(script, "w", encoding="utf-8") as f:
            f.write('#!/bin/sh\necho "Belay 0.21.0"\n')
        os.chmod(script, 0o755)
        updater.stage_update(script, self.install)
        with open(self.install + ".new.dmg", "wb") as f:
            f.write(b"stray-dmg")
        with mock.patch.object(
            updater, "_hdiutil", self._fake_hdiutil()
        ):
            result = updater.apply_staged_update(self.install)
        self.assertEqual(result, "updated")
        self.assertIn(b"Belay 0.21.0", self._installed_version())
        self.assertTrue(os.path.exists(self.install + ".new.dmg"))
        self.assertEqual(self.hdiutil_calls, [])


if __name__ == "__main__":
    unittest.main()
