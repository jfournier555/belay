"""Search across drafts and memory (v0.20.11 Phase B).

Live-store search, deliberately: every query reads the approval
queue and the memory store as they are right now. There is no
separate index to build, sync, or go stale, so a draft queued a
second ago is findable and a cleared memory record is gone from
results the same second. The stores are local JSON files sized for
one seller's book; a linear scan with term scoring is honest and
fast enough, and the limit caps what comes back.

Matching: every query term must appear (AND), case-insensitive,
across the draft text, agent, account, status, and job text for
drafts; account, agent, outcome, excerpt, correction, and note for
memory records. Ranking is term frequency with title-ish fields
(agent, account) weighted, newest first on ties. Snippets center
on the first matched term. Filters narrow by kind, agent, account,
and status/outcome. An empty query returns no results, never the
whole store.
"""

from __future__ import annotations

import re

MAX_LIMIT = 100
_SNIPPET_CHARS = 180


def _terms(query: str) -> list[str]:
    return [t for t in re.split(r"\s+", str(query or "").strip().lower()) if t]


def _score(terms: list[str], weighted_fields: list[tuple[str, int]]) -> int | None:
    """Term-frequency score, or None when any term is absent."""
    total = 0
    for term in terms:
        hits = 0
        for text, weight in weighted_fields:
            hits += text.lower().count(term) * weight
        if hits == 0:
            return None
        total += hits
    return total


def _snippet(text: str, terms: list[str]) -> str:
    flat = " ".join(str(text or "").split())
    if not flat:
        return ""
    lower = flat.lower()
    positions = [lower.find(t) for t in terms if lower.find(t) != -1]
    if not positions:
        return flat[:_SNIPPET_CHARS] + (" ..." if len(flat) > _SNIPPET_CHARS else "")
    start = max(0, min(positions) - 60)
    end = min(len(flat), start + _SNIPPET_CHARS)
    out = flat[start:end]
    if start > 0:
        out = "... " + out
    if end < len(flat):
        out += " ..."
    return out


def _account_of(item) -> str:
    job = getattr(item, "job", {}) or {}
    account = str(job.get("account", "") or "").strip()
    if account:
        return account
    text = str(job.get("text", "") or "")
    idx = text.lower().rfind(" for ")
    if idx != -1:
        return text[idx + 5:].strip().rstrip(".,!?")
    return ""


def search_stores(
    queue,
    memory,
    query: str,
    kind: str = "all",
    agent: str | None = None,
    account: str | None = None,
    status: str | None = None,
    limit: int = 25,
) -> dict:
    """Search the live queue and memory stores.

    Returns {"query", "results": [...], "counts": {"drafts": n,
    "memory": n}}. Each result: kind, id, agent, account, status
    (draft status or memory outcome), timestamp, score, snippet.
    Draft results also carry draft_id; memory results carry
    draft_id of the draft the decision was on.
    """
    terms = _terms(query)
    limit = max(1, min(int(limit or 25), MAX_LIMIT))
    results: list[dict] = []
    if not terms:
        return {"query": query, "results": [], "counts": {"drafts": 0, "memory": 0}}
    if kind in ("all", "drafts") and queue is not None:
        for item in queue.list_all():
            if agent and item.agent != agent:
                continue
            if status and item.status != status:
                continue
            acct = _account_of(item)
            if account and acct.lower() != account.lower():
                continue
            job_text = str((item.job or {}).get("text", "") or "")
            score = _score(terms, [
                (item.agent, 3), (acct, 3), (item.status, 1),
                (job_text, 2), (item.draft, 1),
            ])
            if score is None:
                continue
            results.append({
                "kind": "draft", "id": item.id, "draft_id": item.id,
                "agent": item.agent, "account": acct,
                "status": item.status, "timestamp": item.created_at,
                "score": score, "snippet": _snippet(item.draft, terms),
            })
    if kind in ("all", "memory") and memory is not None:
        for acct, _count in memory.accounts():
            if account and acct.lower() != account.lower():
                continue
            for record in memory.records_for(acct):
                if agent and record.agent != agent:
                    continue
                if status and record.outcome != status:
                    continue
                body = " ".join([
                    record.excerpt or "", record.correction or "",
                    record.note or "",
                ])
                score = _score(terms, [
                    (record.agent, 3), (acct, 3),
                    (record.outcome, 1), (body, 1),
                ])
                if score is None:
                    continue
                results.append({
                    "kind": "memory", "id": record.id,
                    "draft_id": record.draft_id,
                    "agent": record.agent, "account": acct,
                    "status": record.outcome,
                    "timestamp": record.timestamp,
                    "score": score, "snippet": _snippet(body, terms),
                })
    results.sort(key=lambda r: (r["score"], r["timestamp"]), reverse=True)
    counts = {
        "drafts": sum(1 for r in results if r["kind"] == "draft"),
        "memory": sum(1 for r in results if r["kind"] == "memory"),
    }
    return {"query": query, "results": results[:limit], "counts": counts}
