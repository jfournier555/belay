"""OS keychain secrets: credentials live in the OS keychain, not in a
plaintext .env file.

macOS Keychain, Windows Credential Manager, and the Linux Secret
Service are all reached through the `keyring` package, which picks
the platform backend at runtime. Plaintext environment secrets
(the .env file) are NOT a silent fallback: an environment value is
read only when the user explicitly opts in with
BELAY_ALLOW_ENV_SECRETS=1, and even then with a warning on stderr.
Without that opt-in, a secret that exists only in the environment
is refused (None) with a warning naming the migration command and
the opt-in, so a stray plaintext credential is never quietly used.
When no keychain backend is available (a headless Linux box
without Secret Service, a CI runner), writes are refused with a
clear error. Nothing in the harness blocks on the keychain.

The service name is the Belay app name, so a credential Belay
stored shows up under one service in the user's keychain UI.
"""

from __future__ import annotations

import os
import sys

from .paths import APP_NAME

SERVICE = APP_NAME

# Explicit opt-in for plaintext environment/.env secrets. Only the
# exact value "1" enables it; anything else (unset included) keeps
# the gate closed.
ENV_SECRETS_OPT_IN = "BELAY_ALLOW_ENV_SECRETS"

# Every credential the harness reads from the environment. The
# migration command moves exactly these, and nothing else, out of
# the .env file.
SECRET_KEYS = (
    "SALESFORCE_ACCESS_TOKEN",
    "SLACK_BOT_TOKEN",
    "GONG_ACCESS_TOKEN",
    "HUBSPOT_ACCESS_TOKEN",
    "GMAIL_CLIENT_ID",
    "GMAIL_CLIENT_SECRET",
    "GMAIL_REFRESH_TOKEN",
    "GCAL_CLIENT_ID",
    "GCAL_CLIENT_SECRET",
    "GCAL_REFRESH_TOKEN",
    "ZOOM_ACCOUNT_ID",
    "ZOOM_CLIENT_ID",
    "ZOOM_CLIENT_SECRET",
    "ZENDESK_API_TOKEN",
    "LINEAR_API_KEY",
    "HARNESS_LLM_API_KEY",
)


class KeychainUnavailable(Exception):
    """No usable keychain backend on this machine."""


# Keys read from the environment (the opted-in .env fallback)
# during this process, and keys refused because they exist only in
# the environment without the opt-in. Config prints one summary
# warning from these sets after loading, instead of one line per
# key per run.
fallback_keys: set[str] = set()
blocked_keys: set[str] = set()


def env_secrets_allowed() -> bool:
    """True only when plaintext environment secrets were explicitly
    opted into with BELAY_ALLOW_ENV_SECRETS=1."""
    return os.environ.get(ENV_SECRETS_OPT_IN) == "1"


def warn_env_fallback() -> None:
    """One summary warning for every secret that came from the
    environment instead of the keychain this run, and for every
    secret refused because it exists only in the environment
    without the opt-in. Silent when the keychain served
    everything, or when nothing was read."""
    if fallback_keys:
        print(
            "Warning: %d secret(s) read from plaintext environment "
            "(.env) under %s=1, not the keychain (%s). Run `belay "
            "secrets migrate` to move them and drop the opt-in."
            % (
                len(fallback_keys),
                ENV_SECRETS_OPT_IN,
                ", ".join(sorted(fallback_keys)),
            ),
            file=sys.stderr,
        )
    if blocked_keys:
        print(
            "Warning: %d secret(s) exist only in the plaintext "
            "environment (.env) and were NOT used (%s). Run `belay "
            "secrets migrate` to move them into the OS keychain, or "
            "set %s=1 to explicitly opt in to plaintext environment "
            "secrets."
            % (
                len(blocked_keys),
                ", ".join(sorted(blocked_keys)),
                ENV_SECRETS_OPT_IN,
            ),
            file=sys.stderr,
        )


def _keyring():
    """The keyring module, or None when it is not installed."""
    try:
        import keyring  # noqa: PLC0415 - optional dependency
    except ImportError:
        return None
    return keyring


def keychain_available() -> bool:
    """True when a real keychain backend is present. A backend that
    raises on every call counts as unavailable."""
    kr = _keyring()
    if kr is None:
        return False
    try:
        backend = kr.get_keyring()
    except Exception:  # noqa: BLE001 - any backend failure means unavailable
        return False
    # keyring.backends.fail.Keyring is the always-fails placeholder:
    # its module path says so, and it raises on every operation.
    where = type(backend).__module__ + "." + type(backend).__name__
    return "fail" not in where.lower()


