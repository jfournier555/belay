"""Ask Belay: Q&A over the gathered records, plus a one-click handoff to a draft.

A question is answered from the connectors with source links; a work request
is routed to the right agent as a draft job. Intent is keyword-based, no LLM
call: the question/work split is cheap on purpose.

v0.20.7: implicit work signals classify as work too. "Cascade renews
in 30 days and their champion just left" carries no draft/write verb,
but it is a statement of account trouble, and the useful response is
a draft in the approval queue, not a Q&A answer. Renewal windows,
champion departure, silence, and risk signals are matched by pattern;
a question opening or a trailing "?" still wins, so asking about a
signal stays a question. Implicit work resolves its account against
known accounts (memory and the queue) before the "for <Name>" rule,
routes with the router's LLM tie-breaker wired in, and when the job
names an approvals file the draft is run and queued as pending.
Nothing implicit ever sends: the queue is the landing spot, a human
decides from there.

v0.20.10: the router confidence floor reaches Ask. A work request
whose keyword evidence ties between agents (under the saved
Ask less / Balanced / Ask more preset, carried on the job as
"router_ask_preset") comes back as a clarifying question naming the
candidate agents, and no draft is queued for a guessed agent.
Implicit signals are the exception, as before: a statement of
account trouble names its agent by signal category, so implicit
drafting keeps working even when keywords tie or miss.
"""

import re
from dataclasses import dataclass, field

from .citations import attach_links, current_citations, verify_citations
from .llm import GuardedLLM, StubLLM, wrap_llm
from .privacy import agent_context
from .squad import run_squad
from .summarizer import TokenBudget, estimate_tokens
from .agents.core import _gather_with_results, _build_prompt, _extract_account, _memory_context
from .router import Router

QUESTION_WORDS = ("what", "when", "where", "who", "why", "how", "is", "are", "can", "does", "did", "show", "tell", "list", "explain")
WORK_WORDS = ("draft", "write", "prepare", "build", "create", "send", "update", "schedule", "plan", "review", "brief", "report")

# Implicit work signals, by category. Each pattern is a statement of
# account trouble a post-sale owner would act on without being told
# to draft anything. The category also hints the agent when keyword
# routing ties and no router model is available.
IMPLICIT_SIGNALS: dict[str, tuple[str, ...]] = {
    "renewal": (
        r"\brenew(?:s|al|ing)?\b[^.?!]{0,40}\b(?:in|within)\s+\d+\s+(?:days?|weeks?|months?)\b",
        r"\brenewal\b[^.?!]{0,30}\b(?:coming|due|approaching|soon|next month|next quarter)\b",
        r"\bcontract\b[^.?!]{0,30}\b(?:ends|expires|expiring|up)\b[^.?!]{0,30}\b(?:in|within|soon|next)\b",
        r"\b\d+\s+days?\s+(?:to|until|before)\s+(?:the\s+)?renewal\b",
    ),
    "champion": (
        r"\bchampion\b[^.?!]{0,30}\b(?:left|departed|quit|gone|resigned|moved on|no longer)\b",
        r"\b(?:lost|losing)\b[^.?!]{0,20}\bchampion\b",
        r"\bchampion departure\b",
        r"\bchampion\b[^.?!]{0,20}\bchange[ds]?\b",
    ),
    "silence": (
        r"\bgone\s+(?:dark|quiet|silent)\b",
        r"\bradio silence\b",
        r"\bno\s+(?:response|reply|word)\b[^.?!]{0,30}\b(?:in|for)\s+\d+\s+(?:days?|weeks?)\b",
        r"\bhasn'?t\s+(?:responded|replied|answered)\b",
        r"\bnot\s+(?:responding|replying|answering)\b",
        r"\bghosting\s+(?:us|me)\b",
        r"\bsilent\s+for\s+\d+\s+(?:days?|weeks?)\b",
    ),
    "risk": (
        r"\bat\s+risk\b",
        r"\bchurn\s+risk\b",
        r"\bhealth\b[^.?!]{0,30}\b(?:dropped|declining|down|red|slipping)\b",
        r"\busage\b[^.?!]{0,30}\b(?:dropped|declining|down|falling|collapsed)\b",
        r"\bescalat(?:ion|ed|ing)\b",
        r"\bunhappy\b",
        r"\bbudget\s+(?:cut|cuts|freeze|frozen)\b",
        r"\blayoffs?\b",
        r"\bgoing\s+red\b",
    ),
}

