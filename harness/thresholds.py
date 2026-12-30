"""Dynamic approval thresholds (v0.20.11 Phase C).

Review strictness scales with what is at stake: deal size,
risk signals in the draft, write plans, and proof health.
Three levels -- standard, elevated, strict -- under three
presets (light / balanced / strict). The hard floor, pinned by
test: a draft with failed proof items or open unknowns is
never standard, whatever the preset; no level auto-approves;
no level bypasses proof. Thresholds only ever add review
requirements (resolve unknowns, second look, confirm amount),
they never remove the human decision -- the squad trap was
auto-tightening into approval paralysis, so the ceiling is a
named manual review, not a block.
"""

from __future__ import annotations

import os
import re

PRESETS = ("light", "balanced", "strict")
LEVELS = ("standard", "elevated", "strict")
# Amount bands per preset: (elevated_at, strict_at) dollars.
_BANDS = {
    "light": (250_000, 1_000_000),
    "balanced": (100_000, 500_000),
    "strict": (25_000, 100_000),
}
_RISK_WORDS = (
    "overall severity: high", "churn", "escalation",
    "sev-1", "sev 1", "legal", "termination",
)
_AMOUNT_RE = re.compile(r"\$\s?([\d,]+(?:\.\d+)?)")


def normalize_preset(value) -> str:
    preset = str(value or "").strip().lower()
    return preset if preset in PRESETS else "balanced"


def preset_from_env() -> str:
    return normalize_preset(os.environ.get("BELAY_APPROVAL_PRESET"))


def _amount_of(item) -> float | None:
    job = getattr(item, "job", {}) or {}
    for key in ("amount", "arr", "deal_size", "value"):
        value = job.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
    amounts = [
        float(m.replace(",", ""))
        for m in _AMOUNT_RE.findall(getattr(item, "draft", "") or "")
    ]
    return max(amounts) if amounts else None


def assess_approval(item, preset: str = "balanced") -> dict:
    """Review level for one queue item. Returns {level, preset,
    reasons, requirements, auto_approve: False}. Requirements
    are added review steps for the human; nothing here decides."""
    preset = normalize_preset(preset)
    reasons: list[str] = []
    level = 0  # index into LEVELS
    proof = getattr(item, "proof", []) or []
    failed = [p for p in proof if not p.get("passed")]
    unknowns = getattr(item, "unknowns", []) or []
    # Hard floor: failed proof or open unknowns is never standard.
    if failed:
        level = max(level, 1)
        reasons.append(
            "%d proof item(s) failing" % len(failed)
        )
    if unknowns:
        level = max(level, 1)
        reasons.append("%d open unknown(s)" % len(unknowns))
    if failed and unknowns:
        level = max(level, 2)
        reasons.append("failing proof and unknowns together")
    if getattr(item, "writes", None):
        level = max(level, 1)
        reasons.append("carries a write plan that executes on approval")
    amount = _amount_of(item)
    elevated_at, strict_at = _BANDS[preset]
    if amount is not None and amount >= strict_at:
        level = max(level, 2)
        reasons.append(
            "amount $%s at/above the %s strict band"
            % (format(int(amount), ","), preset)
        )
    elif amount is not None and amount >= elevated_at:
        level = max(level, 1)
        reasons.append(
            "amount $%s at/above the %s elevated band"
            % (format(int(amount), ","), preset)
        )
    text = (getattr(item, "draft", "") or "").lower()
    risk_hits = [w for w in _RISK_WORDS if w in text]
    if len(risk_hits) >= 2:
        level = max(level, 2 if preset == "strict" else 1)
        reasons.append("risk language: %s" % ", ".join(risk_hits[:3]))
    elif risk_hits and preset == "strict":
        level = max(level, 1)
        reasons.append("risk language: %s" % risk_hits[0])
    if preset == "strict" and level == 0:
        # Strict preset floor is elevated review, still human.
        level = 1
        reasons.append("strict preset: every draft gets a second look")
    requirements = []
    if level >= 1:
        requirements.append("resolve or accept each open unknown")
        requirements.append("check citations against sources")
    if level >= 2:
        requirements.append("second look before approving")
        requirements.append("confirm amount and recipient by hand")
    if not requirements:
        requirements.append("read and decide; proof checklist is green")
    return {
        "level": LEVELS[level], "preset": preset,
        "reasons": reasons or ["no elevated signals"],
        "requirements": requirements,
        "amount": amount,
        "auto_approve": False,
    }
