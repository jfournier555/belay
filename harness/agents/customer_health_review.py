"""The customer-health-review agent."""

from __future__ import annotations

from datetime import date, datetime

from ..summarizer import estimate_tokens

from .core import (
    Agent,
    Draft,
    ProofItem,
    RequiredSource,
    _build_prompt,
    _extract_account,
    _gather_with_results,
    _memory_context,
)


def _items(results, tool):
    if not isinstance(results, dict):
        return []
    raw = results.get(tool)
    if raw is None:
        return []
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict):
        for key in (
            "items",
            "records",
            "results",
            "data",
            "messages",
            "tickets",
            "cases",
            "opportunities",
        ):
            value = raw.get(key)
            if isinstance(value, list):
                return value
        if any(k in raw for k in ("subject", "priority", "status", "type", "close_date", "name")):
            return [raw]
    return []


def _text(value) -> str:
    return "" if value is None else str(value)


def _lower(value) -> str:
    return _text(value).strip().lower()


def _subject(item) -> str:
    if isinstance(item, dict):
        for key in ("subject", "name", "title", "id"):
            value = item.get(key)
            if value:
                return _text(value)
    return "untitled"


def _age_days(item):
    if not isinstance(item, dict):
        return None
    for key in ("age_days", "ageDays"):
        value = item.get(key)
        if value is not None:
            try:
                return int(value)
            except (TypeError, ValueError):
                pass
    for key in ("created_date", "created_at", "created", "opened_at", "createdDate"):
        value = item.get(key)
        if not value:
            continue
        try:
            if isinstance(value, datetime):
                created = value.date()
            elif isinstance(value, date):
                created = value
            else:
                created = datetime.fromisoformat(str(value).replace("Z", "+00:00")).date()
            return (date.today() - created).days
        except (TypeError, ValueError):
            continue
    return None


def _has_escalation(item) -> bool:
    terms = ("cancel", "churn", "leaving", "unacceptable", "escalat")
    if isinstance(item, dict):
        parts = [
            item.get("subject"),
            item.get("excerpt"),
            item.get("snippet"),
            item.get("body"),
            item.get("text"),
            item.get("message"),
            item.get("preview"),
        ]
    else:
        parts = [item]
    blob = " ".join(_text(part) for part in parts if part).lower()
    return any(term in blob for term in terms)


def _health_score(results, account) -> tuple[int, str, list[str]]:
    score = 100
    deductions: list[str] = []

    for item in _items(results, "salesforce_list_cases"):
        if not isinstance(item, dict):
            continue
        priority = _lower(item.get("priority"))
        status = _lower(item.get("status"))
        subject = _subject(item)
        if priority == "high" and status != "closed":
            score -= 25
            deductions.append("-25: open high-priority case '%s'" % subject)
        if priority == "medium" and status != "closed":
            age = _age_days(item)
            if age is not None and age > 7:
                score -= 15
                deductions.append("-15: stale medium case '%s'" % subject)

    for item in _items(results, "zendesk_list_tickets"):
        if not isinstance(item, dict):
            continue
        priority = _lower(item.get("priority"))
        status = _lower(item.get("status"))
        subject = _subject(item)
        if priority == "high" and status == "open":
            score -= 25
            deductions.append("-25: open high-priority ticket '%s'" % subject)
        if priority == "medium" and status == "open":
            age = _age_days(item)
            if age is not None and age > 7:
                score -= 15
                deductions.append("-15: stale medium ticket '%s'" % subject)

    escalation = False
    for tool in ("gmail_search_messages", "slack_search_messages"):
        for item in _items(results, tool):
            if _has_escalation(item):
                escalation = True
                break
        if escalation:
            break
    if escalation:
        score -= 20
        deductions.append("-20: escalation language in recent messages")

    today = date.today()
    for item in _items(results, "salesforce_list_opportunities"):
        if not isinstance(item, dict):
            continue
        if _lower(item.get("type") or item.get("opportunity_type")) != "renewal":
            continue
        if _lower(item.get("stage")) == "closed won":
            continue
        close_date = _text(item.get("close_date"))
        try:
            close = datetime.strptime(close_date, "%Y-%m-%d").date()
        except (TypeError, ValueError):
            continue
        days_until_close = (close - today).days
        if 0 <= days_until_close <= 30:
            score -= 10
            name = _text(item.get("name") or item.get("opportunity_name") or _subject(item))
            deductions.append("-10: renewal '%s' closes soon and is not won" % name)

    score = max(0, score)
    if score >= 80:
        band = "green"
    elif score >= 50:
        band = "yellow"
    else:
        band = "red"
    return score, band, deductions