# Signal category -> agent, in priority order, used only when the
# router cannot decide on keywords and has no model to break the tie.
_SIGNAL_AGENTS = (
    ("champion", "champion-change"),
    ("renewal", "renewal-desk"),
    ("risk", "risk-watcher"),
    ("silence", "risk-watcher"),
)


def implicit_signals(text: str) -> list[str]:
    """The implicit-work categories present in `text`, in the
    priority order above. Empty when the text carries no signal."""
    cleaned = " ".join(str(text or "").strip().lower().split())
    found = []
    for category, _agent in _SIGNAL_AGENTS:
        if any(re.search(p, cleaned) for p in IMPLICIT_SIGNALS[category]):
            if category not in found:
                found.append(category)
    return found


def classify_intent_detail(text: str) -> tuple[str, str, list[str]]:
    """(intent, confidence, implicit signal categories).

    Explicit work verbs are high confidence. Implicit signals are
    medium with two or more categories, low with one: a single
    signal is enough to queue a draft for a human to judge, never
    enough to act beyond the queue. Questions are high.
    """
    cleaned = str(text or "").strip().lower()
    if not cleaned:
        return ("question", "high", [])

    first_word = cleaned.split()[0] if cleaned.split() else ""

    if first_word in WORK_WORDS or "draft a" in cleaned or "prepare a" in cleaned or "write a" in cleaned:
        return ("work", "high", implicit_signals(text))

    # Work verbs anywhere in the text beat a question-word opening:
    # "Can you update the client?" is work, not a question.
    if any(w in cleaned for w in WORK_WORDS):
        return ("work", "high", implicit_signals(text))

    # A real question about a signal stays a question.
    if first_word in QUESTION_WORDS or cleaned.endswith("?"):
        return ("question", "high", implicit_signals(text))

    signals = implicit_signals(text)
    if signals:
        return ("work", "medium" if len(signals) >= 2 else "low", signals)

    return ("question", "high", [])


def classify_intent(text: str) -> str:
    return classify_intent_detail(text)[0]

@dataclass
class AskAnswer:
    text: str
    sources: list[str]
    links: list[dict]
    agent: str | None = None
    confidence: str = "medium"
    # Cited RAG: the [Sn] map for the gathered records and the
    # verifier result for this answer's citations.
    citations: list[dict] = field(default_factory=list)
    citation_check: dict | None = None

@dataclass
class Handoff:
    job: dict
    reason: str
    confidence: str = "high"
    signals: list[str] = field(default_factory=list)
    queued_item_id: str | None = None
    # Router confidence floor (v0.20.10): when the keyword evidence
    # ties, the handoff is a clarifying question, not a draft job.
    # job["agent"] is None then, and nothing is queued.
    needs_clarification: bool = False
    clarification: str | None = None
    candidates: list[str] = field(default_factory=list)

def _router_for(llm, preset: str | None = None) -> Router:
    """The router with its LLM tie-breaker wired in, when a real
    model is available. The stub returns stub text, not a route,
    so it never breaks ties (same rule as execute_job). Under
    Balanced/Ask more the confidence floor asks before the model
    is consulted on a tie; the model still routes no-match
    paraphrases under Balanced."""
    inner = llm.inner if isinstance(llm, GuardedLLM) else llm
    if llm is None or isinstance(inner, StubLLM):
        return Router(ask_preset=preset)
    return Router(llm=llm, ask_preset=preset)


def _suggested_agent(job_data: dict) -> str | None:
    router = Router(
        ask_preset=job_data.get("router_ask_preset") if job_data else None
    )
    route_result = router.route(job_data)
    return route_result.agent if route_result and route_result.agent else None


