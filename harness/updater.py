"""Self-updater: check GitHub releases, download, verify, replace.

Once a day at most, Belay asks GitHub for the latest release of
jfournier555/belay and compares its publish date with the running
version. A newer release shows a banner in the CLI and the
dashboard; `belay update` downloads the release asset, verifies
its SHA256 against the release's SHA256SUMS (required: a release
without one, or an asset the listing does not name, is refused,
never staged unverified), stages the replace next to the running
install, and rolls back when the new version fails to start.

Signing is BLOCKED, not done: the binaries are unsigned because
code signing needs an Apple Developer account (macOS notarization)
and a Windows code-signing certificate, neither of which is
available. SHA256SUMS therefore proves integrity against the
listing published with the release (corruption, a swapped asset),
not publisher authenticity the way a signature would. Do not fake
a signature check here; revisit when certificates exist.

The replace is staged, never in place: the running binary is
untouchable while it runs (Windows locks it outright), so the new
file lands as `<name>.new` beside it and the swap happens on the
next launch, when main() in harness/run.py sees the staged file
and swaps it in. A failed start after the swap restores the backup.

macOS is different: the release asset is a .dmg, and a disk image
can never pass a --version start check, so it is staged as
`<name>.new.dmg` instead and the launch-time swap mounts it with
hdiutil, copies the new Belay.app over the installed one, and
unmounts. A failed step restores the previous .app from its
backup; the dmg is always unmounted.
"""

from __future__ import annotations

import hashlib
import hmac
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

    Fails CLOSED in every unverifiable case: a missing listing
    (None), an empty/whitespace listing, a listing that does not
    name the asset, and a hash mismatch all return False. Only a
    listing that names the asset (by basename, since the listing
    carries bare filenames) with a matching hash returns True.
    There is no unverified-install path."""
    if not sha256sums or not sha256sums.strip():
        return False
    name = os.path.basename(path)
    for line in sha256sums.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[1].lstrip("*") == name:
            return hmac.compare_digest(
                parts[0].lower(), _sha256_file(path)
            )
    return False


def stage_update(asset_path: str, install_path: str) -> str:
    """Stage a downloaded asset next to the install and keep a
    backup of the current install. An executable stages as
    `<name>.new` with a backup of the current binary as
    `<name>.bak`; a macOS .dmg stages as `<name>.new.dmg` (the
    whole .app is backed up at swap time, not here). Returns the
    staged path. The swap itself happens on the next launch (see
    apply_staged_update): the running binary is never replaced
    while it runs. A `<name>.new.sha256` sidecar records the staged
    file's hash, so the launch-time check can verify the staged
    bytes are the ones that were downloaded."""
    is_dmg = asset_path.lower().endswith(".dmg")
    staged = install_path + (".new.dmg" if is_dmg else ".new")
    shutil.copy2(asset_path, staged)
    if not is_dmg:
        backup = install_path + ".bak"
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
    check and is authoritative when present (a malformed sidecar
    fails); without it, the hash must appear in the release
    SHA256SUMS saved in the data dir. With neither, verification
    is impossible and this fails CLOSED: the staged file is
    discarded and the user re-runs `belay update`."""
    try:
        if not os.path.isfile(staged) or os.path.getsize(staged) == 0:
            return False
    except OSError:
        return False
    digest = _sha256_file(staged)
    sidecar = staged + ".sha256"
    if os.path.exists(sidecar):
        try:
            with open(sidecar, "r", encoding="utf-8") as f:
                recorded = f.read().strip().split()[0].lower()
        except (OSError, IndexError):
            return False
        return hmac.compare_digest(recorded, digest)
    sums_path = os.path.join(data_dir(), "SHA256SUMS")
    try:
        with open(sums_path, "r", encoding="utf-8") as f:
            listed = {
                line.split()[0].lower()
                for line in f
                if line.split()
            }
    except OSError:
        return False
    if not listed:
        return False
    return digest in listed


def _discard_staged(staged: str) -> None:
    """Remove a staged file and its sidecar, best effort. A corrupt
    staged file is discarded so it does not block future updates."""
    for path in (staged, staged + ".sha256"):
        try:
            os.unlink(path)
        except OSError:
            pass


def _version_check(binary: str) -> bool:
    """True when a binary starts and answers --version with exit 0.
    Any failure to run it counts as a failed check."""
    try:
        import subprocess  # noqa: PLC0415 - only needed at swap time

        result = subprocess.run(
            [binary, "--version"],
            capture_output=True,
            timeout=30,
        )
        return result.returncode == 0
    except Exception:  # noqa: BLE001 - any start failure is a bad binary
        return False


