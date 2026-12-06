"""First-launch self-check (v0.20.3): prove the machine works, loudly.

The pilot's first hour is decided here: a Mac whose Keychain or
updater path is broken must say so in plain language, not fail
silently and leave the user staring at an empty dashboard. The
probe runs on dashboard load (in the page state) and on the `setup`
command path, and it never blocks a launch: every check is
attempted, a check that raises reports fail, and a failure is a
banner, not an abort.

Honesty rule: a check the probe did not actually run reports
"not-verified" (neutral), never green. macOS-only checks report
not-verified on other platforms. The probe is NOT `belay doctor`:
no new CLI command, no new feature surface; it is a banner plus
the existing `belay secrets status` output.

The result is cached per process: the update check hits the
network, and the dashboard polls state every 30 seconds. Tests
use force=True or reset_self_check_cache().
"""

from __future__ import annotations

import os
import shutil
import sys

_CACHED: dict | None = None


def _check(name: str, status: str, detail: str, action: str | None = None) -> dict:
    """One check result. status is pass | fail | not-verified."""
    return {
        "name": name,
        "status": status,
        "detail": detail,
        "action": action,
    }


def _secrets_backend() -> dict:
    """The OS keychain, via the same path `belay secrets status`
    uses. On macOS a missing keychain is a failure: macOS always
    has one, so something is wrong. Elsewhere a missing keychain is
    not-verified, not a failure: secrets deliberately fall back to
    the .env file on headless Linux, and that is expected."""
    try:
        from harness.secrets import keychain_available

        available = keychain_available()
    except Exception as exc:  # noqa: BLE001 - the check itself failed
        return _check(
            "Secrets backend",
            "fail",
            "The keychain check itself failed: %s" % exc,
            "Run `belay secrets status` for the detail.",
        )
    if available:
        return _check("Secrets backend", "pass", "OS keychain available.")
    if sys.platform == "darwin":
        return _check(
            "Secrets backend",
            "fail",
            "No OS keychain backend on this Mac.",
            "Run `belay secrets status`, then check Keychain Access "
            "and that Belay may read the login keychain.",
        )
    return _check(
        "Secrets backend",
        "not-verified",
        "No OS keychain on this machine; secrets come from the .env "
        "file. Expected on headless Linux; not a failure.",
    )


def _updater_reachable() -> dict:
    """The update check, for real: one fetch of the GitHub release
    feed. A failed fetch is a failure, said plainly; a passed fetch
    means the updater can do its job."""
    try:
        from harness.updater import fetch_latest_release

        release = fetch_latest_release()
    except Exception as exc:  # noqa: BLE001 - the check itself failed
        return _check(
            "Update check",
            "fail",
            "The update check raised: %s" % exc,
            "Check network access to github.com.",
        )
    if release is not None:
        return _check(
            "Update check", "pass", "Reached the GitHub release feed."
        )
    return _check(
        "Update check",
        "fail",
        "Could not reach the GitHub release feed.",
        "Check network access to github.com; update checks will be "
        "skipped until it works.",
    )


def _stores_writable(config) -> dict:
    """The stores directory takes a real write: a probe file is
    written and removed. A read-only data dir fails loud here
    instead of failing on the first draft."""
    directory = os.path.dirname(os.path.abspath(config.approvals_file))
    probe = os.path.join(directory, ".belay-selfcheck")
    try:
        os.makedirs(directory, exist_ok=True)
        with open(probe, "w", encoding="utf-8") as f:
            f.write("ok")
        os.unlink(probe)
    except OSError as exc:
        return _check(
            "Stores writable",
            "fail",
            "Cannot write to %s: %s" % (directory, exc),
            "Check the permissions on the data directory.",
        )
    return _check(
        "Stores writable", "pass", "Can write to %s." % directory
    )


def _dmg_tooling() -> dict:
    """macOS update tooling: the updater mounts DMGs with hdiutil.
    macOS-only, so any other platform reports not-verified, never
    green and never red for a check that did not run."""
    if sys.platform != "darwin":
        return _check(
            "macOS update tooling",
            "not-verified",
            "macOS-only check; not run on this platform.",
        )
    if shutil.which("hdiutil"):
        return _check(
            "macOS update tooling",
            "pass",
            "hdiutil available for DMG updates.",
        )
    return _check(
        "macOS update tooling",
        "fail",
        "hdiutil not found; macOS updates need it.",
        "Restore hdiutil (part of macOS) or install updates manually "
        "from the release page.",
    )


_CHECKS = (
    ("Secrets backend", _secrets_backend),
    ("Update check", _updater_reachable),
    ("Stores writable", _stores_writable),
    ("macOS update tooling", _dmg_tooling),
)


def run_self_check(config, force: bool = False) -> dict:
    """Run the checks once per process and return the report:
    {"checks": [...], "failures": n}. A check that raises reports
    fail; nothing here ever raises, so a launch can never die in
    the probe."""
    global _CACHED
    if _CACHED is not None and not force:
        return _CACHED
    checks = []
    for name, fn in _CHECKS:
        try:
            if fn is _stores_writable:
                checks.append(fn(config))
            else:
                checks.append(fn())
        except Exception as exc:  # noqa: BLE001 - a check must not kill launch
            checks.append(
                _check(
                    name,
                    "fail",
                    "The check itself raised: %s" % exc,
                    "Re-run `belay setup` and report the message.",
                )
            )
    result = {
        "checks": checks,
        "failures": sum(1 for c in checks if c["status"] == "fail"),
    }
    _CACHED = result
    return result


def reset_self_check_cache() -> None:
    """Clear the per-process cache. Tests only."""
    global _CACHED
    _CACHED = None