def _known_accounts(job: dict) -> set[str]:
    """Accounts the harness has seen: memory records and queued
    drafts. Read failures mean no known accounts, never an error:
    resolution falls back to the "for <Name>" rule."""
    known: set[str] = set()
    memory_file = job.get("memory_file")
    if memory_file:
        try:
            from .memory import AccountMemory

            known.update(
                name for name, _count in AccountMemory(memory_file).accounts()
            )
        except Exception:
            pass
    approvals_file = job.get("approvals_file")
    if approvals_file:
        try:
            from .approvals import ApprovalQueue

            for item in ApprovalQueue(approvals_file).list_all():
                name = _extract_account(item.job)
                if name and name != str(item.job.get("text", "")):
                    known.add(name)
        except Exception:
            pass
    return known


def resolve_ask_account(text: str, job: dict) -> tuple[str, bool]:
    """(account, ambiguous) for an ask job.

    Order: an explicit job account, then a known account named in
    the text (longest match wins; a tie between unrelated names is
    ambiguous and resolves to nothing rather than guessing), then
    the "for <Name>" rule. A pronoun-only prompt ("their champion
    just left") with no known account resolves to "" so the caller
    can ask instead of drafting for the wrong account.
    """
    explicit = str(job.get("account", "") or "").strip()
    if explicit:
        return explicit, False
    known = _known_accounts(job)
    matches = [
        name
        for name in known
        if name and re.search(r"\b" + re.escape(name) + r"\b", text, re.IGNORECASE)
    ]
    if matches:
        longest = max(len(name) for name in matches)
        winners = sorted(name for name in matches if len(name) == longest)
        if len(winners) == 1:
            return winners[0], False
        return "", True
    candidate = _extract_account({"text": text})
    if candidate and candidate != text.strip():
        return candidate, False
    return "", False


def _build_question_prompt(question: str, registry, budget: TokenBudget, job: dict | None = None) -> tuple[str, str, list[str], list[dict], dict, list[dict]]:
    """The gather + memory prompt building for a question, shared by
    the single-model path and the squad path, so the squad answers
    the same question from the same records and the same system
    prompt. Returns (prompt, system_prompt, sources, links,
    job_data, citations): citations is the [Sn] map for the
    numbered context entries, deep links attached."""
    job_data = dict(job or {})
    if "text" not in job_data:
        job_data["text"] = question

    account, _ambiguous = resolve_ask_account(question, job_data)
    if not account:
        # Legacy fallback: the raw-text extraction the ask path
        # always used, so a question naming a new account in free
        # text still gathers. Ambiguous known-account matches keep
        # gathering nothing rather than the wrong account.
        account = "" if _ambiguous else _extract_account(job_data)

    potential_calls = [
        ("salesforce_get_account", {"account": account}),
        ("gmail_search_messages", {"query": account, "limit": 3}),
        ("gong_search_transcripts", {"query": account, "limit": 3}),
        ("slack_search_messages", {"query": account, "limit": 3}),
        ("zoom_search_transcripts", {"query": account, "limit": 3}),
    ]

    # _gather_with_results catches per-tool failures, so include every
    # call; a missing tool is recorded in context, never fatal.
    calls = list(potential_calls) if account else []

    try:
        context, sources, links, results = _gather_with_results(registry, calls, budget, job_data)
    except Exception:
        context, sources, links, results = {}, [], [], {}

    # v0.20.4: memory the Q&A path should have read in v0.20. The
    # account's prior drafts and approval decisions, newest first,
    # bounded by what the budget has left after the gather.
    memory_text = _memory_context(job_data, account, budget)
    if memory_text:
        context["memory"] = memory_text

    task = f"Answer this question about the account using only the context below: {question}. Cite every factual claim with the bracketed number of the context entry it came from, like [S1], in the same sentence. If the context does not answer it, say so instead of guessing."
    prompt = _build_prompt("ask", context, task)
    citations = attach_links(current_citations(), links)

    system_prompt = "You are Ask Belay, the Q&A side of a sales co-pilot. Answer from the gathered records only, cite each fact as [Sn], and say unknown when the records do not say."

    return prompt, system_prompt, sources, links, job_data, citations


