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
"""

from __future__ import annotations

from mcp.server.fastmcp import FastMCP

from harness import AGENTS, AccountMemory, ApprovalQueue, Config, EscalationStore
from harness.run import build_registry, execute_job
from harness.writeback import execute_writes, parse_change_spec

mcp = FastMCP("belay")


def _queue(config: Config) -> ApprovalQueue:
    """The approval queue with memory and escalations attached, so
    decisions through the server are recorded exactly as the CLI
    records them."""
    return ApprovalQueue(
        config.approvals_file,
        memory=AccountMemory(config.memory_file),
        escalations=EscalationStore(config.escalations_file),
    )


def list_agents() -> dict:
    """The twenty-two agents, one line each."""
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
    config: Config | None = None, item_id: str = "", note: str | None = None
) -> dict:
    """Approve a draft. A read-only draft just leaves the queue; a
    write draft executes its plan through the approval choke point,
    exactly once per op, and the results are recorded on the item.
    This is the same decision the CLI and the dashboard make."""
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
    config: Config | None = None, item_id: str = "", note: str | None = None
) -> dict:
    """Reject a draft. It stays in the file as a record, and the
    decision is recorded as memory for the account."""
    config = config or Config.from_env()
    queue = _queue(config)
    try:
        item = queue.reject(item_id, note=note)
    except KeyError as exc:
        raise ValueError("Unknown approval item: %r" % item_id) from exc
    return {"id": item.id, "agent": item.agent, "status": item.status}


@mcp.tool()
def belay_list_agents() -> dict:
    """List Belay's twenty-two agents with a one-line description each.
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
def belay_approve_draft(item_id: str, note: str | None = None) -> dict:
    """Approve a draft from Belay's approval queue. A read-only draft
    just leaves the queue; a write draft executes its plan, exactly
    once per op, and the results come back in the response."""
    return approve_draft(item_id=item_id, note=note)


@mcp.tool()
def belay_reject_draft(item_id: str, note: str | None = None) -> dict:
    """Reject a draft from Belay's approval queue. It stays on file as
    a record."""
    return reject_draft(item_id=item_id, note=note)


def main() -> int:
    """Serve Belay as an MCP server over stdio. Blocks until the client
    disconnects (Ctrl-C)."""
    mcp.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
