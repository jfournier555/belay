"""Token ledger: one JSON line per LLM completion.

Each record says which agent ran, which model answered, which route
the call took (local Ollama, a cloud endpoint, or the stub), how many
tokens went in and out, and whether those counts were measured (the
provider reported usage) or estimated (the chars/4 heuristic, when
the provider reported nothing). The ledger records token counts and
call counts only: no rates are configured anywhere in Belay, so no
monetary figure is computed from these records.

The summary API is token_ledger_summary() (or UsageLogger.summary()):
totals, breakdowns by agent, by model, and by route, local vs cloud
call counts, and the measured vs estimated split. The `belay tokens`
CLI prints the same summary as a receipt; the dashboard ledger view
reads the same function, so the numbers agree everywhere.

Records written before the estimated/route_class fields existed read
back with defaults (estimated False, route_class derived from the
route field), so an old log file stays readable.
"""

from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import urlparse

from .paths import default_store_path

# Route classes: where the completion actually ran. Local means an
# Ollama endpoint (port 11434, the same rule llm.is_ollama_base_url
# uses); any other endpoint is cloud; the stub is its own class so
# demo and test runs never inflate either count.
LOCAL = "local"
CLOUD = "cloud"
STUB = "stub"
UNKNOWN = "unknown"
ROUTE_CLASSES = (LOCAL, CLOUD, STUB, UNKNOWN)

# One append lock per ledger file, shared across logger instances:
# squad spokes complete in parallel threads and must not interleave
# partial lines.
_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


def _lock_for(path: Path) -> threading.Lock:
    key = str(path)
    with _LOCKS_GUARD:
        lock = _LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _LOCKS[key] = lock
        return lock


def default_usage_path() -> str:
    """Where the ledger lives when nothing names a file:
    BELAY_USAGE_FILE (or HARNESS_USAGE_FILE), else usage.json with
    the other stores (the data directory in the packaged app, the
    working directory from source). Config.usage_file resolves the
    same way, so the writer, the CLI, and the dashboard agree."""
    return (
        os.environ.get("BELAY_USAGE_FILE")
        or os.environ.get("HARNESS_USAGE_FILE")
        or default_store_path("usage.json")
    )


def classify_base_url(base_url: str | None) -> str:
    """Local vs cloud for an endpoint: an Ollama base URL (port
    11434, any host) is local; any other non-empty endpoint is
    cloud; no endpoint is unknown."""
    if not base_url:
        return UNKNOWN
    try:
        port = urlparse(str(base_url)).port
    except ValueError:
        return UNKNOWN
    return LOCAL if port == 11434 else CLOUD


def _route_class_of(record: dict) -> str:
    """A record's route class, deriving it from the older route
    field (LOCAL/CLOUD/FALLBACK) when the record predates the
    route_class field."""
    route_class = str(record.get("route_class") or "").strip().lower()
    if route_class in ROUTE_CLASSES:
        return route_class
    route = str(record.get("route") or "").strip().upper()
    if route == "LOCAL":
        return LOCAL
    if route in ("CLOUD", "FALLBACK"):
        return CLOUD
    if route == "STUB":
        return STUB
    return UNKNOWN


@dataclass
class UsageRecord:
    timestamp: str
    draft_id: str
    agent: str
    model: str
    route: str
    tokens_in: int
    tokens_out: int
    reason: str
    proof_failures: int = 0
    # True when tokens_in/tokens_out are the chars/4 estimate
    # because the provider reported no usage counts; False when the
    # counts are the provider's own measured numbers.
    estimated: bool = False
    # local | cloud | stub | unknown (see classify_base_url).
    route_class: str = UNKNOWN
    # The privacy mode the completion ran under (strict,
    # secrets_only, bypass), so a bypassed call is visible in the
    # ledger as well as in the log. Empty for older records.
    privacy_mode: str = ""


class UsageLogger:
    """Append-only JSON-lines token ledger."""

    def __init__(self, path: str | Path | None = None):
        if path is None:
            path = default_usage_path()
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def log(self, record: UsageRecord) -> None:
        """Append one JSON line to the ledger file."""
        line = json.dumps(asdict(record), ensure_ascii=False)
        with _lock_for(self.path):
            with self.path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")

    def log_completion(
        self,
        draft_id: str,
        agent: str,
        model: str,
        route: str,
        tokens_in: int,
        tokens_out: int,
        reason: str,
        proof_failures: int = 0,
        estimated: bool = False,
        route_class: str = UNKNOWN,
        privacy_mode: str = "",
    ) -> UsageRecord:
        """Create a record, write it, and return it."""
        record = UsageRecord(
            timestamp=time.strftime("%Y-%m-%dT%H:%M:%S"),
            draft_id=draft_id,
            agent=agent,
            model=model,
            route=route,
            tokens_in=int(tokens_in),
            tokens_out=int(tokens_out),
            reason=reason,
            proof_failures=proof_failures,
            estimated=bool(estimated),
            route_class=route_class if route_class in ROUTE_CLASSES else UNKNOWN,
            privacy_mode=privacy_mode,
        )
        self.log(record)
        return record

    def read_all(self) -> list[dict]:
        """All records in the ledger. Returns [] when the file does
        not exist; a line that does not parse is skipped, never
        fatal."""
        if not self.path.exists():
            return []
        records: list[dict] = []
        with self.path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(record, dict):
                    records.append(record)
        return records

    def totals(self) -> dict:
        """Summed tokens and counts by model and by route. The
        original shape, kept for existing readers; summary() is the
        fuller breakdown."""
        records = self.read_all()
        by_model: dict[str, int] = {}
        by_route: dict[str, int] = {}
        tokens_in = 0
        tokens_out = 0
        for record in records:
            tokens_in += int(record.get("tokens_in", 0) or 0)
            tokens_out += int(record.get("tokens_out", 0) or 0)
            model = str(record.get("model", "unknown"))
            by_model[model] = by_model.get(model, 0) + 1
            route = str(record.get("route", "unknown"))
            by_route[route] = by_route.get(route, 0) + 1
        return {
            "records": len(records),
            "tokens_in": tokens_in,
            "tokens_out": tokens_out,
            "by_model": by_model,
            "by_route": by_route,
        }

    def summary(self) -> dict:
        """The ledger summary: totals, by agent, by model, by route,
        local vs cloud calls, and the measured vs estimated split.
        Token counts and call counts only."""
        return summarize_records(self.read_all())