def _answer_with_squad(question: str, registry, llm, budget: TokenBudget, job: dict | None = None) -> AskAnswer | None:
    """The squad path (v0.20.5). Returns an AskAnswer, or None when
    the squad cannot produce one: no models, Ollama unreachable,
    every spoke empty, or no sentence in >= 2 answers. The caller
    falls back to the single-model answer in all of those cases.
    Any exception inside the squad also returns None here; the ask
    path never crashes on squad mode."""
    try:
        prompt, system_prompt, sources, links, job_data, citations = (
            _build_question_prompt(question, registry, budget, job)
        )
        with agent_context("ask"):
            result = run_squad(
                prompt,
                system_prompt,
                llm,
                question=question,
                sources=sources,
                links=links,
                job=job_data,
                citations=citations,
            )
    except Exception:
        return None
    if result is None or not result.text.strip():
        return None
    return AskAnswer(
        text=result.text,
        sources=sources,
        links=links,
        agent=_suggested_agent(job_data),
        confidence="medium",
        citations=citations,
        citation_check=verify_citations(result.text, citations),
    )


def answer_question(question: str, registry, llm, budget: TokenBudget, job: dict | None = None, squad: bool = False) -> AskAnswer:
    # Guarded like execute_job: privacy scrubbing plus a ledger
    # record per completion. The CLI wraps with its config first
    # (a no-op here then); the dashboard path holds no config at
    # this call site, so wrap_llm falls back to the environment
    # mode and the default ledger file. Squad spokes share the
    # wrapper, so their completions are guarded and recorded too,
    # labeled "ask" even in worker threads.
    llm = wrap_llm(llm, agent="ask")
    if squad:
        squad_answer = _answer_with_squad(question, registry, llm, budget, job)
        if squad_answer is not None:
            return squad_answer
        # Squad unavailable or produced nothing: degrade to the
        # single-model answer below, never fail the ask.
    prompt, system_prompt, sources, links, job_data, citations = (
        _build_question_prompt(question, registry, budget, job)
    )

    try:
        with agent_context("ask"):
            response_text = llm.complete(prompt, system=system_prompt)
    except Exception:
        response_text = "I am unable to answer this question at the moment."

    return AskAnswer(
        text=response_text,
        sources=sources,
        links=links,
        agent=_suggested_agent(job_data),
        confidence="medium",
        citations=citations,
        citation_check=verify_citations(response_text, citations),
    )

def handoff_to_draft(
    question: str,
    answer: AskAnswer,
    job: dict | None = None,
    llm=None,
    confidence: str = "high",
    signals: list[str] | None = None,
) -> Handoff:
    base_job = dict(job or {})
    base_job["text"] = question
    signals = list(signals or [])

    account_val, ambiguous = resolve_ask_account(question, base_job)
    if not account_val and not signals and not ambiguous:
        # Explicit work keeps the legacy extraction ("draft a plan
        # for Acme" and friends). Implicit work with no resolvable
        # account stays unresolved: drafting for a guessed account
        # is worse than asking.
        account_val = _extract_account(base_job)

    route_job = dict(base_job)
    if account_val:
        route_job["account"] = account_val
    # An explicit agent in the job is the user's answer already;
    # otherwise the saved preset (carried on the job by the caller)
    # decides how readily the router asks instead of guessing.
    route = _router_for(
        llm, preset=base_job.get("router_ask_preset")
    ).route(route_job)

    agent = route.agent if route and route.agent else None
    reason = ""
    needs_clarification = bool(
        getattr(route, "needs_clarification", False)
    )
    if needs_clarification and signals:
        # Implicit work bypasses the floor: the signal category
        # names the agent (champion departure, renewal window,
        # silence, risk), which is stronger evidence than the tied
        # keywords. Drafting still lands only in the approval
        # queue. Without signals, the clarification stands below.
        hint = dict(_SIGNAL_AGENTS)
        for category in signals:
            if category in hint:
                agent = hint[category]
                needs_clarification = False
                reason = (
                    "Implicit %s signal; routed to %s."
                    % (", ".join(signals), agent)
                )
                break
    if agent and route.confidence != "high" and signals:
        # Implicit work: the signal category names the agent. A
        # medium keyword route is one stray keyword ("champion"
        # scoring for advocate-finder on a departure statement);
        # the signal is the stronger evidence. An explicit agent
        # in the job (high confidence) still wins.
        hint = dict(_SIGNAL_AGENTS)
        for category in signals:
            if category in hint and hint[category] != agent:
                agent = hint[category]
                reason = (
                    "Implicit %s signal; routed to %s."
                    % (", ".join(signals), agent)
                )
                break
    if needs_clarification:
        # The floor stopped routing: no agent, no draft job to
        # queue, just the question and its candidates. Falling
        # back to the briefer here would be exactly the guess the
        # floor exists to prevent.
        agent = None
        reason = route.clarification or route.reason
    elif not agent:
        agent = "briefer"
        reason = "No agent matched; draft as a briefer job."
    elif not reason:
        reason = "Routed to %s: %s" % (agent, route.reason)
        if signals:
            reason = "Implicit %s signal. %s" % (", ".join(signals), reason)

    job_dict = {
        "text": question,
        "account": account_val,
        "agent": agent,
        "ask_context": answer.text if answer else "",
    }
    # Carry the stores the agent run needs (memory, queue) through
    # to the queued job, the same way execute_job defaults them.
    for key in ("memory_file", "approvals_file", "escalations_file"):
        if base_job.get(key):
            job_dict[key] = base_job[key]
    if signals:
        job_dict["implicit_signals"] = signals
        job_dict["intent_confidence"] = confidence
    if ambiguous:
        job_dict["needs_account"] = True
        reason += " Two known accounts match; name one account."
    elif signals and not account_val:
        job_dict["needs_account"] = True
        reason += " No account resolved; name the account to draft."
    if needs_clarification:
        job_dict["needs_clarification"] = True
        job_dict["candidates"] = list(route.candidates)
    return Handoff(
        job=job_dict,
        reason=reason,
        confidence=confidence,
        signals=signals,
        needs_clarification=needs_clarification,
        clarification=route.clarification if needs_clarification else None,
        candidates=list(route.candidates) if needs_clarification else [],
    )


