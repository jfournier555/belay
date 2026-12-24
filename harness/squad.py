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
from .citations import verify_citations
from .llm import OLLAMA_API_BASE, OLLAMA_TIMEOUT, is_ollama_base_url, ollama_models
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


# Words that carry no fact. Dropped before overlap is measured, so
# "The health score is 85" and "Health score: 85" agree on facts.
_STOPWORDS = frozenset(
    "the a an is are was were be been being in on at of for to and or "
    "it its this that with as by from has have had will would can "
    "could should their they them he she we you i not no yes do does "
    "did but if then than so such into about over under per".split()
)


def _fact_tokens(sentence: str) -> set[str]:
    """The key facts of one sentence as a token set: content words
    (stopwords dropped, light stemming of a trailing plural s) and
    every number, which is a fact that must match exactly."""
    tokens: set[str] = set()
    for raw in _normalize_sentence(sentence).split():
        if raw in _STOPWORDS:
            continue
        token = raw
        if len(token) > 4 and token.endswith("s") and not token.endswith("ss"):
            token = token[:-1]
        tokens.add(token)
    return tokens


def _proper_nouns(sentence: str) -> set[str]:
    """Capitalized words past the first: account and people names.
    Two sentences naming different accounts state different facts
    however similar their shape ("Acme expanded seats" is not
    "Globex expanded seats")."""
    words = _NON_WORD.sub("", sentence).split()
    return {
        word.lower()
        for word in words[1:]
        if word[:1].isupper() and word.lower() not in _STOPWORDS
    }


def _same_fact(
    a: set[str],
    b: set[str],
    names_a: set[str] | None = None,
    names_b: set[str] | None = None,
) -> bool:
    """Two sentences state the same key fact when their fact-token
    sets overlap at least 70% of the smaller set (and share at
    least two tokens, so one shared word never merges claims).
    Numbers and proper nouns are hard facts: when both sentences
    carry numbers (or names) and the sets are disjoint, they
    disagree, whatever the words around them say ("health is 85"
    vs "health is 40")."""
    if not a or not b:
        return False
    numbers_a = {t for t in a if any(ch.isdigit() for ch in t)}
    numbers_b = {t for t in b if any(ch.isdigit() for ch in t)}
    if numbers_a and numbers_b and numbers_a.isdisjoint(numbers_b):
        return False
    if names_a and names_b and names_a.isdisjoint(names_b):
        return False
    shared = len(a & b)
    if shared < 2:
        return a == b
    return shared / min(len(a), len(b)) >= 0.7


def majority_vote(answers: list[str]) -> tuple[str, int, int]:
    """Deterministic majority vote over the answers.

    v0.20.7: key-fact matching replaces exact-sentence matching.
    The December live runs scored consensus zero because three
    models paraphrase: the same fact in different words never
    matched. Sentences are now clustered by fact-token overlap
    (_same_fact), a cluster supported by >= 2 distinct answers
    survives, and its first-appearance wording represents it.
    Order is first-appearance, not count. No LLM call, no
    synthesis tokens. Returns (consensus text, consensus sentence
    count, total distinct fact-cluster count)."""
    # Each cluster: representative sentence, its fact tokens, and
    # the set of answer indexes supporting it.
    clusters: list[dict] = []
    for answer_index, answer in enumerate(answers):
        for sentence in _split_sentences(answer):
            tokens = _fact_tokens(sentence)
            if not tokens:
                continue
            names = _proper_nouns(sentence)
            for cluster in clusters:
                if _same_fact(tokens, cluster["tokens"], names, cluster["names"]):
                    cluster["answers"].add(answer_index)
                    break
            else:
                clusters.append(
                    {
                        "sentence": sentence,
                        "tokens": tokens,
                        "names": names,
                        "answers": {answer_index},
                    }
                )
    ordered = [
        cluster["sentence"]
        for cluster in clusters
        if len(cluster["answers"]) >= 2
    ]
    return " ".join(ordered), len(ordered), len(clusters)


def _family(model_name: str) -> str:
    """Model family: the name prefix before ':', e.g. llama3.1 in
    llama3.1:8b. A name with no tag is its own family."""
    return str(model_name or "").split(":", 1)[0].strip().lower()


# Base-model families auto-selection trusts as squad spokes. A pulled
# model whose name matches none of these is a custom/persona build
# (a Modelfile with a system prompt baked in, a roleplay tune, a
# renamed local model): it reasons as a character, not as a neutral
# checker, so it never joins the squad on its own. An explicit model
# choice (run_squad's explicit_models) is always honored as given.
KNOWN_BASE_FAMILIES = (
    "qwen", "llama", "gemma", "mistral", "mixtral", "phi",
    "deepseek", "codellama", "codegemma", "starcoder", "command",
    "falcon", "granite", "nemotron", "glm", "yi", "solar", "olmo",
    "smollm", "internlm", "gpt-oss", "devstral", "magistral",
)