def _bucket() -> dict:
    return {"calls": 0, "tokens_in": 0, "tokens_out": 0, "tokens_total": 0}


def _add(bucket: dict, tokens_in: int, tokens_out: int) -> None:
    bucket["calls"] += 1
    bucket["tokens_in"] += tokens_in
    bucket["tokens_out"] += tokens_out
    bucket["tokens_total"] += tokens_in + tokens_out


def summarize_records(records: list[dict]) -> dict:
    """Summarize ledger records (dicts as read_all returns them).

    Shape (the dashboard ledger view and `belay tokens` both render
    this; every breakdown bucket is {calls, tokens_in, tokens_out,
    tokens_total}):

        {
          "calls": int, "records": int (same number, older name),
          "tokens_in": int, "tokens_out": int, "tokens_total": int,
          "by_agent": {agent: bucket, ...},
          "by_model": {model: bucket, ...},
          "by_route": {route: bucket, ...},
          "by_route_class": {"local": bucket, "cloud": bucket,
                             "stub": bucket, "unknown": bucket},
          "local_calls": int, "cloud_calls": int, "stub_calls": int,
          "measured": bucket, "estimated": bucket,
          "measured_calls": int, "estimated_calls": int,
          "first_timestamp": str | None,
          "last_timestamp": str | None,
        }
    """
    by_agent: dict[str, dict] = {}
    by_model: dict[str, dict] = {}
    by_route: dict[str, dict] = {}
    by_route_class = {route_class: _bucket() for route_class in ROUTE_CLASSES}
    measured = _bucket()
    estimated = _bucket()
    tokens_in = 0
    tokens_out = 0
    timestamps: list[str] = []
    for record in records:
        rec_in = int(record.get("tokens_in", 0) or 0)
        rec_out = int(record.get("tokens_out", 0) or 0)
        tokens_in += rec_in
        tokens_out += rec_out
        _add(by_agent.setdefault(str(record.get("agent") or "unknown"), _bucket()), rec_in, rec_out)
        _add(by_model.setdefault(str(record.get("model") or "unknown"), _bucket()), rec_in, rec_out)
        _add(by_route.setdefault(str(record.get("route") or "unknown"), _bucket()), rec_in, rec_out)
        _add(by_route_class[_route_class_of(record)], rec_in, rec_out)
        _add(estimated if record.get("estimated") else measured, rec_in, rec_out)
        timestamp = record.get("timestamp")
        if timestamp:
            timestamps.append(str(timestamp))
    return {
        "calls": len(records),
        "records": len(records),
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "tokens_total": tokens_in + tokens_out,
        "by_agent": by_agent,
        "by_model": by_model,
        "by_route": by_route,
        "by_route_class": by_route_class,
        "local_calls": by_route_class[LOCAL]["calls"],
        "cloud_calls": by_route_class[CLOUD]["calls"],
        "stub_calls": by_route_class[STUB]["calls"],
        "measured": measured,
        "estimated": estimated,
        "measured_calls": measured["calls"],
        "estimated_calls": estimated["calls"],
        "first_timestamp": min(timestamps) if timestamps else None,
        "last_timestamp": max(timestamps) if timestamps else None,
    }


def token_ledger_summary(path: str | Path | None = None) -> dict:
    """The clean summary entry point for the dashboard and the CLI:
    read the ledger at `path` (the default ledger when None) and
    return summarize_records() over it. A missing file is an empty
    summary, never an error."""
    return UsageLogger(path).summary()


def format_token_receipt(summary: dict) -> str:
    """The ledger summary as a plain-text receipt (`belay tokens`).
    Call counts and token counts, measured vs estimated labeled;
    nothing else is claimed."""
    lines = ["Token ledger"]
    if summary.get("first_timestamp"):
        lines.append(
            "Recorded %s to %s"
            % (summary["first_timestamp"], summary["last_timestamp"])
        )
    lines.append(
        "Calls: %d (local %d, cloud %d, stub %d)"
        % (
            summary["calls"],
            summary["local_calls"],
            summary["cloud_calls"],
            summary["stub_calls"],
        )
    )
    lines.append(
        "Tokens: %d in, %d out, %d total"
        % (summary["tokens_in"], summary["tokens_out"], summary["tokens_total"])
    )
    for label in ("measured", "estimated"):
        bucket = summary[label]
        lines.append(
            "  %s: %d call(s), %d in, %d out"
            % (label, bucket["calls"], bucket["tokens_in"], bucket["tokens_out"])
        )
    for title, key in (
        ("By agent", "by_agent"),
        ("By model", "by_model"),
        ("By route", "by_route"),
    ):
        breakdown = summary.get(key) or {}
        if not breakdown:
            continue
        lines.append(title + ":")
        for name in sorted(breakdown):
            bucket = breakdown[name]
            lines.append(
                "  %-28s %d call(s), %d in, %d out"
                % (name, bucket["calls"], bucket["tokens_in"], bucket["tokens_out"])
            )
    if not summary["calls"]:
        lines.append("No completions recorded yet.")
    return "\n".join(lines)
