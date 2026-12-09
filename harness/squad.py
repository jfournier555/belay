"""Squad mode for Ask Belay (v0.20.5, scope section 6).

Multi-model deliberation, invoked explicitly, never the default path.
The same brief fans out to N=3 local Ollama models in parallel, the
answers are aggregated by a deterministic majority vote (zero
synthesis tokens), and the proof checklist verifies only the
consensus. No new agent: this is a mode of the Ask Belay path, and
the roster stays 28.

Failure behavior, in order:
- a model that returns an empty answer is retried once at half the
  prompt budget (the v0.20.1 empty-draft mechanism), then dropped
  from the vote;
- fewer than 3 models pulled falls back to self-consistency: the one
  available model is sampled 3 times at temperature 0.7 (with 2
  models, each runs once plus a 0.7 sample of the first);
- no models, or Ollama unreachable, returns None and the caller
  falls back to the single-model answer;
- a global timeout votes on whatever answers finished;
- any other failure degrades to the single answer, never a crash.

A squad uses more local tokens than a single call, not fewer. The
log records a cloud-billing equivalence estimate as token counts
only: no provider rate is configured, so no dollar figure is
computed and no saving is claimed anywhere here.
"""

from __future__ import annotations

import concurrent.futures
import json
import re
import time
from dataclasses import dataclass, field

from .agents.core import Draft, ProofItem, check_proof
from .llm import OLLAMA_TIMEOUT, ollama_models
from .paths import default_store_path
from .summarizer import estimate_tokens

# N=3 local models, per the scope. Explicit invocation only; the
# default ask path never reaches here.
SQUAD_SIZE = 3

# Global timeout for the whole fan-out, matching OLLAMA_TIMEOUT in
# llm.py: local inference is slow, and a hung model must not hang
# the ask path. Whatever finished by the deadline votes.
SQUAD_TIMEOUT_SECONDS = OLLAMA_TIMEOUT

# Self-consistency sampling temperature (scope section 6).
SELF_CONSISTENCY_TEMPERATURE = 0.7

# One distinct reasoning instruction per spoke, appended to the
# shared system prompt. The spokes read the same records and the
# same question; the instruction is what makes them reason
# orthogonally instead of parroting the same error.
SPOKE_INSTRUCTIONS = (
    " Reason from the gathered records in chronological order: what happened first, what changed, what is current.",
    " Reason by weighing the strongest evidence for each claim and naming the source that supports it.",
    " Reason by checking what the records do NOT say: flag every gap or unknown instead of filling it in.",
)

_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")
_NON_WORD = re.compile(r"[^\w\s]+")


@dataclass
class SquadResult:
    """What one squad run produced."""

    text: str
    mode: str  # "squad" or "self-consistency"
    models_used: list[str] = field(default_factory=list)
    answers: list[str] = field(default_factory=list)
    verification_passed: bool = False
    proof: list[dict] = field(default_factory=list)
    tokens_sent: int = 0
    tokens_received: int = 0
    latency_seconds: float = 0.0
    consensus_sentences: int = 0
    total_sentences: int = 0


def _split_sentences(text: str) -> list[str]:
    """Sentences of one answer, in order. A text with no sentence
    terminator is one sentence; blank text is none."""
    stripped = " ".join(str(text or "").split())
    if not stripped:
        return []
    return [part.strip() for part in _SENTENCE_SPLIT.split(stripped) if part.strip()]


def _normalize_sentence(sentence: str) -> str:
    """Match key for one sentence: lowercase, punctuation and extra
    whitespace stripped, so the same claim in different casing or
    with a trailing comma still counts as the same sentence."""
    lowered = sentence.lower()
    cleaned = _NON_WORD.sub("", lowered)
    return " ".join(cleaned.split())


def majority_vote(answers: list[str]) -> tuple[str, int, int]:
    """Deterministic majority vote over the answers.

    Splits each answer into sentences, keeps the sentences that
    appear in >= 2 of the answers, preserving first-appearance
    order, and joins them into the consensus text. No LLM call, no
    synthesis tokens. Returns (consensus text, consensus sentence
    count, total distinct sentence count)."""
    first_seen: dict[str, str] = {}
    counts: dict[str, int] = {}
    for answer in answers:
        seen_here: set[str] = set()
        for sentence in _split_sentences(answer):
            key = _normalize_sentence(sentence)
            if not key or key in seen_here:
                continue
            seen_here.add(key)
            if key not in first_seen:
                first_seen[key] = sentence
            counts[key] = counts.get(key, 0) + 1
    # First-appearance order, not count order.
    ordered = [first_seen[key] for key in first_seen if counts[key] >= 2]
    return " ".join(ordered), len(ordered), len(first_seen)