def get_secret(name: str, warn: bool = True) -> str | None:
    """Read a secret: keychain first, environment only on opt-in.

    The environment (.env) is plaintext, so it is not a silent
    fallback: its value is returned only when
    BELAY_ALLOW_ENV_SECRETS=1 is set explicitly. Without the
    opt-in, a non-empty environment value is refused (None) and
    recorded in `blocked_keys`; with it, the read is recorded in
    `fallback_keys`. Either way Config prints one summary warning
    per run (see warn_env_fallback); the `warn` flag is for
    callers that want the per-read line instead. An empty
    environment value is no secret at all and stays silent."""
    kr = _keyring()
    if kr is not None and keychain_available():
        try:
            value = kr.get_password(SERVICE, name)
        except Exception:  # noqa: BLE001 - a broken backend falls through
            value = None
        if value is not None:
            return value
    value = os.environ.get(name)
    if not value:
        return value
    if not env_secrets_allowed():
        blocked_keys.add(name)
        if warn:
            print(
                "Warning: %s exists only in the plaintext "
                "environment (.env) and was NOT used. Run `belay "
                "secrets migrate` to move it into the OS keychain, "
                "or set %s=1 to explicitly opt in to plaintext "
                "environment secrets." % (name, ENV_SECRETS_OPT_IN),
                file=sys.stderr,
            )
        return None
    fallback_keys.add(name)
    if warn:
        print(
            "Warning: %s read from plaintext environment (.env) "
            "under %s=1, not the keychain. Run `belay secrets "
            "migrate` to move it and drop the opt-in."
            % (name, ENV_SECRETS_OPT_IN),
            file=sys.stderr,
        )
    return value


def set_secret(name: str, value: str) -> None:
    """Store a secret in the OS keychain. Raises KeychainUnavailable
    when there is no usable backend; the caller decides what to do."""
    kr = _keyring()
    if kr is None or not keychain_available():
        raise KeychainUnavailable(
            "No OS keychain is available on this machine; the secret "
            "was not stored. Enable an OS keychain (macOS Keychain, "
            "Windows Credential Manager, or a Linux Secret Service) "
            "and retry, or explicitly opt in to plaintext "
            "environment secrets with %s=1 (not recommended: the "
            "credential then sits in a plaintext .env file)."
            % ENV_SECRETS_OPT_IN
        )
    kr.set_password(SERVICE, name, value)


def delete_secret(name: str) -> bool:
    """Delete a secret from the keychain. Returns True when a value
    was stored and removed, False when there was nothing stored.
    Raises KeychainUnavailable when there is no usable backend."""
    kr = _keyring()
    if kr is None or not keychain_available():
        raise KeychainUnavailable("No OS keychain is available on this machine.")
    try:
        kr.delete_password(SERVICE, name)
    except Exception:  # noqa: BLE001 - keyring raises when missing
        return False
    return True


def migrate_env_file(env_path: str) -> dict:
    """Move the secrets in a .env file into the keychain.

    Reads KEY=VALUE lines, stores each key in SECRET_KEYS in the
    keychain, and rewrites the file with those lines removed (other
    lines are kept verbatim, comments included). Returns a report:
    {"migrated": [...], "missing": [...]}. Raises
    KeychainUnavailable when there is no usable backend, so nothing
    is moved and the file is untouched."""
    if not keychain_available():
        raise KeychainUnavailable(
            "No OS keychain is available on this machine; nothing was "
            "migrated and the .env file is untouched."
        )
    if not os.path.exists(env_path):
        return {"migrated": [], "missing": list(SECRET_KEYS)}
    with open(env_path, "r", encoding="utf-8") as f:
        lines = f.readlines()
    migrated: list[str] = []
    kept: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            kept.append(line)
            continue
        key, _, value = stripped.partition("=")
        key = key.strip()
        if key in SECRET_KEYS:
            set_secret(key, value.strip().strip('"').strip("'"))
            migrated.append(key)
        else:
            kept.append(line)
    with open(env_path, "w", encoding="utf-8") as f:
        f.writelines(kept)
    # The rewritten file may still hold non-migrated values:
    # owner-only permissions, best effort (a no-op where the
    # platform has no POSIX modes).
    try:
        os.chmod(env_path, 0o600)
    except OSError:
        pass
    return {
        "migrated": migrated,
        "missing": [k for k in SECRET_KEYS if k not in migrated],
    }
