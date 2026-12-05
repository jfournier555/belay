"""Rules-based LLM router: local-first, escalate to cloud when needed.

Five routing rules (Dec 4 design): token length, task type, proof-checklist
failure, JSON malformation, user override. Per-draft model transparency via
the RouteResult the caller attaches to the draft.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from enum import Enum, auto
from typing import Any, Callable, Dict, List, Optional, Tuple

from .summarizer import estimate_tokens

# ----------------------------------------------------------------------
# Configuration and routing structures
# ----------------------------------------------------------------------


@dataclass
class RouterConfig:
    local_model: str = "llama3.1:8b"
    cloud_model: str = "gpt-4o"
    cloud_base_url: str = ""
    cloud_api_key: str = ""
    token_threshold: int = 6000
    max_json_retries: int = 2
    allow_cloud: bool = True
    force_cloud: bool = False


class RouteDecision(Enum):
    LOCAL = auto()
    CLOUD = auto()
    FALLBACK = auto()


@dataclass
class RouteResult:
    decision: RouteDecision
    model: str
    reason: str
    tokens_estimate: int


# ----------------------------------------------------------------------
# Task classification helpers
# ----------------------------------------------------------------------


COMPLEX_TASKS = frozenset(
    {
        "ebr-deck",
        "multi-account-risk",
        "champion-finder",
        "qbr-deck",
        "churn-post-mortem",
        "technical-post-mortem",
    }
)

SIMPLE_TASKS = frozenset(
    {"summarize-email", "draft-check-in", "crm-lookup", "simple-qa"}
)


def count_tokens(text: str) -> int:
    """Estimate token count using the summarizer utility."""
    return estimate_tokens(text)


def validate_json(text: str, schema: Optional[Dict[str, Any]] = None) -> bool:
    """Return True if *text* parses as JSON and satisfies *schema* (if provided)."""
    try:
        data = json.loads(text)
    except Exception:
        return False

    if schema is None:
        return True

    required = schema.get("required", [])
    if not isinstance(required, list):
        required = []

    return all(key in data for key in required)


def classify_task_type(prompt: str) -> str:
    """Keyword‑based task classification."""
    low = prompt.lower()
    if "ebr" in low and ("deck" in low or "slide" in low):
        return "ebr-deck"
    if "risk" in low and ("portfolio" in low or "accounts" in low):
        return "multi-account-risk"
    if "champion" in low and ("find" in low or "finder" in low):
        return "champion-finder"
    if "summar" in low and "email" in low:
        return "summarize-email"
    if "check-in" in low or "check in" in low:
        return "draft-check-in"
    if "renewal date" in low or "lookup" in low:
        return "crm-lookup"
    return "general"


def route_request(
    prompt: str,
    task_type: Optional[str] = None,
    config: Optional[RouterConfig] = None,
) -> RouteResult:
    """Apply routing rules and return a decision."""
    cfg = config or RouterConfig()
    # Rule 1: user override
    if cfg.force_cloud and cfg.allow_cloud:
        return RouteResult(
            decision=RouteDecision.CLOUD,
            model=cfg.cloud_model,
            reason="user override: force cloud",
            tokens_estimate=count_tokens(prompt),
        )

    # Rule 2: token length
    tokens = count_tokens(prompt)
    if tokens > cfg.token_threshold and cfg.allow_cloud:
        return RouteResult(
            decision=RouteDecision.CLOUD,
            model=cfg.cloud_model,
            reason=f"token length {tokens} exceeds threshold {cfg.token_threshold}",
            tokens_estimate=tokens,
        )

    # Rule 3: task type
    task = task_type or classify_task_type(prompt)
    if task in COMPLEX_TASKS and cfg.allow_cloud:
        return RouteResult(
            decision=RouteDecision.CLOUD,
            model=cfg.cloud_model,
            reason=f"complex task type: {task}",
            tokens_estimate=tokens,
        )
    if task in SIMPLE_TASKS:
        return RouteResult(
            decision=RouteDecision.LOCAL,
            model=cfg.local_model,
            reason=f"simple task type: {task}",
            tokens_estimate=tokens,
        )

    # Rule 4: default
    return RouteResult(
        decision=RouteDecision.LOCAL,
        model=cfg.local_model,
        reason="local-first default",
        tokens_estimate=tokens,
    )


# ----------------------------------------------------------------------
# Completion with fallback handling
# ----------------------------------------------------------------------


def _run_proof_check(draft_text: str, checklist: List[Any]) -> int:
    """Return the number of failed items in *checklist*."""
    failures = 0
    class Draft:
        __slots__ = ("text",)

        def __init__(self, text: str):
            self.text = text

    draft = Draft(draft_text)

    for item in checklist:
        try:
            if hasattr(item, "check") and callable(item.check):
                result = item.check(draft)
            elif callable(item):
                result = item(draft)
            else:
                continue
            if not isinstance(result, dict) or not result.get("passed", False):
                failures += 1
        except Exception:
            failures += 1
    return failures


def complete_with_fallback(
    llm,
    prompt: str,
    system: Optional[str] = None,
    config: Optional[RouterConfig] = None,
    cloud_llm=None,
    proof_checklist: Optional[List[Any]] = None,
    json_schema: Optional[Dict[str, Any]] = None,
) -> Tuple[str, RouteResult]:
    """Route the request, call the appropriate LLM, and apply fallback rules."""
    cfg = config or RouterConfig()
    route = route_request(prompt, config=cfg)

    # Choose the LLM based on the primary routing decision
    primary_llm = cloud_llm if route.decision == RouteDecision.CLOUD and cloud_llm else llm
    text = primary_llm.complete(prompt, system=system, model=route.model)

    # ------------------------------------------------------------------
    # JSON validation & possible fallback to cloud
    # ------------------------------------------------------------------
    if json_schema is not None:
        attempts = 0
        while attempts < cfg.max_json_retries and not validate_json(text, json_schema):
            attempts += 1
            text = primary_llm.complete(prompt, system=system, model=route.model)

        if not validate_json(text, json_schema):
            # JSON still malformed – try cloud if possible
            if cloud_llm and cfg.allow_cloud:
                cloud_prompt = prompt
                cloud_system = (system or "") + " Respond with strict JSON only."
                text = cloud_llm.complete(cloud_prompt, system=cloud_system, model=cfg.cloud_model)
                route = RouteResult(
                    decision=RouteDecision.FALLBACK,
                    model=cfg.cloud_model,
                    reason="json malformation fallback",
                    tokens_estimate=count_tokens(prompt),
                )
                # No further proof checking after cloud fallback
                return text, route

    # ------------------------------------------------------------------
    # Proof checklist handling
    # ------------------------------------------------------------------
    if proof_checklist:
        failures = _run_proof_check(text, proof_checklist)
        if failures > 1 and cloud_llm and cfg.allow_cloud:
            text = cloud_llm.complete(prompt, system=system, model=cfg.cloud_model)
            route = RouteResult(
                decision=RouteDecision.FALLBACK,
                model=cfg.cloud_model,
                reason=f"proof checklist failure: {failures} items failed",
                tokens_estimate=count_tokens(prompt),
            )
            return text, route

    # If we reach here, original routing stands (may be FALLBACK from json rule)
    # Ensure the model field matches the LLM that actually generated the text
    if route.decision == RouteDecision.CLOUD and not cloud_llm:
        # We fell back to local because cloud not supplied; keep model as local
        route = RouteResult(
            decision=RouteDecision.LOCAL,
            model=cfg.local_model,
            reason=route.reason,
            tokens_estimate=route.tokens_estimate,
        )
    elif route.decision == RouteDecision.LOCAL:
        route = RouteResult(
            decision=route.decision,
            model=cfg.local_model,
            reason=route.reason,
            tokens_estimate=route.tokens_estimate,
        )
    return text, route