def _family(model_name: str) -> str:
    """Model family: the name prefix before ':', e.g. llama3.1 in
    llama3.1:8b. A name with no tag is its own family."""
    return str(model_name or "").split(":", 1)[0].strip().lower()


def select_squad_models(pulled: list[str]) -> list[str]:
    """Up to SQUAD_SIZE distinct pulled models, preferring diversity
    across model families: one model per family first (round-robin
    over families in pulled order), then fill any remaining slots
    with the models skipped. Deduplicated, order stable."""
    seen: set[str] = set()
    unique = [name for name in (pulled or []) if name and name not in seen and not seen.add(name)]
    by_family: dict[str, list[str]] = {}
    for name in unique:
        by_family.setdefault(_family(name), []).append(name)
    chosen: list[str] = []
    families = list(by_family)
    index = 0
    while len(chosen) < SQUAD_SIZE and any(by_family[f] for f in families):
        family = families[index % len(families)]
        index += 1
        if by_family[family]:
            chosen.append(by_family[family].pop(0))
    if len(chosen) < SQUAD_SIZE:
        for name in unique:
            if name not in chosen:
                chosen.append(name)
            if len(chosen) == SQUAD_SIZE:
                break
    return chosen[:SQUAD_SIZE]


def _call_llm(llm, prompt: str, system: str, model: str, temperature: float | None) -> str:
    """One completion, passing temperature only when set. An LLM
    object whose complete() takes no temperature kwarg (older fakes,
    third-party clients) still works: the call is retried without
    it instead of failing the spoke."""
    if temperature is None:
        return llm.complete(prompt, system=system, model=model)
    try:
        return llm.complete(prompt, system=system, model=model, temperature=temperature)
    except TypeError:
        return llm.complete(prompt, system=system, model=model)


