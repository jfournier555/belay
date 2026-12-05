"""Structured JSON usage logging for the LLM router.

One JSON line per completion: which model answered, which route was
taken, how many tokens went in and out, and why the router chose
that model. The usage view in the dashboard reads this file; the
totals are the honest answer to "what did Belay cost".
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from .paths import data_dir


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


class UsageLogger:
    """Append-only JSON-lines log of LLM completions."""

    def __init__(self, path: str | Path | None = None):
        if path is None:
            path = Path(data_dir()) / "usage.json"
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def log(self, record: UsageRecord) -> None:
        """Append one JSON line to the log file."""
        line = json.dumps(asdict(record), ensure_ascii=False)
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
    ) -> UsageRecord:
        """Create a record, write it, and return it."""
        record = UsageRecord(
            timestamp=time.strftime("%Y-%m-%dT%H:%M:%S"),
            draft_id=draft_id,
            agent=agent,
            model=model,
            route=route,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            reason=reason,
            proof_failures=proof_failures,
        )
        self.log(record)
        return record

    def read_all(self) -> list[dict]:
        """All records in the log. Returns [] when the file does not
        exist; a line that does not parse is skipped, never fatal."""
        if not self.path.exists():
            return []
        records: list[dict] = []
        with self.path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    records.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        return records

    def totals(self) -> dict:
        """Summed tokens and counts by model and by route."""
        records = self.read_all()
        by_model: dict[str, int] = {}
        by_route: dict[str, int] = {}
        tokens_in = 0
        tokens_out = 0
        for record in records:
            tokens_in += int(record.get("tokens_in", 0))
            tokens_out += int(record.get("tokens_out", 0))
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