def _health_review_block(score, band, deductions) -> str:
    lines = ["Health review (harness-computed): score %s/100, band %s." % (score, band)]
    lines.extend(deductions)
    if not deductions:
        lines.append("Next actions: No actions needed; the account is healthy.")
        return "\n".join(lines)

    actions: list[str] = []
    seen: set[str] = set()
    for deduction in deductions:
        if "open high-priority case" in deduction or "open high-priority ticket" in deduction:
            kind = "high-priority"
            action = "resolve it and confirm with the customer"
        elif "stale medium" in deduction:
            kind = "stale-medium"
            action = "clear it or escalate it"
        elif "escalation language" in deduction:
            kind = "escalation"
            action = "executive outreach within 24 hours"
        elif "renewal" in deduction:
            kind = "renewal"
            action = "confirm the renewal date with the champion"
        else:
            continue
        if kind not in seen:
            seen.add(kind)
            actions.append("- %s" % action)

    lines.append("Next actions:")
    lines.extend(actions)
    return "\n".join(lines)


class CustomerHealthReviewAgent(Agent):
    name = "customer-health-review"
    display_name = "Customer Health Review"
    description = "Runs a periodic health review on an account: scores it, flags what changed since the last review, and names the next actions."
    keywords = ["health review", "customer-health-review", "customer health review", "health check", "health score", "review health", "account health"]
    proof_checklist = [
        ProofItem("Names the account", sources=["salesforce_get_account"]),
        ProofItem("States the health score", keywords=["health review"]),
        ProofItem("States the health band", keywords=["band"]),
        ProofItem("Draft carries source links", requires_links=True),
    ]
    required_sources = [
        RequiredSource('Account record', ('salesforce_get_account', 'hubspot_get_company'), 'Which account record should this be based on?'),
        RequiredSource('Open support records', ('salesforce_list_cases', 'zendesk_list_tickets'), 'What support records are open on this account?'),
        RequiredSource('Opportunities', ('salesforce_list_opportunities',), 'What renewal or expansion is in flight?'),
        RequiredSource('Recent customer signals', ('gmail_search_messages', 'gong_search_transcripts', 'slack_search_messages'), 'What has the customer said recently?'),
    ]

    def run(self, job, registry, llm, budget):
        account = _extract_account(job)
        calls = [
            ("salesforce_get_account", {"account": account}),
            ("salesforce_list_opportunities", {"account": account}),
            ("salesforce_list_cases", {"account": account}),
            ("zendesk_list_tickets", {"organization": account}),
            ("linear_list_issues", {}),
            ("gmail_search_messages", {"query": account, "limit": 5}),
            ("gong_search_transcripts", {"query": account, "limit": 5}),
            ("slack_search_messages", {"query": account, "limit": 5}),
        ]
        context, sources, links, results = _gather_with_results(registry, calls, budget, job=job)
        memory_text = _memory_context(job, account, budget)
        if memory_text:
            context["memory"] = memory_text
        score, band, deductions = _health_score(results, account)
        prompt = _build_prompt(self.name, context, "Draft a health review for account %r. Cover: the score and band, what changed since the last review, the strongest and weakest areas, and the next actions. Never invent a figure the records do not support." % account)
        system = "You are the customer health review agent for a customer success team. Score the account from the evidence, flag what changed, and name the next actions. Never invent a figure the records do not support."
        text = llm.complete(prompt, system=system)
        text = text + "\n\n" + _health_review_block(score, band, deductions)
        return self._finish(Draft(text=text, agent=self.name, job=job, sources=sources, links=links, tokens_estimate=estimate_tokens(prompt) + estimate_tokens(text)))
