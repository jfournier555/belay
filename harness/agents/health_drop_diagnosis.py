"""The health-drop-diagnosis agent."""

from __future__ import annotations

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


_HEALTH_DROP_ESCALATION_WORDS = ("cancel", "churn", "leaving", "unacceptable", "escalat")


def _health_drop_causes(results, account):
    """Detect likely causes for the health drop, in priority order.

    Each returned dict has "cause" and "evidence" keys. Champion silence is
    intentionally skipped because it cannot be detected from a single gather.
    """
    causes = []

    cases = (results.get("salesforce_list_cases") or {}).get("cases", [])
    for c in cases:
        if c.get("priority") == "High" and str(c.get("status", "")).lower() != "closed":
            causes.append(
                {
                    "cause": "New high-priority support case",
                    "evidence": 'Case "%s"' % c.get("subject", "no subject"),
                }
            )
            break

    tickets = (results.get("zendesk_list_tickets") or {}).get("tickets", [])
    for t in tickets:
        if str(t.get("priority", "")).lower() == "high" and str(
            t.get("status", "")
        ).lower() == "open":
            causes.append(
                {
                    "cause": "New high-priority Zendesk ticket",
                    "evidence": 'Ticket "%s"' % t.get("subject", "no subject"),
                }
            )
            break

    for source_key in ("gmail_search_messages", "slack_search_messages"):
        messages = (results.get(source_key) or {}).get("matches", [])
        found = False
        for msg in messages:
            subject = msg.get("subject", "") or ""
            excerpt = msg.get("excerpt") or msg.get("body", "") or ""
            text = (subject + " " + excerpt).lower()
            if any(word in text for word in _HEALTH_DROP_ESCALATION_WORDS):
                quote = subject or excerpt or "no subject"
                causes.append(
                    {
                        "cause": "Escalation language in recent message",
                        "evidence": 'Message "%s"' % quote[:80],
                    }
                )
                found = True
                break
        if found:
            break

    return causes


def _health_drop_block(causes, previous, current):
    """Build the harness-computed health-drop section appended to the draft."""
    lines = ["Health drop (harness-computed): %s -> %s." % (previous, current)]
    if not causes:
        lines.append(
            "No cause found in the gathered records. Investigate next: check the last health review notes and ask the account owner what changed."
        )
        return "\n".join(lines)

    for cause in causes:
        label = cause["cause"]
        evidence = cause["evidence"]
        lines.append("- %s: %s" % (label, evidence))
        if label == "New high-priority support case":
            lines.append("Fix: resolve the case and confirm with the customer")
        elif label == "New high-priority Zendesk ticket":
            lines.append("Fix: clear the ticket and follow up")
        elif label == "Escalation language in recent message":
            lines.append("Fix: executive outreach within 24 hours")
        else:
            lines.append("Fix: investigate and address the underlying issue")
    return "\n".join(lines)


class HealthDropDiagnosisAgent(Agent):
    """Diagnoses why an account's health score dropped: traces the drop back to
    the signal that caused it and names the fix.
    """

    name = "health-drop-diagnosis"
    display_name = "Health Drop Diagnosis"
    description = (
        "Diagnoses why an account's health score dropped: traces the drop back to the signal that caused it and names the fix."
    )
    keywords = [
        "health drop",
        "health-drop",
        "health-drop-diagnosis",
        "health dropped",
        "health diagnosis",
        "diagnose health",
        "why did health drop",
        "score dropped",
    ]
    proof_checklist = [
        ProofItem(
            "Names the account",
            sources=["salesforce_get_account"],
        ),
        ProofItem(
            "States the health drop",
            keywords=["health drop"],
        ),
        ProofItem(
            "Names a cause or the next investigation",
            keywords=["cause"],
        ),
        ProofItem(
            "Draft carries source links",
            requires_links=True,
        ),
    ]
    required_sources = [
        RequiredSource('Account record', ('salesforce_get_account', 'hubspot_get_company'), 'Which account record should this be based on?'),
        RequiredSource('Open support records', ('salesforce_list_cases', 'zendesk_list_tickets'), 'What support records could explain the drop?'),
        RequiredSource('Engineering issues', ('linear_list_issues',), 'What engineering issues could explain the drop?'),
        RequiredSource('Recent customer signals', ('gmail_search_messages', 'gong_search_transcripts', 'slack_search_messages'), 'What changed in customer signals before the drop?'),
    ]

    def run(self, job, registry, llm, budget):
        account = _extract_account(job)
        previous = job.get("previous_health", "unknown")
        current = job.get("current_health", "unknown")
        calls = [
            ("salesforce_get_account", {"account": account}),
            ("salesforce_list_cases", {"account": account}),
            ("zendesk_list_tickets", {"organization": account}),
            ("linear_list_issues", {}),
            ("gmail_search_messages", {"query": account, "limit": 5}),
            ("gong_search_transcripts", {"query": account, "limit": 5}),
            ("slack_search_messages", {"query": account, "limit": 5}),
        ]
        context, sources, links, results = _gather_with_results(
            registry, calls, budget, job=job
        )
        memory_text = _memory_context(job, account, budget)
        if memory_text:
            context["memory"] = memory_text

        causes = _health_drop_causes(results, account)

        prompt = _build_prompt(
            self.name,
            context,
            "Draft a health-drop diagnosis for account %r. Health dropped from %r to %r. "
            "Cover: the drop, the most likely cause ranked by evidence, what changed since the last "
            "health check, and the fix for each cause. If no cause is supported by the records, "
            "say so and name what to investigate next. Do not guess a cause."
            % (account, previous, current),
        )
        system = (
            "You are the health drop diagnosis agent for a customer success team. "
            "Trace the health drop to its cause using only the evidence in the context. "
            "Never guess a cause the records do not support."
        )
        text = llm.complete(prompt, system=system)
        text = text + "\n\n" + _health_drop_block(causes, previous, current)
        return self._finish(
            Draft(
                text=text,
                agent=self.name,
                job=job,
                sources=sources,
                links=links,
                tokens_estimate=estimate_tokens(prompt) + estimate_tokens(text),
            ),
        )
