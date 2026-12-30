"""The procurement-navigator agent (v0.20.11 Phase C, roster 32).

Maps the buying path for a renewal or expansion: budget owner,
security review, legal, signature. Stages are harness-checked
against the gathered record; a stage with no evidence is an
open unknown with the question to ask, never assumed cleared.
Approval-first draft, like every agent.
"""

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

_STAGES = (
    ("Budget", ("budget", "approved spend", "po number", "purchase order")),
    ("Security review", ("security review", "soc 2", "questionnaire",
                         "infosec")),
    ("Legal", ("legal", "redline", "msa", "dpa", "terms")),
    ("Signature", ("signature", "signatory", "docusign", "signed")),
)


def _procurement_block(results) -> str:
    """Harness-computed buying path: each stage evidenced or open."""
    account = results.get("salesforce_get_account") or {}
    opps = (results.get("salesforce_list_opportunities") or {}).get(
        "opportunities", []
    ) or []
    text = " ".join(
        str(v) for v in account.values() if isinstance(v, (str, int, float))
    ).lower()
    contacts = account.get("contacts") or []
    lines = ["Procurement path (harness-computed):"]
    for stage, words in _STAGES:
        hit = next((w for w in words if w in text), None)
        if hit:
            lines.append(
                "- %s: evidence on record (%r). Confirm it is "
                "current for this purchase, not a prior one."
                % (stage, hit)
            )
        else:
            lines.append(
                "- %s: no evidence gathered. Ask who owns this "
                "step and what it needs; do not assume cleared."
                % stage
            )
    names = [
        str(c.get("name") or "unnamed") if isinstance(c, dict) else str(c)
        for c in contacts
    ]
    lines.append(
        "- Contacts on record: %s."
        % (", ".join(names) if names else
           "none gathered; name the budget owner before quoting dates")
    )
    lines.append(
        "- Open opportunities on this path: %d. Sequence the "
        "stages backward from the renewal date; legal and "
        "security run in parallel, signature last." % len(opps)
    )
    return "\n".join(lines)


class ProcurementNavigatorAgent(Agent):
    """Maps budget, security, legal, and signature path."""

    name = "procurement-navigator"
    display_name = "Procurement Navigator"
    description = (
        "Maps the buying path: budget owner, security review, "
        "legal, and signature, evidenced stage by stage."
    )
    keywords = [
        "procurement", "security review path", "legal review",
        "buying process", "budget approval path",
    ]
    proof_checklist = [
        ProofItem("Names the account", sources=["salesforce_get_account"]),
        ProofItem("Maps budget stage", keywords=["budget"]),
        ProofItem("Maps legal stage", keywords=["legal"]),
        ProofItem("Draft carries source links", requires_links=True),
    ]
    required_sources = [
        RequiredSource(
            "Account record",
            ("salesforce_get_account", "hubspot_get_company"),
            "Which account record holds the buying contacts?",
        ),
        RequiredSource(
            "Opportunities",
            ("salesforce_list_opportunities",),
            "What purchase is moving through procurement?",
        ),
        RequiredSource(
            "Customer email",
            ("gmail_search_messages",),
            "Where did procurement, legal, or security last reply?",
        ),
    ]

    def run(self, job, registry, llm, budget):
        account = _extract_account(job)
        calls = [
            ("salesforce_get_account", {"account": account}),
            ("salesforce_list_opportunities", {"account": account}),
            ("gmail_search_messages", {"query": account, "limit": 5}),
        ]
        context, sources, links, results = _gather_with_results(
            registry, calls, budget, job=job
        )
        memory_text = _memory_context(job, account, budget)
        if memory_text:
            context["memory"] = memory_text
        prompt = _build_prompt(
            self.name, context,
            "Draft a procurement path for account %r: budget "
            "owner, security review, legal, signature, in order, "
            "with the owner and next step per stage. A stage "
            "with no evidence is an unknown to ask about."
            % account,
        )
        system = (
            "You map procurement paths for a customer success "
            "team. Evidence per stage, unknowns named, no stage "
            "assumed cleared."
        )
        text = llm.complete(prompt, system=system)
        text = text + "\n\n" + _procurement_block(results)
        return self._finish(Draft(
            text=text, agent=self.name, job=job, sources=sources,
            links=links,
            tokens_estimate=estimate_tokens(prompt) + estimate_tokens(text),
        ))