def _queue_implicit_draft(
    handoff: Handoff, registry, llm, budget: TokenBudget
) -> Handoff:
    """Run the routed agent for implicit work and land the draft in
    the approval queue as pending. Never sends, never executes a
    write: the queue is the whole landing spot. Any failure leaves
    the handoff unqueued with the reason saying so; the ask path
    degrades, it does not crash."""
    approvals_file = handoff.job.get("approvals_file")
    if (
        not approvals_file
        or handoff.job.get("needs_account")
        or handoff.needs_clarification
    ):
        return handoff
    try:
        from .agents import AGENTS
        from .approvals import ApprovalQueue

        agent = AGENTS[handoff.job["agent"]]
        job = dict(handoff.job)
        with agent_context(agent.name):
            draft = agent.run(job, registry, llm, budget)
        item = ApprovalQueue(approvals_file).submit(
            agent=agent.name,
            job=job,
            draft=draft.text,
            sources=draft.sources,
            links=draft.links,
            proof=draft.proof,
            writes=draft.writes,
            empty=not draft.text.strip(),
            citations=draft.citations,
            unknowns=getattr(draft, "unknowns", []),
        )
        handoff.queued_item_id = item.id
        handoff.reason += (
            " Draft queued for approval (%s); nothing sent." % item.id
        )
    except Exception as exc:  # noqa: BLE001 - degrade, never crash ask
        handoff.reason += " Draft not queued: %s" % exc
    return handoff


def ask(text: str, registry, llm, budget: TokenBudget, job: dict | None = None, squad: bool = False) -> tuple[str, AskAnswer | Handoff]:
    intent, confidence, signals = classify_intent_detail(text)
    if intent == "work":
        llm = wrap_llm(llm, agent="ask")
        empty_answer = AskAnswer(text="", sources=[], links=[])
        handoff = handoff_to_draft(
            text, empty_answer, job, llm=llm,
            confidence=confidence, signals=signals,
        )
        if signals:
            # Implicit work lands in the approval queue when the
            # caller named one (dashboard and CLI both do). Explicit
            # work keeps the shown-not-queued handoff it always had.
            handoff = _queue_implicit_draft(handoff, registry, llm, budget)
        return ("work", handoff)
    else:
        answer = answer_question(text, registry, llm, budget, job, squad=squad)
        return ("question", answer)
