"""Account health timeline (v0.20.11 Phase C).

Health movement over time for one account, assembled from what
Belay already recorded: health-review and risk drafts in the
queue, decision memory, and book rows handed in by the caller.
Every point names its source; a point is only recorded when the
source actually states a band, score, or severity -- the
timeline never interpolates a health value nobody observed.
Movement is first-vs-last on the band scale, stated plainly,
with "insufficient history" when fewer than two points exist.
"""

from __future__ import annotations

import re

_BAND_RANK = {"red": 0, "yellow": 1, "green": 2}
_SEVERITY_TO_BAND = {"high": "red", "medium": "yellow",
                     "low": "green", "none": "green"}
_BAND_RE = re.compile(
    r"\bhealth(?: band)?[:\s]+(red|yellow|green)\b", re.IGNORECASE
)
_SCORE_RE = re.compile(r"\bhealth score[:\s]+(\d{1,3})\b", re.IGNORECASE)
_SEVERITY_RE = re.compile(
    r"\boverall severity[:\s]+(high|medium|low|none)\b", re.IGNORECASE
)
_HEALTH_AGENTS = {
    "customer-health-review", "risk-watcher", "at-risk-report",
    "health-drop-diagnosis", "portfolio-digest",
}


def _point(timestamp, band, source, score=None, detail=""):
    return {
        "timestamp": str(timestamp or ""), "band": band,
        "score": score, "source": source, "detail": detail,
    }


def _from_text(text: str):
    band = None
    m = _BAND_RE.search(text or "")
    if m:
        band = m.group(1).lower()
    score = None
    m = _SCORE_RE.search(text or "")
    if m:
        score = max(0, min(100, int(m.group(1))))
        if band is None:
            band = "green" if score >= 70 else (
                "yellow" if score >= 40 else "red"
            )
    if band is None:
        m = _SEVERITY_RE.search(text or "")
        if m:
            band = _SEVERITY_TO_BAND[m.group(1).lower()]
    return band, score


def build_timeline(queue=None, memory=None, account: str = "",
                   book_rows: list[dict] | None = None) -> dict:
    """Timeline for one account (case-insensitive match)."""
    want = str(account or "").strip().lower()
    points: list[dict] = []
    if queue is not None:
        for item in queue.list_all():
            job = item.job or {}
            acct = str(job.get("account", "") or "")
            if want and acct.lower() != want:
                # Portfolio digests cover the book; keep only when
                # the draft names the account.
                if item.agent != "portfolio-digest" or (
                    account.lower() not in (item.draft or "").lower()
                ):
                    continue
            if item.agent not in _HEALTH_AGENTS:
                continue
            band, score = _from_text(item.draft)
            if band is None:
                continue
            points.append(_point(
                item.created_at, band,
                "draft:%s:%s" % (item.agent, item.id), score,
                "status %s" % item.status,
            ))
    if memory is not None and account:
        for record in memory.records_for(account):
            band, score = _from_text(
                " ".join([record.excerpt or "", record.note or ""])
            )
            if band is None:
                continue
            points.append(_point(
                record.timestamp, band,
                "memory:%s" % record.agent, score,
                "outcome %s" % record.outcome,
            ))
    for row in book_rows or []:
        if want and str(row.get("account", "")).lower() != want:
            continue
        band = str(row.get("health", "") or "").strip().lower()
        if band not in _BAND_RANK:
            continue
        points.append(_point(
            row.get("date") or row.get("timestamp") or "",
            band, "book", row.get("score"),
            "current book row",
        ))
    points.sort(key=lambda p: p["timestamp"])
    movement = "insufficient history"
    if len(points) >= 2:
        first, last = points[0]["band"], points[-1]["band"]
        if _BAND_RANK[last] > _BAND_RANK[first]:
            movement = "improving (%s to %s)" % (first, last)
        elif _BAND_RANK[last] < _BAND_RANK[first]:
            movement = "declining (%s to %s)" % (first, last)
        else:
            movement = "flat (%s)" % last
    changes = sum(
        1 for a, b in zip(points, points[1:]) if a["band"] != b["band"]
    )
    return {
        "account": account, "points": points,
        "movement": movement, "band_changes": changes,
        "current": points[-1]["band"] if points else None,
    }


def format_timeline(timeline: dict) -> str:
    lines = [
        "Health timeline, %s: %s (%d point(s), %d band change(s))"
        % (timeline["account"] or "?", timeline["movement"],
           len(timeline["points"]), timeline["band_changes"])
    ]
    for p in timeline["points"]:
        lines.append(
            "  %s  %-6s %s%s"
            % (p["timestamp"] or "(undated)", p["band"], p["source"],
               " score %s" % p["score"] if p["score"] is not None else "")
        )
    if not timeline["points"]:
        lines.append(
            "  No health observations on record. Run "
            "customer-health-review or risk-watcher first; "
            "nothing is interpolated."
        )
    return "\n".join(lines)
