"""Belay as an MCP server.

Exposes the harness itself as MCP tools over stdio, so any MCP-capable
client can call Belay's agents: list them, run one for an account, and
work the approval queue. Agent runs draft into the approval queue only;
nothing executes until a human approves the draft, exactly as the CLI
does. A write draft executes only through the approval choke point,
once per op, after approval.

Run it:
    python -m harness.mcp_server
    belay mcp

It speaks MCP over stdio. Configure credentials with the same env vars
as the harness. Without credentials it serves stub data, same as the
in-process tools with --stub (HARNESS_STUB=1 forces stub mode).

Requires: pip install -r requirements.txt (mcp>=1.0,<2)

Approval auth: approve/reject are the only tools that can execute
writes, so they carry a minimal stdio-appropriate control. Set
BELAY_MCP_APPROVAL_TOKEN in the server environment and callers must
pass the same value as the `approval_token` argument to
belay_approve_draft / belay_reject_draft (constant-time compared).
When the env var is unset, approvals still work (existing clients
do not break) but every approval decision prints a loud
unauthenticated warning to stderr. List/run are unchanged: they
only read and draft into the queue. The token is a shared secret
between the human's client configuration and this server; treat it
like a password and do not put it in prompts or transcripts.
"""

from __future__ import annotations

import hmac
import os
import sys

from mcp.server.fastmcp import FastMCP

from harness import AGENTS, AccountMemory, ApprovalQueue, Config, EscalationStore
from harness.audit import AuditLog
from harness.run import build_registry, execute_job
from harness.writeback import execute_writes, parse_change_spec

mcp = FastMCP("belay")

APPROVAL_TOKEN_ENV = "BELAY_MCP_APPROVAL_TOKEN"


def _check_approval_auth(approval_token: str | None) -> None:
    """Gate an approve/reject decision.

    When BELAY_MCP_APPROVAL_TOKEN is set in the server environment,
    the caller must present the same value as `approval_token`
    (constant-time compare); a missing or wrong token raises
    ValueError and the draft stays pending. When it is unset,
    enforcement is opt-in so existing clients keep working, but
    the decision is unauthenticated and says so loudly on stderr
    (stdout is the MCP channel and stays clean)."""
    expected = os.environ.get(APPROVAL_TOKEN_ENV)
    if not expected:
        print(
            "WARNING: Belay MCP approval decided WITHOUT "
            "authentication: %s is not set, so any MCP client that "
            "can reach this server can approve drafts and execute "
            "writes. Set %s in the server environment and pass the "
            "same value as approval_token to belay_approve_draft / "
            "belay_reject_draft to require it."
            % (APPROVAL_TOKEN_ENV, APPROVAL_TOKEN_ENV),
            file=sys.stderr,
        )
        return
    if not approval_token or not hmac.compare_digest(
        str(approval_token), expected
    ):
        raise ValueError(
            "Approval denied: a valid approval_token is required "
            "(%s is set on the server). The draft was not decided."
            % APPROVAL_TOKEN_ENV
        )


def _queue(config: Config) -> ApprovalQueue:
    """The approval queue with memory and escalations attached, so
    decisions through the server are recorded exactly as the CLI
    records them."""
    return ApprovalQueue(
        config.approvals_file,
        memory=AccountMemory(config.memory_file),
        escalations=EscalationStore(config.escalations_file),
        audit=AuditLog(config.audit_file),
        audit_actor="mcp",
    )


def list_agents() -> dict:
    """The twenty-eight agents, one line each."""
    return {
        "agents": [
            {
                "name": name,
                "display_name": AGENTS[name].display_name,
                "description": AGENTS[name].description,
                "implemented": bool(AGENTS[name].implemented),
            }
            for name in sorted(AGENTS)
        ]
    }


def run_agent(
    config: Config | None = None,
    agent: str = "",
    account: str = "",
    text: str | None = None,
    changes: list[str] | None = None,
    stub: bool = False,
    hourly_rate: float | None = None,
    hours_saved: float | None = None,
) -> dict:
    """Run one agent for an account and queue the draft.

    The same execution path as `belay run`: the router picks the agent
    (explicit here), the agent gathers and drafts, the draft goes into
    the approval queue as pending. Nothing is sent anywhere. Returns
    the draft id, so the caller can approve it with approve_draft.
    `changes` is the salesforce-updater change specs, same forms as
    `run --change`; a bad spec fails before the agent runs."""
    config = config or Config.from_env()
    if stub:
        config.stub_mode = True
    if not agent:
        raise ValueError("run_agent needs an agent name; see list_agents.")
    if not account:
        raise ValueError("run_agent needs an account name or id.")
    job: dict = {
        "agent": agent,
        "account": account,
        "text": text or account,
    }
    if changes:
        specs = []
        for raw in changes:
            try:
                specs.append(parse_change_spec(raw))
            except ValueError as exc:
                raise ValueError("Bad change spec %r: %s" % (raw, exc)) from exc
        job["changes"] = specs
    if hourly_rate is not None:
        job["hourly_rate"] = hourly_rate
        job["hourly_rate_source"] = "MCP run_agent"
    if hours_saved is not None:
        job["hours_saved"] = hours_saved
    try:
        item, draft, routed_agent, route = execute_job(config, job)
    except ValueError as exc:
        raise ValueError("Routing failed: %s" % exc) from exc
    except NotImplementedError as exc:
        raise ValueError("Agent error: %s" % exc) from exc
    return {
        "draft_id": item.id,
        "agent": routed_agent.name,
        "route": route.reason,
        "status": item.status,
        "sources": list(draft.sources),
        "links": list(draft.links),
        "proof_failures": [
            {"label": p.get("label"), "detail": p.get("detail")}
            for p in (draft.proof or [])
            if not p.get("passed")
        ],
        "tokens_estimate": draft.tokens_estimate,
    }


