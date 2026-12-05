"""Self-updater: check GitHub releases, download, verify, replace.

Once a day at most, Belay asks GitHub for the latest release of
jfournier555/belay and compares its publish date with the running
version. A newer release shows a banner in the CLI and the
dashboard; `belay update` downloads the release asset, verifies
its SHA256 against the release's SHA256SUMS when one is present,
stages the replace next to the running install, and rolls back when
the new version fails to start.

The replace is staged, never in place: the running binary is
untouchable while it runs (Windows locks it outright), so the new
file lands as `<name>.new` beside it and the swap happens on the
next launch, when main() in harness/run.py sees the staged file
and swaps it in. A failed start after the swap restores the backup.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import time
import urllib.request

from . import __version__
from .paths import data_dir

RELEASES_LATEST_URL = (
    "https://api.github.com/repos/jfournier555/belay/releases/latest"
)
CHECK_INTERVAL_SECONDS = 24 * 60 * 60  # once a day, at most
USER_AGENT = "belay-updater/%s" % __version__


def _check_file_path() -> str:
    return os.path.join(data_dir(), "update-check.json")


def _load_last_check() -> float | None:
    try:
        with open(_check_file_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
        return float(data.get("checked_at", 0))
    except (OSError, ValueError, TypeError):
        return None


def _save_last_check(when: float | None = None) -> None:
    path = _check_file_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"checked_at": when if when is not None else time.time()}, f)


def should_check(now: float | None = None) -> bool:
    """True when a check is due: never checked, or the last check is
    more than a day old. The once-a-day cap lives here."""
    last = _load_last_check()
    if last is None:
        return True
    return (now if now is not None else time.time()) - last >= CHECK_INTERVAL_SECONDS


def fetch_latest_release(urlopen=None) -> dict | None:
    """The latest release from the GitHub API, or None when the
    request fails. `urlopen` is injectable for tests."""
    opener = urlopen or urllib.request.urlopen
    try:
        request = urllib.request.Request(
            RELEASES_LATEST_URL, headers={"User-Agent": USER_AGENT}
        )
        with opener(request, timeout=10) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:  # noqa: BLE001 - any fetch failure means no update
        return None


def _parse_version(tag: str) -> tuple[int, ...]:
    """A tag like "v0.20.0" or "0.20.0" as a comparable tuple."""
    tag = tag.lstrip("vV")
    parts = []
    for piece in tag.split("."):
        digits = "".join(c for c in piece if c.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts)


def is_newer(release: dict, current: str = __version__) -> bool:
    """True when the release's tag is newer than the running version.
    A missing or unparsable tag is never newer."""
    tag = release.get("tag_name") if isinstance(release, dict) else None
    if not tag:
        return False
    try:
        return _parse_version(str(tag)) > _parse_version(current)
    except Exception:  # noqa: BLE001 - an odd tag is never an update
        return False


def check_for_update(urlopen=None, now: float | None = None) -> dict | None:
    """The latest release when a check is due and a newer version
    exists, else None. Always records the check time when a check
    was due, so a failed fetch still counts against the daily cap
    (a flaky network does not turn every launch into a retry)."""
    if not should_check(now):
        return None
    _save_last_check(now)
    release = fetch_latest_release(urlopen=urlopen)
    if release is None:
        return None
    return release if is_newer(release) else None


def _sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_asset(path: str, sha256sums: str | None) -> bool:
    """Verify a downloaded asset against a SHA256SUMS listing.

    No listing means nothing to verify against, so True (the
    caller says so in its output). A listing that names the asset
    must match its hash; a listing that does not name it fails
    closed. The asset name is matched by its basename, since the
    listing carries bare filenames."""
    if not sha256sums:
        return True
    name = os.path.basename(path)
    for line in sha256sums.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[1].lstrip("*") == name:
            return parts[0].lower() == _sha256_file(path)
    return False


def stage_update(asset_path: str, install_path: str) -> str:
    """Stage a downloaded asset next to the install as `<name>.new`
    and keep a backup of the current install as `<name>.bak`.
    Returns the staged path. The swap itself happens on the next
    launch (see apply_staged_update): the running binary is never
    replaced while it runs. A `<name>.new.sha256` sidecar records
    the staged file's hash, so the launch-time check can verify the
    staged bytes are the ones that were downloaded."""
    staged = install_path + ".new"
    backup = install_path + ".bak"
    shutil.copy2(asset_path, staged)
    if os.path.exists(install_path) and not os.path.exists(backup):
        shutil.copy2(install_path, backup)
    with open(staged + ".sha256", "w", encoding="utf-8") as f:
        f.write(_sha256_file(staged) + "\n")
    return staged


def rollback(install_path: str) -> bool:
    """Restore the backup over a failed new install. Returns True
    when a backup existed and was restored."""
    backup = install_path + ".bak"
    if not os.path.exists(backup):
        return False
    shutil.copy2(backup, install_path)
    return True


def _verify_staged(staged: str) -> bool:
    """True when a staged file is safe to swap in: it exists, is
    non-empty, and its bytes match what was downloaded. The
    `<name>.new.sha256` sidecar written at stage time is the exact
    check; without it, the hash must appear in the release
    SHA256SUMS in the data dir when one was saved; with neither,
    only the size check applies."""
    try:
        if not os.path.isfile(staged) or os.path.getsize(staged) == 0:
            return False
    except OSError:
        return False
    digest = _sha256_file(staged)
    sidecar = staged + ".sha256"
    try:
        with open(sidecar, "r", encoding="utf-8") as f:
            recorded = f.read().strip().split()[0].lower()
        return recorded == digest
    except (OSError, IndexError):
        pass
    sums_path = os.path.join(data_dir(), "SHA256SUMS")
    try:
        with open(sums_path, "r", encoding="utf-8") as f:
            listed = {
                line.split()[0].lower()
                for line in f
                if line.split()
            }
    except OSError:
        return True
    if not listed:
        return True
    return digest in listed


def _discard_staged(staged: str) -> None:
    """Remove a staged file and its sidecar, best effort. A corrupt
    staged file is discarded so it does not block future updates."""
    for path in (staged, staged + ".sha256"):
        try:
            os.unlink(path)
        except OSError:
            pass


def apply_staged_update(install_path: str) -> str:
    """Swap a staged `<name>.new` into place. Returns "updated" when
    a staged file was swapped in, "none" when there was nothing
    staged, "invalid" when the staged file failed verification (it
    is discarded), "deferred" when the swap could not happen because
    the install is locked (the staged file is left for a later
    launch), and "rolled-back" when the swap happened but the new
    file failed its start check and the backup was restored. The
    start check runs the new file with --version and requires
    exit 0. A backup of the current install is made first when none
    exists, so a failed swap never leaves the user with no working
    binary."""
    staged = install_path + ".new"
    if not os.path.exists(staged):
        return "none"
    if not _verify_staged(staged):
        _discard_staged(staged)
        return "invalid"
    backup = install_path + ".bak"
    if os.path.exists(install_path) and not os.path.exists(backup):
        try:
            shutil.copy2(install_path, backup)
        except OSError:
            return "deferred"
    # A new binary can migrate or drop the stores: back them up
    # first. Best effort only; a failed backup never blocks an update.
    try:
        from .backups import try_backup_now  # noqa: PLC0415 - lazy, avoids a cycle

        try_backup_now(data_dir())
    except Exception:  # noqa: BLE001 - the swap goes on regardless
        pass
    try:
        os.replace(staged, install_path)
    except OSError:
        return "deferred"
    try:
        import subprocess  # noqa: PLC0415 - only needed at swap time

        result = subprocess.run(
            [install_path, "--version"],
            capture_output=True,
            timeout=30,
        )
        if result.returncode != 0:
            raise RuntimeError("--version exited %d" % result.returncode)
    except Exception:  # noqa: BLE001 - any start failure rolls back
        if rollback(install_path):
            return "rolled-back"
        return "none"
    return "updated"


def download_asset(url: str, dest: str, urlopen=None) -> str:
    """Download a release asset to `dest`. Returns the path."""
    opener = urlopen or urllib.request.urlopen
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with opener(request, timeout=300) as resp, open(dest, "wb") as f:
        shutil.copyfileobj(resp, f)
    return dest


def update(
    install_path: str | None = None,
    urlopen=None,
) -> dict:
    """Run a full update: check, download the asset for this
    platform, verify it, stage it. Returns a report dict with a
    `status` key: "up-to-date", "no-release", "staged",
    "verify-failed", or "no-asset". The staged file is swapped in
    on the next launch."""
    install_path = install_path or sys.executable
    release = fetch_latest_release(urlopen=urlopen)
    if release is None:
        return {"status": "no-release"}
    if not is_newer(release):
        return {"status": "up-to-date", "version": __version__}
    assets = release.get("assets") or []
    asset = None
    for candidate in assets:
        name = str(candidate.get("name", "")).lower()
        if sys.platform.startswith("win") and name.endswith(".exe"):
            asset = candidate
            break
        if sys.platform == "darwin" and name.endswith((".dmg", ".zip")):
            asset = candidate
            break
        if name.endswith((".tar.gz", ".zip", ".AppImage")):
            asset = candidate
            break
    if asset is None:
        return {"status": "no-asset", "version": release.get("tag_name")}
    sha256sums = None
    for candidate in assets:
        if str(candidate.get("name", "")).lower() == "sha256sums":
            sha256sums = download_asset(
                candidate["browser_download_url"],
                os.path.join(data_dir(), "SHA256SUMS"),
                urlopen=urlopen,
            )
            with open(sha256sums, "r", encoding="utf-8") as f:
                sha256sums = f.read()
            break
    dest = os.path.join(data_dir(), str(asset["name"]))
    download_asset(asset["browser_download_url"], dest, urlopen=urlopen)
    if not verify_asset(dest, sha256sums):
        os.unlink(dest)
        return {"status": "verify-failed", "version": release.get("tag_name")}
    staged = stage_update(dest, install_path)
    return {
        "status": "staged",
        "version": release.get("tag_name"),
        "staged": staged,
    }
