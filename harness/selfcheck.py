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
not-verified on other platforms.

`belay doctor` (run_doctor below) is the explicit, read-only
diagnostic built on the same check shape: version, secrets
backend, store integrity, connector health, and Ollama/model
reachability. It writes nothing; its exit code reflects failures.

The self-check result is cached per process: the update check
hits the network, and the dashboard polls state every 30 seconds.
Tests use force=True or reset_self_check_cache(). Doctor is never
cached: it runs when the human asks.
"""

from __future__ import annotations

import json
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


# ---------------------------------------------------------------------------
# belay doctor: explicit read-only diagnostics.
# ---------------------------------------------------------------------------

# Store files doctor integrity-checks: (config attribute, label,
# expected top-level JSON type or "jsonl").
_DOCTOR_STORES = (
    ("approvals_file", "Approval queue", list),
    ("memory_file", "Account memory", dict),
    ("schedules_file", "Schedules", list),
    ("mcp_servers_file", "MCP servers", list),
    ("escalations_file", "Escalations", list),
    ("sweep_file", "Risk sweep", dict),
    ("audit_file", "Audit log", "jsonl"),
    ("usage_file", "Token ledger", "jsonl"),
)

# Connectors doctor reports: (name, Config method). The registry
# health snapshot keys connectors by tool-name prefix, which
# matches these names (gcal tools are gcal_*).
_DOCTOR_CONNECTORS = (
    ("salesforce", "salesforce_configured"),
    ("slack", "slack_configured"),
    ("gong", "gong_configured"),
    ("hubspot", "hubspot_configured"),
    ("gmail", "gmail_configured"),
    ("zoom", "zoom_configured"),
    ("zendesk", "zendesk_configured"),
    ("linear", "linear_configured"),
    ("gcal", "gcal_configured"),
    ("csv", "csv_configured"),
)


def _store_integrity(config) -> list[dict]:
    """Each store file: missing is not-verified (normal before
    first use), present-but-unparseable is fail, parseable with
    the expected shape is pass. Read-only: files are opened for
    reading only, never created or repaired."""
    checks = []
    for attr, label, expected in _DOCTOR_STORES:
        path = getattr(config, attr, None)
        name = "Store: %s" % label
        if not path or not os.path.exists(path):
            checks.append(
                _check(
                    name,
                    "not-verified",
                    "No file yet at %s (created on first use)." % path,
                )
            )
            continue
        try:
            with open(path, "r", encoding="utf-8") as f:
                raw = f.read()
        except OSError as exc:
            checks.append(
                _check(name, "fail", "Cannot read %s: %s" % (path, exc),
                       "Check permissions on the data directory.")
            )
            continue
        if expected == "jsonl":
            bad = 0
            lines = [line for line in raw.splitlines() if line.strip()]
            for line in lines:
                try:
                    json.loads(line)
                except json.JSONDecodeError:
                    bad += 1
            if bad:
                checks.append(
                    _check(
                        name, "fail",
                        "%s has %d corrupt line(s) of %d."
                        % (path, bad, len(lines)),
                        "Restore from a backup (`belay backup list`) "
                        "or inspect the file; doctor does not repair it.",
                    )
                )
            else:
                checks.append(
                    _check(name, "pass",
                           "%s parses (%d entries)." % (path, len(lines)))
                )
            continue
        try:
            data = json.loads(raw) if raw.strip() else expected()
        except json.JSONDecodeError as exc:
            checks.append(
                _check(
                    name, "fail",
                    "%s does not parse as JSON: %s" % (path, exc),
                    "Restore from a backup (`belay backup list`); "
                    "doctor does not repair stores.",
                )
            )
            continue
        if not isinstance(data, expected):
            checks.append(
                _check(
                    name, "fail",
                    "%s holds a %s, expected a %s."
                    % (path, type(data).__name__, expected.__name__),
                    "Restore from a backup (`belay backup list`).",
                )
            )
        else:
            checks.append(
                _check(name, "pass",
                       "%s parses (%d entries)." % (path, len(data)))
            )
    return checks


def _connector_health(config, registry) -> list[dict]:
    """One check per connector: configured or not, plus observed
    call health from the registry when one is supplied. A stale
    token or a failing connector is a failure; not configured is
    not-verified (stub data), never green."""
    observed = {}
    if registry is not None:
        try:
            for entry in registry.health_check():
                observed[entry["connector"]] = entry
        except Exception:
            observed = {}
    checks = []
    for name, method in _DOCTOR_CONNECTORS:
        label = "Connector: %s" % name
        if getattr(config, "stub_mode", False):
            checks.append(
                _check(label, "not-verified",
                       "Stub mode: sample data, no live connector.")
            )
            continue
        configured = False
        try:
            configured = bool(getattr(config, method)())
        except Exception:
            configured = False
        health = observed.get(name, {})
        status = health.get("status", "unknown")
        if status == "stale-token":
            checks.append(
                _check(
                    label, "fail",
                    "Stale or revoked token (last error: %s)."
                    % health.get("last_error", "auth"),
                    "Re-authenticate %s, then re-run `belay doctor`."
                    % name,
                )
            )
        elif status == "failing":
            checks.append(
                _check(
                    label, "fail",
                    "Last call failed (%s: %s), %d consecutive failure(s)."
                    % (
                        health.get("last_error_kind"),
                        health.get("last_error"),
                        health.get("consecutive_failures", 0),
                    ),
                    "Check the connector, then re-run `belay doctor`.",
                )
            )
        elif not configured:
            checks.append(
                _check(label, "not-verified",
                       "Not configured; drafts use stub data for it.")
            )
        elif status == "ok":
            checks.append(
                _check(label, "pass",
                       "Configured; last call succeeded.")
            )
        else:
            checks.append(
                _check(
                    label, "not-verified",
                    "Configured; no call observed this process, so "
                    "reachability is not verified.",
                )
            )
    return checks


def _ollama_check(config, models_probe=None) -> dict:
    """Ollama reachability and configured-model presence. Only
    probed when the configured LLM endpoint is Ollama; a hosted
    provider or stub mode reports not-verified instead of
    touching the network."""
    from harness.llm import is_ollama_base_url, ollama_models

    if getattr(config, "stub_mode", False):
        return _check(
            "Ollama / model", "not-verified",
            "Stub mode: no model is called.",
        )
    base_url = str(getattr(config, "llm_base_url", "") or "")
    if not is_ollama_base_url(base_url):
        return _check(
            "Ollama / model", "not-verified",
            "Hosted provider configured (%s); Ollama not required."
            % base_url,
        )
    api_base = base_url.rstrip("/")
    if api_base.endswith("/v1"):
        api_base = api_base[: -len("/v1")]
    probe = models_probe or ollama_models
    try:
        models = probe(api_base)
    except Exception as exc:  # noqa: BLE001 - report, never raise
        models = None
        detail = "Ollama probe raised: %s" % exc
    else:
        detail = "Ollama unreachable at %s." % api_base
    if models is None:
        return _check(
            "Ollama / model", "fail", detail,
            "Start Ollama, or configure a hosted provider in setup.",
        )
    model = str(getattr(config, "llm_model", "") or "")
    pulled = any(
        name == model or name == model + ":latest" for name in models
    )
    if model and not pulled:
        return _check(
            "Ollama / model", "fail",
            "Ollama is up at %s but model %r is not pulled (%d pulled)."
            % (api_base, model, len(models)),
            "Pull it: ollama pull %s" % model,
        )
    return _check(
        "Ollama / model", "pass",
        "Ollama up at %s; model %r pulled." % (api_base, model),
    )


def run_doctor(config, registry=None, models_probe=None) -> dict:
    """The `belay doctor` report: {version, checks, failures}.
    Read-only and never raises: a check that raises reports fail.
    `registry` supplies observed connector health; `models_probe`
    overrides the Ollama model-list probe (tests)."""
    from harness import __version__

    checks = [
        _check("Version", "pass", "Belay %s." % __version__),
    ]
    for name, fn in (
        ("Secrets backend", _secrets_backend),
        ("macOS update tooling", _dmg_tooling),
    ):
        try:
            checks.append(fn())
        except Exception as exc:  # noqa: BLE001
            checks.append(
                _check(name, "fail", "The check itself raised: %s" % exc)
            )
    try:
        checks.extend(_store_integrity(config))
    except Exception as exc:  # noqa: BLE001
        checks.append(
            _check("Store integrity", "fail",
                   "The check itself raised: %s" % exc)
        )
    try:
        checks.extend(_connector_health(config, registry))
    except Exception as exc:  # noqa: BLE001
        checks.append(
            _check("Connector health", "fail",
                   "The check itself raised: %s" % exc)
        )
    try:
        checks.append(_ollama_check(config, models_probe=models_probe))
    except Exception as exc:  # noqa: BLE001
        checks.append(
            _check("Ollama / model", "fail",
                   "The check itself raised: %s" % exc)
        )
    return {
        "version": __version__,
        "checks": checks,
        "failures": sum(1 for c in checks if c["status"] == "fail"),
    }