def list_approvals(config: Config | None = None) -> dict:
    """Pending drafts in the approval queue, oldest first."""
    config = config or Config.from_env()
    queue = _queue(config)
    return {
        "pending": [
            {
                "id": item.id,
                "agent": item.agent,
                "status": item.status,
                "created_at": item.created_at,
                "sources": list(item.sources),
                "has_writes": bool(item.writes),
            }
            for item in queue.list_pending()
        ]
    }


def approve_draft(
    config: Config | None = None,
    item_id: str = "",
    note: str | None = None,
    approval_token: str | None = None,
) -> dict:
    """Approve a draft. A read-only draft just leaves the queue; a
    write draft executes its plan through the approval choke point,
    exactly once per op, and the results are recorded on the item.
    This is the same decision the CLI and the dashboard make.
    When BELAY_MCP_APPROVAL_TOKEN is set on the server,
    `approval_token` must match it or the approval is denied."""
    _check_approval_auth(approval_token)
    config = config or Config.from_env()
    queue = _queue(config)
    try:
        item = queue.approve(item_id, note=note)
    except KeyError as exc:
        raise ValueError("Unknown approval item: %r" % item_id) from exc
    execution: list[dict] = []
    if item.writes:
        registry = build_registry(config)
        execution = execute_writes(queue, registry, item)
    return {
        "id": item.id,
        "agent": item.agent,
        "status": item.status,
        "writes": len(item.writes),
        "execution": execution,
    }


def reject_draft(
    config: Config | None = None,
    item_id: str = "",
    note: str | None = None,
    approval_token: str | None = None,
) -> dict:
    """Reject a draft. It stays in the file as a record, and the
    decision is recorded as memory for the account. When
    BELAY_MCP_APPROVAL_TOKEN is set on the server, `approval_token`
    must match it or the rejection is denied."""
    _check_approval_auth(approval_token)
    config = config or Config.from_env()
    queue = _queue(config)
    try:
        item = queue.reject(item_id, note=note)
    except KeyError as exc:
        raise ValueError("Unknown approval item: %r" % item_id) from exc
    return {"id": item.id, "agent": item.agent, "status": item.status}


@mcp.tool()
def belay_list_agents() -> dict:
    """List Belay's twenty-eight agents with a one-line description each.
    Call this first to see what an agent run can do."""
    return list_agents()


@mcp.tool()
def belay_run_agent(
    agent: str,
    account: str,
    text: str | None = None,
    changes: list[str] | None = None,
    stub: bool = False,
    hourly_rate: float | None = None,
    hours_saved: float | None = None,
) -> dict:
    """Run one Belay agent for an account and queue the draft. Takes the
    agent name (see belay_list_agents), the account name or id, and
    optional free text for the job. The draft goes into the approval
    queue as pending; nothing is sent anywhere until a human approves
    it with belay_approve_draft. `changes` is only for
    salesforce-updater, same forms as the CLI --change flag."""
    return run_agent(
        agent=agent,
        account=account,
        text=text,
        changes=changes,
        stub=stub,
        hourly_rate=hourly_rate,
        hours_saved=hours_saved,
    )


@mcp.tool()
def belay_list_approvals() -> dict:
    """List the drafts waiting for a human decision in Belay's approval
    queue, oldest first."""
    return list_approvals()


@mcp.tool()
def belay_approve_draft(
    item_id: str,
    note: str | None = None,
    approval_token: str | None = None,
) -> dict:
    """Approve a draft from Belay's approval queue. A read-only draft
    just leaves the queue; a write draft executes its plan, exactly
    once per op, and the results come back in the response. If the
    server was started with BELAY_MCP_APPROVAL_TOKEN set, pass the
    same secret as approval_token; without it the approval is
    denied and the draft stays pending."""
    return approve_draft(
        item_id=item_id, note=note, approval_token=approval_token
    )


@mcp.tool()
def belay_reject_draft(
    item_id: str,
    note: str | None = None,
    approval_token: str | None = None,
) -> dict:
    """Reject a draft from Belay's approval queue. It stays on file as
    a record. If the server was started with
    BELAY_MCP_APPROVAL_TOKEN set, pass the same secret as
    approval_token; without it the rejection is denied."""
    return reject_draft(
        item_id=item_id, note=note, approval_token=approval_token
    )


def main() -> int:
    """Serve Belay as an MCP server over stdio. Blocks until the client
    disconnects (Ctrl-C)."""
    if not os.environ.get(APPROVAL_TOKEN_ENV):
        print(
            "WARNING: Belay MCP approvals are UNAUTHENTICATED: %s is "
            "not set, so any MCP client that can reach this server "
            "can approve drafts and execute writes. Set %s in the "
            "server environment to require an approval_token on "
            "belay_approve_draft / belay_reject_draft."
            % (APPROVAL_TOKEN_ENV, APPROVAL_TOKEN_ENV),
            file=sys.stderr,
        )
    mcp.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