def _complete_with_retry(llm, prompt: str, system: str, model: str, temperature: float | None) -> tuple[str, int]:
    """One spoke's answer, with the v0.20.1 empty-draft retry: an
    empty answer is retried once at half the prompt budget, so the
    prompt shrinks and the model has room to think and answer. The
    half budget is applied to the prompt itself (half its estimated
    tokens, i.e. half its characters under the chars/4 heuristic).
    Returns (answer text, tokens sent across the attempt(s))."""
    tokens_sent = estimate_tokens(prompt)
    try:
        text = _call_llm(llm, prompt, system, model, temperature) or ""
    except Exception:
        return "", tokens_sent
    if text.strip():
        return text.strip(), tokens_sent
    half_prompt = prompt[: max(1, len(prompt) // 2)]
    tokens_sent += estimate_tokens(half_prompt)
    try:
        text = _call_llm(llm, half_prompt, system, model, temperature) or ""
    except Exception:
        return "", tokens_sent
    return text.strip(), tokens_sent


def _verify_consensus(
    consensus: str, sources: list[str], links: list[dict], job: dict | None
) -> tuple[bool, list[dict]]:
    """Proof checklist on the consensus only (vote-before-verify).

    The consensus is wrapped in a Draft so check_proof runs honestly
    against it. Which items apply to an AskAnswer, and which do not:
    - APPLIES: every gathered source is available to cite (the
      sources item checks each gathered tool name is in the draft's
      sources); the answer carries source links when links were
      gathered (requires_links).
    - DOES NOT APPLY: the agent checklists' keyword items, which
      name specific facts a particular agent's draft must mention.
      A free-form Q&A answer has no fixed facts to keyword-check;
      the citation requirement is what the two items above cover,
      and the prompt itself instructs the model to cite a source
      for each fact and say unknown when the records do not say.
    An empty consensus fails verification outright.
    """
    if not consensus.strip():
        return False, []
    draft = Draft(
        text=consensus,
        agent="ask",
        job=dict(job or {}),
        sources=list(sources or []),
        links=list(links or []),
    )
    checklist: list[ProofItem] = []
    if sources:
        checklist.append(
            ProofItem(
                label="Every gathered source is available to cite",
                sources=list(sources),
            )
        )
    if links:
        checklist.append(
            ProofItem(
                label="Answer carries source links",
                requires_links=True,
            )
        )
    results = check_proof(checklist, draft)
    return all(item.get("passed", True) for item in results), results


def _log_squad_run(record: dict, log_path: str | None) -> None:
    """Append one JSON line for a squad run. Logging never breaks
    the ask path: a failure to write is swallowed."""
    try:
        path = log_path or default_store_path("squad_runs.jsonl")
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception:
        pass


def run_squad(
    prompt: str,
    system_prompt: str,
    llm,
    *,
    question: str = "",
    sources: list[str] | None = None,
    links: list[dict] | None = None,
    job: dict | None = None,
    models: list[str] | None = None,
    timeout: float = SQUAD_TIMEOUT_SECONDS,
    log_path: str | None = None,
) -> SquadResult | None:
    """Fan the prompt out to the squad and vote on the answers.

    `models` overrides the pulled-model lookup (tests pass fakes
    here); otherwise ollama_models() is consulted. Returns None
    when no models are available or Ollama is unreachable: the
    caller falls back to the single-model answer. Returns a
    SquadResult (possibly with empty text, when every spoke came
    back empty) otherwise; the caller falls back on empty text too.
    """
    start = time.monotonic()
    pulled = list(models) if models is not None else ollama_models()
    if not pulled:
        return None
    selected = select_squad_models(pulled)
    if not selected:
        return None

    if len(selected) >= SQUAD_SIZE:
        mode = "squad"
        plan = [
            (name, None, system_prompt + SPOKE_INSTRUCTIONS[i])
            for i, name in enumerate(selected[:SQUAD_SIZE])
        ]
    elif len(selected) == 2:
        mode = "self-consistency"
        plan = [
            (selected[0], None, system_prompt + SPOKE_INSTRUCTIONS[0]),
            (selected[1], None, system_prompt + SPOKE_INSTRUCTIONS[1]),
            (selected[0], SELF_CONSISTENCY_TEMPERATURE, system_prompt + SPOKE_INSTRUCTIONS[2]),
        ]
    else:
        mode = "self-consistency"
        plan = [
            (selected[0], SELF_CONSISTENCY_TEMPERATURE, system_prompt + SPOKE_INSTRUCTIONS[i])
            for i in range(SQUAD_SIZE)
        ]

    answers: list[str] = []
    models_used: list[str] = []
    tokens_sent = 0
    tokens_received = 0
    # No `with` block here on purpose: exiting one waits for every
    # pending future, which would defeat the global timeout. The
    # pool is shut down without waiting below, cancelling the
    # stragglers, and the vote uses only what finished in time.
    # Answers are re-sorted into plan order before the vote, so the
    # consensus (and its first-appearance order) does not depend on
    # which thread finished first.
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=SQUAD_SIZE)
    try:
        futures = {
            pool.submit(_complete_with_retry, llm, prompt, system, name, temp): (idx, name)
            for idx, (name, temp, system) in enumerate(plan)
        }
        done, _pending = concurrent.futures.wait(futures, timeout=timeout)
        indexed: list[tuple[int, str]] = []
        for future in done:
            idx, name = futures[future]
            try:
                text, sent = future.result()
            except Exception:
                continue
            tokens_sent += sent
            if text.strip():
                indexed.append((idx, text))
                tokens_received += estimate_tokens(text)
        answers = [text for _idx, text in sorted(indexed)]
        models_used = [plan[idx][0] for idx, _text in sorted(indexed)]
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    latency = time.monotonic() - start
    consensus, kept_count, total_count = majority_vote(answers)
    verification_passed, proof = _verify_consensus(
        consensus, list(sources or []), list(links or []), job
    )
    result = SquadResult(
        text=consensus,
        mode=mode,
        models_used=models_used,
        answers=answers,
        verification_passed=verification_passed,
        proof=proof,
        tokens_sent=tokens_sent,
        tokens_received=tokens_received,
        latency_seconds=round(latency, 3),
        consensus_sentences=kept_count,
        total_sentences=total_count,
    )
    _log_squad_run(
        {
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "question": question[:200],
            "mode": mode,
            "models_used": models_used,
            "models_requested": [name for name, _t, _s in plan],
            "tokens_sent": tokens_sent,
            "tokens_received": tokens_received,
            "latency_seconds": result.latency_seconds,
            "consensus_sentences": kept_count,
            "total_sentences": total_count,
            "verification_passed": verification_passed,
            # Local inference: nothing is billed.
            "billed_cost_usd": 0,
            # Token counts only. No provider rate is configured,
            # so no dollar equivalence is computed and no saving
            # is claimed; a dollar figure needs a real rate.
            "cloud_billing_equivalence_usd": None,
            "cloud_billing_equivalence_note": (
                "Token counts only; no provider rate is configured, "
                "so no dollar equivalence is computed."
            ),
        },
        log_path,
    )
    return result
