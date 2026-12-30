"""Approval audit log: append-only record of human decisions.

Every approval decision (approved, edited, rejected) appends one
JSON line: when, who (surface and OS user), which draft, which
agent, which account. The log is the answer to "who approved
this, and when" after the queue item itself has been edited or
the queue cleared.

Boundaries:
- Append-only. Entries are never rewritten or deleted by Belay;
  the file only grows, one line per decision.
- Identifiers only. No draft text, no customer record bodies, no
  note text: the log carries the ids already in the queue, plus
  whether a note was attached.
- Local JSONL next to the other stores (audit.jsonl, moved by
  HARNESS_AUDIT_FILE), included in store backups like the JSON
  stores.
- Searchable from the CLI (`belay audit list|search`) and read
  back newest-first. A corrupt line is skipped, never fatal.
"""

from __future__ import annotations

import getpass
import json
import os
from datetime import datetime, timezone

DECISIONS = ("approved", "edited", "rejected")
# Export events share the log (v0.20.11 Phase B): a QBR PDF export
# is recorded with decision "qbr_exported", identifiers only, so
# "who exported which approved draft" has the same answer surface
# as "who approved it". record() still validates approval
# decisions only; record_export() is the export path.
EXPORT_DECISION = "qbr_exported"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _os_user() -> str:
    try:
        return getpass.getuser() or "unknown"
    except Exception:
        return os.environ.get("USER") or "unknown"


def _account_from_job(job: dict) -> str:
    """The account a queued job is about (same rules as memory)."""
    account = str((job or {}).get("account", "") or "").strip()
    if account:
        return account
    text = str((job or {}).get("text", "") or "").strip()
    idx = text.lower().rfind(" for ")
    if idx != -1:
        candidate = text[idx + 5:].strip().rstrip(".,!?")
        if candidate:
            return candidate
    return text


class AuditLog:
    """Append-only JSONL audit log for approval decisions."""

    def __init__(self, path: str = "audit.jsonl") -> None:
        self.path = path

    def record(
        self,
        decision: str,
        item,
        actor: str = "local",
    ) -> dict:
        """Append one decision entry for a queue item. `item` is
        duck-typed (id, agent, job, note). Returns the entry.
        Raises OSError when the append fails; the queue boundary
        decides whether that breaks the decision (it does not:
        same pattern as memory recording)."""
        if decision not in DECISIONS:
            raise ValueError("Unknown audit decision: %r" % decision)
        entry = {
            "timestamp": _now_iso(),
            "decision": decision,
            "actor": actor,
            "user": os.environ.get("BELAY_ACTOR") or _os_user(),
            "draft_id": getattr(item, "id", ""),
            "agent": getattr(item, "agent", ""),
            "account": _account_from_job(getattr(item, "job", {}) or {}),
            "has_note": bool(getattr(item, "note", None)),
        }
        directory = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(directory, exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return entry

    def record_export(self, item, actor: str = "dashboard") -> dict:
        """Append one QBR-export entry for an approved draft.

        Same identifier-only shape as a decision entry. Raises
        OSError when the append fails; the export path treats that
        as a failed export, never a silent unaudited one.
        """
        entry = {
            "timestamp": _now_iso(),
            "decision": EXPORT_DECISION,
            "actor": actor,
            "user": os.environ.get("BELAY_ACTOR") or _os_user(),
            "draft_id": getattr(item, "id", ""),
            "agent": getattr(item, "agent", ""),
            "account": _account_from_job(getattr(item, "job", {}) or {}),
            "has_note": bool(getattr(item, "note", None)),
        }
        directory = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(directory, exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return entry

    def entries(self) -> list[dict]:
        """All entries, oldest first. Missing file is empty;
        corrupt lines are skipped."""
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                lines = f.readlines()
        except OSError:
            return []
        entries = []
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(entry, dict):
                entries.append(entry)
        return entries

    def search(
        self,
        query: str | None = None,
        decision: str | None = None,
        agent: str | None = None,
        account: str | None = None,
        draft_id: str | None = None,
        limit: int = 50,
    ) -> list[dict]:
        """Matching entries, newest first. `query` matches any
        field value case-insensitively; the named filters match
        their field exactly (account case-insensitively)."""
        results = []
        for entry in reversed(self.entries()):
            if decision and entry.get("decision") != decision:
                continue
            if agent and entry.get("agent") != agent:
                continue
            if draft_id and entry.get("draft_id") != draft_id:
                continue
            if account and str(entry.get("account", "")).lower() != account.lower():
                continue
            if query:
                haystack = " ".join(
                    str(value) for value in entry.values()
                ).lower()
                if query.lower() not in haystack:
                    continue
            results.append(entry)
            if limit and len(results) >= limit:
                break
        return results
