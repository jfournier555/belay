"""Ask Belay: Q&A over the gathered records, plus a one-click handoff to a draft.

A question is answered from the connectors with source links; a work request
is routed to the right agent as a draft job. Intent is keyword-based, no LLM
call: the question/work split is cheap on purpose.
"""

from dataclasses import dataclass
from .llm import wrap_llm
from .privacy import agent_context
from .squad import run_squad
from .summarizer import TokenBudget, estimate_tokens
from .agents.core import _gather_with_results, _build_prompt, _extract_account, _memory_context
from .router import Router

QUESTION_WORDS = ("what", "when", "where", "who", "why", "how", "is", "are", "can", "does", "did", "show", "tell", "list", "explain")
WORK_WORDS = ("draft", "write", "prepare", "build", "create", "send", "update", "schedule", "plan", "review", "brief", "report")

def classify_intent(text: str) -> str:
    cleaned = text.strip().lower()
    if not cleaned:
        return "question"

    first_word = cleaned.split()[0] if cleaned.split() else ""

    if first_word in WORK_WORDS or "draft a" in cleaned or "prepare a" in cleaned or "write a" in cleaned:
        return "work"

    # Work verbs anywhere in the text beat a question-word opening:
    # "Can you update the client?" is work, not a question.
    has_work_verb = any(w in cleaned for w in WORK_WORDS)
    if has_work_verb:
        return "work"

    if first_word in QUESTION_WORDS or cleaned.endswith("?"):
        return "question"

    return "question"

@dataclass
class AskAnswer:
    text: str
    sources: list[str]
    links: list[dict]
    agent: str | None = None
    confidence: str = "medium"

@dataclass
class Handoff:
    job: dict
    reason: str

def _suggested_agent(job_data: dict) -> str | None:
    router = Router()
    route_result = router.route(job_data)
    return route_result.agent if route_result and route_result.agent else None


def _build_question_prompt(question: str, registry, budget: TokenBudget, job: dict | None = None) -> tuple[str, str, list[str], list[dict], dict]:
    """The gather + memory prompt building for a question, shared by
    the single-model path and the squad path, so the squad answers
    the same question from the same records and the same system
    prompt. Returns (prompt, system_prompt, sources, links, job_data)."""
    job_data = dict(job or {})
    if "text" not in job_data:
        job_data["text"] = question

    account = _extract_account(job_data)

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

    task = f"Answer this question about the account using only the context below: {question}. Cite the source for each fact. If the context does not answer it, say so instead of guessing."
    prompt = _build_prompt("ask", context, task)

    system_prompt = "You are Ask Belay, the Q&A side of a sales co-pilot. Answer from the gathered records only, cite sources, and say unknown when the records do not say."

    return prompt, system_prompt, sources, links, job_data


def _answer_with_squad(question: str, registry, llm, budget: TokenBudget, job: dict | None = None) -> AskAnswer | None:
    """The squad path (v0.20.5). Returns an AskAnswer, or None when
    the squad cannot produce one: no models, Ollama unreachable,
    every spoke empty, or no sentence in >= 2 answers. The caller
    falls back to the single-model answer in all of those cases.
    Any exception inside the squad also returns None here; the ask
    path never crashes on squad mode."""
    try:
        prompt, system_prompt, sources, links, job_data = _build_question_prompt(
            question, registry, budget, job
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
    prompt, system_prompt, sources, links, job_data = _build_question_prompt(
        question, registry, budget, job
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
        confidence="medium"
    )

def handoff_to_draft(question: str, answer: AskAnswer, job: dict | None = None) -> Handoff:
    base_job = dict(job or {})
    base_job["text"] = question
    
    router = Router()
    route = router.route(base_job)
    
    account_val = base_job.get("account", "")
    if not account_val and answer:
        account_val = _extract_account(base_job)

    if route and route.agent:
        agent = route.agent
        job_dict = {
            "text": question,
            "account": account_val,
            "agent": agent,
            "ask_context": answer.text
        }
        return Handoff(job=job_dict, reason="Routed to %s: %s" % (agent, route.reason))
    else:
        job_dict = {
            "text": question,
            "account": account_val,
            "agent": "briefer",
            "ask_context": answer.text
        }
        return Handoff(job=job_dict, reason="No agent matched; draft as a briefer job.")

def ask(text: str, registry, llm, budget: TokenBudget, job: dict | None = None, squad: bool = False) -> tuple[str, AskAnswer | Handoff]:
    intent = classify_intent(text)
    if intent == "work":
        empty_answer = AskAnswer(text="", sources=[], links=[])
        return ("work", handoff_to_draft(text, empty_answer, job))
    else:
        answer = answer_question(text, registry, llm, budget, job, squad=squad)
        return ("question", answer)
