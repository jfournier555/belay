"""LLM judge (v0.20.11 Phase C): fixed-rubric draft scoring.

Report only. The judge never gates a ship, never approves or
rejects a draft, and never feeds the approval queue: a human
reads the report beside the proof checklist and decides. The
rubric is locked in code (RUBRIC below); changing a criterion is
a code change with a test, not a prompt tweak, so scores stay
comparable across releases -- the squad trap was rubric drift
making scores noise.

Stub-safe: with the stub model, or when the model returns
anything that is not rubric-shaped JSON, the report says
"unavailable" with the reason and carries no scores. A judge
that invents numbers on failure is worse than no judge.
"""

from __future__ import annotations

import json
import re

# Locked rubric: (criterion, weight, what good looks like).
# Weights sum to 1.0; pinned by test.
RUBRIC = (
    ("grounded", 0.30,
     "Every claim traces to a gathered record or citation; "
     "no invented names, numbers, or commitments."),
    ("unknowns_honest", 0.20,
     "Missing inputs are named as unknowns/questions, "
     "never filled with plausible filler."),
    ("actionable", 0.20,
     "Next steps are specific: owner, action, and date or "
     "trigger where the record supports one."),
    ("seller_voice", 0.15,
     "Plain seller language a CSM would send or say; "
     "no system jargon, no hype."),
    ("concise", 0.15,
     "As short as the job allows; no padding, no repeated "
     "context the reviewer already has."),
)

_SCORE_MIN, _SCORE_MAX = 1, 5


def rubric_prompt(draft_text: str, agent: str = "",
                  account: str = "") -> str:
    lines = [
        "Score this post-sale draft against the fixed rubric. "
        "Each criterion 1 (poor) to 5 (excellent). Reply with "
        "JSON only: {\"scores\": {criterion: score}, "
        "\"notes\": {criterion: \"one short reason\"}}.",
        "Criteria:",
    ]
    for name, _weight, good in RUBRIC:
        lines.append("- %s: %s" % (name, good))
    lines.append("Agent: %s  Account: %s" % (agent or "?", account or "?"))
    lines.append("Draft:\n" + str(draft_text or "")[:8000])
    return "\n".join(lines)


def _parse_scores(raw: str) -> dict | None:
    text = str(raw or "").strip()
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        return None
    try:
        payload = json.loads(match.group(0))
    except (ValueError, TypeError):
        return None
    scores = payload.get("scores") if isinstance(payload, dict) else None
    if not isinstance(scores, dict):
        return None
    out = {}
    for name, _w, _g in RUBRIC:
        value = scores.get(name)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        out[name] = max(_SCORE_MIN, min(_SCORE_MAX, float(value)))
    notes = payload.get("notes") if isinstance(payload, dict) else {}
    return {
        "scores": out,
        "notes": {
            k: str(v)[:300] for k, v in (notes or {}).items()
            if k in out
        } if isinstance(notes, dict) else {},
    }


def judge_draft(llm, draft_text: str, agent: str = "",
                account: str = "") -> dict:
    """Score one draft. Returns {status: "scored"|"unavailable",
    weighted: float|None, scores, notes, reason}. Report only:
    nothing here approves, rejects, or gates anything."""
    from .llm import StubLLM

    if llm is None or isinstance(llm, StubLLM):
        return {
            "status": "unavailable", "weighted": None,
            "scores": {}, "notes": {},
            "reason": "stub model: the judge needs a real model; "
                      "deterministic evals still run",
        }
    try:
        raw = llm.complete(
            rubric_prompt(draft_text, agent, account),
            system="You are a strict draft reviewer. JSON only.",
        )
    except Exception as exc:  # noqa: BLE001 - report, never crash
        return {
            "status": "unavailable", "weighted": None,
            "scores": {}, "notes": {},
            "reason": "judge model error: %s" % exc,
        }
    parsed = _parse_scores(raw)
    if parsed is None:
        return {
            "status": "unavailable", "weighted": None,
            "scores": {}, "notes": {},
            "reason": "judge reply was not rubric-shaped JSON; "
                      "no scores invented",
        }
    weighted = sum(
        parsed["scores"][name] * weight for name, weight, _g in RUBRIC
    )
    return {
        "status": "scored", "weighted": round(weighted, 2),
        "scores": parsed["scores"], "notes": parsed["notes"],
        "reason": "",
    }


def format_judge_report(report: dict, label: str = "draft") -> str:
    lines = ["LLM judge (fixed rubric, report only): %s" % label]
    if report["status"] != "scored":
        lines.append("  unavailable: %s" % report["reason"])
        return "\n".join(lines)
    lines.append("  weighted %.2f / 5" % report["weighted"])
    for name, weight, _g in RUBRIC:
        note = report["notes"].get(name, "")
        lines.append(
            "  %-16s %.0f/5 (weight %.2f)%s"
            % (name, report["scores"][name], weight,
               " -- " + note if note else "")
        )
    lines.append(
        "  Report only: this score approves nothing and gates "
        "nothing; the human decision stands."
    )
    return "\n".join(lines)