# Name markers that disqualify a model even when a base family also
# appears in the name: a persona/abliterated derivative of qwen is
# still a persona model. Embedding models cannot answer at all.
_EXCLUDED_MARKERS = (
    "persona", "abliterated", "uncensored", "roleplay",
    "embed", "bge-", "nomic", "mxbai",
)


def is_base_model(model_name: str) -> bool:
    """True when a pulled model name looks like a known base family
    and carries no persona/custom marker. The namespace prefix of a
    community model (``someone/qwen3:8b``) is ignored for the family
    match, but markers anywhere in the name disqualify."""
    name = str(model_name or "").strip().lower()
    if not name:
        return False
    if any(marker in name for marker in _EXCLUDED_MARKERS):
        return False
    base = _family(name).rsplit("/", 1)[-1]
    return any(
        base == family or base.startswith(family)
        for family in KNOWN_BASE_FAMILIES
    )


def select_squad_models(pulled: list[str]) -> list[str]:
    """Up to SQUAD_SIZE distinct pulled models, preferring diversity
    across model families: one model per family first (round-robin
    over families in pulled order), then fill any remaining slots
    with the models skipped. Deduplicated, order stable.

    Auto-selection only: persona/custom models (is_base_model is
    False) are excluded, so a persona model that happens to be
    pulled never becomes a spoke. When nothing eligible is pulled
    the result is empty and the caller falls back to the
    single-model answer."""
    seen: set[str] = set()
    unique = [
        name
        for name in (pulled or [])
        if name and is_base_model(name)
        and name not in seen and not seen.add(name)
    ]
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
    consensus: str,
    sources: list[str],
    links: list[dict],
    job: dict | None,
    citations: list[dict] | None = None,
) -> tuple[bool, list[dict]]:
    """Proof checklist on the consensus only (vote-before-verify).

    The consensus is wrapped in a Draft so check_proof runs honestly
    against it. Which items apply to an AskAnswer, and which do not:
    - APPLIES: every gathered source is available to cite (the
      sources item checks each gathered tool name is in the draft's
      sources); the answer carries source links when links were
      gathered (requires_links); the cited-RAG item when a
      citation map was supplied (uncited quantified claims and
      unresolvable [Sn] citations flag).
    - DOES NOT APPLY: the agent checklists' keyword items, which
      name specific facts a particular agent's draft must mention.
      A free-form Q&A answer has no fixed facts to keyword-check.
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
        citations=list(citations or []),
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
    if citations:
        results.append(verify_citations(consensus, list(citations)))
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


def _api_base_for(llm) -> str:
    """The Ollama API base the squad should ask for pulled models.

    Derived from the configured client's base URL (unwrapping the
    privacy guard), so a remote Ollama host set through
    HARNESS_LLM_BASE_URL is the server whose models get listed.
    Anything else (stub, hosted provider, no base URL) keeps the
    localhost default."""
    inner = getattr(llm, "inner", llm)
    base = str(getattr(inner, "base_url", "") or "").rstrip("/")
    if base and is_ollama_base_url(base):
        return base[: -len("/v1")] if base.endswith("/v1") else base
    return OLLAMA_API_BASE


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
    explicit_models: list[str] | None = None,
    citations: list[dict] | None = None,
    timeout: float = SQUAD_TIMEOUT_SECONDS,
    log_path: str | None = None,
) -> SquadResult | None:
    """Fan the prompt out to the squad and vote on the answers.

    `models` overrides the pulled-model lookup (tests pass fakes
    here); otherwise ollama_models() is consulted. Either way the
    list is auto-selected: persona/custom models are excluded (see
    select_squad_models). `explicit_models` is the human's own
    choice and is honored exactly as given, persona models
    included, capped at SQUAD_SIZE. Returns None when no models
    are available or Ollama is unreachable: the caller falls back
    to the single-model answer. Returns a SquadResult (possibly
    with empty text, when every spoke came back empty) otherwise;
    the caller falls back on empty text too.
    """
    start = time.monotonic()
    if explicit_models:
        seen: set[str] = set()
        selected = [
            name
            for name in explicit_models
            if name and name not in seen and not seen.add(name)
        ][:SQUAD_SIZE]
    else:
        pulled = list(models) if models is not None else ollama_models(_api_base_for(llm))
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
        consensus, list(sources or []), list(links or []), job,
        citations=citations,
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