def _app_dir_for_executable(executable: str) -> str:
    """The .app bundle holding a frozen binary, or the default
    install location when it cannot be determined. Walks up from
    the binary looking for a *.app dir; a Belay.app install is
    Belay.app/Contents/MacOS/belay, three levels up. Never a user
    home path: the fallback is /Applications/Belay.app."""
    current = os.path.abspath(executable)
    for _ in range(4):
        parent = os.path.dirname(current)
        if parent == current:
            break
        if parent.endswith(".app"):
            return parent
        current = parent
    return "/Applications/Belay.app"


def _hdiutil(args: list[str], timeout: float = 60):
    """Run hdiutil. A tiny wrapper so tests can patch it without
    touching subprocess."""
    import subprocess  # noqa: PLC0415 - only needed for dmg updates

    return subprocess.run(
        ["hdiutil"] + args, capture_output=True, timeout=timeout
    )


def _attach_dmg(dmg_path: str) -> str | None:
    """Mount a .dmg read-only and return its mount point, or None
    when the mount failed. `hdiutil attach -plist` reports the
    mount point as structured output, so no text parsing."""
    try:
        result = _hdiutil(
            ["attach", dmg_path, "-nobrowse", "-readonly", "-plist"],
            timeout=60,
        )
    except Exception:  # noqa: BLE001 - a failed mount is a deferred update
        return None
    if result.returncode != 0:
        return None
    stdout = result.stdout
    if isinstance(stdout, str):
        stdout = stdout.encode("utf-8")
    try:
        import plistlib  # noqa: PLC0415 - only needed for dmg updates

        info = plistlib.loads(stdout)
    except Exception:  # noqa: BLE001 - unparsable output is no mount
        return None
    for entity in info.get("system-entities", []):
        mount = entity.get("mount-point")
        if mount:
            return mount
    return None


def _detach_dmg(mount_point: str) -> bool:
    """Unmount a mount point, forcing it when a plain detach
    fails. True when it came off."""
    for args in (["detach", mount_point], ["detach", "-force", mount_point]):
        try:
            result = _hdiutil(args, timeout=60)
        except Exception:  # noqa: BLE001 - try the forced detach next
            continue
        if result.returncode == 0:
            return True
    return False


def _restore_app(backup: str, app_dir: str) -> bool:
    """Restore a backed-up .app over a failed new one. Best effort:
    removes any partial new .app, then copies the backup back.
    True when the backup is back in place."""
    try:
        if os.path.isdir(app_dir):
            shutil.rmtree(app_dir, ignore_errors=True)
        shutil.copytree(backup, app_dir)
        return True
    except OSError:
        return False


def _apply_staged_dmg(install_path: str) -> str:
    """Swap a staged `<name>.new.dmg` into place on macOS. Mounts
    the dmg, verifies the new Belay.app's binary answers --version,
    backs up the installed .app to `<app>.bak`, copies the new
    .app over it, unmounts, and discards the staged dmg. Returns
    "updated", "invalid" (bad staged file, bad new binary, or no
    Belay.app in the dmg; nothing was changed), "deferred" (the
    mount failed or the install could not be replaced; the staged
    dmg is left for a later launch), or "rolled-back" (the copy or
    the post-copy start check failed and the backup was restored).
    The dmg is always unmounted, even on failure. The running
    process keeps running from the old loaded binary; the new
    version takes effect on the next launch."""
    staged = install_path + ".new.dmg"
    if not _verify_staged(staged):
        _discard_staged(staged)
        return "invalid"
    # A new binary can migrate or drop the stores: back them up
    # first. Best effort only; a failed backup never blocks an update.
    try:
        from .backups import try_backup_now  # noqa: PLC0415 - lazy, avoids a cycle

        try_backup_now(data_dir())
    except Exception:  # noqa: BLE001 - the swap goes on regardless
        pass
    mount = _attach_dmg(staged)
    if mount is None:
        return "deferred"
    try:
        new_app = os.path.join(mount, "Belay.app")
        if not os.path.isdir(new_app):
            _discard_staged(staged)
            return "invalid"
        new_binary = os.path.join(
            new_app, "Contents", "MacOS", "belay"
        )
        if not _version_check(new_binary):
            _discard_staged(staged)
            return "invalid"
        app_dir = _app_dir_for_executable(install_path)
        backup = app_dir + ".bak"
        if os.path.isdir(app_dir) and not os.path.exists(backup):
            try:
                shutil.copytree(app_dir, backup)
            except OSError:
                return "deferred"
        try:
            if os.path.isdir(app_dir):
                shutil.rmtree(app_dir)
            shutil.copytree(new_app, app_dir)
        except OSError:
            if os.path.exists(backup):
                return (
                    "rolled-back"
                    if _restore_app(backup, app_dir)
                    else "deferred"
                )
            return "deferred"
        if not _version_check(
            os.path.join(app_dir, "Contents", "MacOS", "belay")
        ):
            return (
                "rolled-back"
                if _restore_app(backup, app_dir)
                else "deferred"
            )
        _discard_staged(staged)
        return "updated"
    finally:
        _detach_dmg(mount)


