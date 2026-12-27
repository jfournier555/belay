"""The renewal-desk agent."""

from __future__ import annotations

from ..summarizer import TokenBudget, estimate_tokens

from .core import (
    Agent,
    Draft,
    ProofItem,
    RequiredSource,
    _build_prompt,
    _extract_account,
    _gather,
    _memory_context,
)


class RenewalDeskAgent(Agent):
    """Drafts a renewal plan for an account.

    Gathers: account health, open renewal opportunity, open support cases,
    recent Slack signals, recent email threads, and open engineering
    issues. Drafts: account health, risks, next steps, and a message to
    the customer. The CRM it gathers from is the registry's `crm`:
    Salesforce by default, HubSpot when HubSpot is configured and
    Salesforce is not. The proof checklist follows the CRM.
    """

    name = "renewal-desk"
    display_name = "Renewal Desk"
    description = (
        "Drafts a renewal plan for an account: health, risks, next steps."
    )
    keywords = [
        "renewal",
        "renew",
        "churn",
        "expire",
        "contract",
        "save",
        "at-risk",
        "at risk",
    ]
    proof_checklist = [
        ProofItem(
            "Names the open renewal opportunity",
            sources=["salesforce_list_opportunities"],
        ),
        ProofItem(
            "Names open support cases",
            sources=["salesforce_list_cases"],
        ),
        ProofItem(
            "Cites email threads",
            sources=["gmail_search_messages"],
        ),
        ProofItem(
            "Cites open engineering issues",
            sources=["linear_list_issues"],
        ),
        ProofItem("Covers account health", keywords=["health"]),
        ProofItem("Lists next steps", keywords=["step"]),
        ProofItem(
            "Draft carries source links",
            requires_links=True,
        ),
    ]
    hubspot_proof_checklist = [
        ProofItem(
            "Names the open renewal deal",
            sources=["hubspot_list_deals"],
        ),
        ProofItem(
            "Names open support tickets",
            sources=["hubspot_list_tickets"],
        ),
        ProofItem(
            "Cites email threads",
            sources=["gmail_search_messages"],
        ),
        ProofItem(
            "Cites open engineering issues",
            sources=["linear_list_issues"],
        ),
        ProofItem("Covers account health", keywords=["health"]),
        ProofItem("Lists next steps", keywords=["step"]),
        ProofItem(
            "Draft carries source links",
            requires_links=True,
        ),
    ]
    # Required-inputs contract (v0.20.10), CRM-agnostic: each
    # input names its Salesforce and HubSpot forms, so the same
    # contract holds on either CRM path. A missing renewal
    # opportunity is an unknown question, never an invented date
    # or amount.
    required_sources = [
        RequiredSource(
            "Account record",
            ("salesforce_get_account", "hubspot_get_company"),
            "Which account record should this renewal plan be based on?",
        ),
        RequiredSource(
            "Open renewal opportunity",
            ("salesforce_list_opportunities", "hubspot_list_deals"),
            "What is the open renewal opportunity: amount, stage, "
            "and close date?",
        ),
        RequiredSource(
            "Open support cases",
            ("salesforce_list_cases", "hubspot_list_tickets"),
            "What support cases are open on this account?",
        ),
        RequiredSource(
            "Customer messages",
            ("gmail_search_messages", "slack_search_messages"),
            "What has the customer said recently about the renewal?",
        ),
        RequiredSource(
            "Open engineering issues",
            ("linear_list_issues",),
            "What engineering issues are open that could block "
            "the renewal?",
        ),
    ]

    def run(self, job, registry, llm, budget):
        account = _extract_account(job)
        if getattr(registry, "crm", "salesforce") == "hubspot":
            calls = [
                ("hubspot_get_company", {"company": account}),
                ("hubspot_list_deals", {"company": account}),
                ("hubspot_list_tickets", {"company": account}),
            ]
            checklist = self.hubspot_proof_checklist
        else:
            calls = [
                ("salesforce_get_account", {"account": account}),
                ("salesforce_list_opportunities", {"account": account}),
                ("salesforce_list_cases", {"account": account}),
            ]
            checklist = self.proof_checklist
        calls.append(("slack_search_messages", {"query": account, "limit": 5}))
        calls.append(("gmail_search_messages", {"query": account, "limit": 5}))
        calls.append(("linear_list_issues", {}))
        context, sources, links = _gather(registry, calls, budget, job=job)
        memory_text = _memory_context(job, account, budget)
        if memory_text:
            context["memory"] = memory_text
        prompt = _build_prompt(
            self.name,
            context,
            "Draft a renewal plan for account %r. Cover: account health, "
            "the open renewal opportunity, open support cases, open "
            "engineering issues, any risk signals from Slack and email, "
            "and the next three steps with owners." % account,
        )
        system = (
            "You are the renewal desk for a customer success team. "
            "You draft renewal plans. Be direct, name the risks, and do "
            "not invent numbers that are not in the context."
        )
        text = llm.complete(prompt, system=system)
        return self._finish(
            Draft(
                text=text,
                agent=self.name,
                job=job,
                sources=sources,
                links=links,
                tokens_estimate=estimate_tokens(prompt) + estimate_tokens(text),
                gathered_inputs=[
                    key for key in ("memory",) if key in context
                ],
            ),
            checklist=checklist,
        )