def apply_staged_update(install_path: str) -> str:
    """Swap a staged update into place. On macOS a staged
    `<name>.new.dmg` takes the dmg flow (see _apply_staged_dmg);
    otherwise a staged `<name>.new` executable is swapped in.
    Returns "updated" when a staged file was swapped in, "none"
    when there was nothing staged, "invalid" when the staged file
    failed verification (it is discarded), "deferred" when the swap
    could not happen because the install is locked (the staged file
    is left for a later launch), and "rolled-back" when the swap
    happened but the new file failed its start check and the backup
    was restored. The start check runs the new file with --version
    and requires exit 0. A backup of the current install is made
    first when none exists, so a failed swap never leaves the user
    with no working binary."""
    if sys.platform == "darwin" and os.path.exists(install_path + ".new.dmg"):
        return _apply_staged_dmg(install_path)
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
    if not _version_check(install_path):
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
    "verify-failed", or "no-asset". A "verify-failed" report also
    carries a `detail` saying why (no SHA256SUMS on the release,
    an empty listing, or a hash mismatch / unlisted asset): every
    one of those refuses the download, nothing is staged
    unverified. The staged file is swapped in on the next launch."""
    install_path = install_path or sys.executable
    release = fetch_latest_release(urlopen=urlopen)
    if release is None:
        return {"status": "no-release"}
    if not is_newer(release):
        return {"status": "up-to-date", "version": __version__}
    assets = release.get("assets") or []
    # Prefer the exact self-update asset per platform (the release
    # also ships installers: Belay-Setup-*.exe, .deb, .AppImage,
    # which are for humans, not for the staged swap).
    if sys.platform.startswith("win"):
        wanted = ("belay.exe",)
        suffixes = (".exe",)
    elif sys.platform == "darwin":
        wanted = ("belay-macos.dmg",)
        suffixes = (".dmg",)
    else:
        wanted = ("belay-linux",)
        suffixes = (".tar.gz", ".zip", ".appimage")
    asset = None
    for candidate in assets:
        if str(candidate.get("name", "")).lower() in wanted:
            asset = candidate
            break
    if asset is None:
        for candidate in assets:
            name = str(candidate.get("name", "")).lower()
            if name.endswith(suffixes) and "setup" not in name:
                asset = candidate
                break
    if asset is None:
        return {"status": "no-asset", "version": release.get("tag_name")}
    sha256sums = None
    sums_error = None
    for candidate in assets:
        if str(candidate.get("name", "")).lower() == "sha256sums":
            try:
                sums_path = download_asset(
                    candidate["browser_download_url"],
                    os.path.join(data_dir(), "SHA256SUMS"),
                    urlopen=urlopen,
                )
                with open(sums_path, "r", encoding="utf-8") as f:
                    sha256sums = f.read()
            except Exception as exc:  # noqa: BLE001 - fail closed below
                sums_error = exc
            break
    if sha256sums is None or not sha256sums.strip():
        if sums_error is not None:
            detail = (
                "the release SHA256SUMS could not be downloaded (%s); "
                "refusing to install an unverified download" % sums_error
            )
        elif sha256sums is None:
            detail = (
                "the release publishes no SHA256SUMS; refusing to "
                "install an unverified download"
            )
        else:
            detail = (
                "the release SHA256SUMS is empty; refusing to "
                "install an unverified download"
            )
        return {
            "status": "verify-failed",
            "version": release.get("tag_name"),
            "detail": detail,
        }
    dest = os.path.join(data_dir(), str(asset["name"]))
    download_asset(asset["browser_download_url"], dest, urlopen=urlopen)
    if not verify_asset(dest, sha256sums):
        os.unlink(dest)
        return {
            "status": "verify-failed",
            "version": release.get("tag_name"),
            "detail": (
                "the downloaded asset does not match the release "
                "SHA256SUMS (hash mismatch, or the asset is not "
                "listed); discarded, nothing was changed"
            ),
        }
    staged = stage_update(dest, install_path)
    return {
        "status": "staged",
        "version": release.get("tag_name"),
        "staged": staged,
    }
