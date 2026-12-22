"""Tool registry: the single place agents get their tools.

A tool is a named function with a description, a JSON-schema parameter
spec, a handler, and an optional summary function. The registry is what
makes the harness model-agnostic and connector-agnostic: an agent calls a
tool by name, and does not care whether the implementation behind it is a
local function, a Salesforce MCP server, or a Slack MCP server.

Summary-first: registry.call() runs the handler, then shrinks the raw
result through the summarizer before returning it. The agent only ever sees
the summary. That is the low-token-use contract, enforced here, not left to
each agent to remember.

MCP note (v1.5.0): the connectors in connectors/ are real MCP servers
(FastMCP) exposing the same tool functions. In v1 the harness calls the
tool functions in-process, through this registry, so the demo runs without
spawning subprocesses. The harness-side MCP client (harness/mcp_client.py)
also speaks MCP over stdio/SSE to servers the user already runs, and
registers their tools here, namespaced by server, so an external tool is
just another registry tool with the same summary-first contract.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from .summarizer import summarize_tool_result
from .throttle import (
    RateLimiter,
    TTLCache,
    connector_limiter,
    gather_cache,
    register_cache,
)


@dataclass
class Tool:
    """One callable tool an agent can use.

    `write` marks a write tool (v1.3.0): one that changes a record in a
    connected system instead of reading it. Write tools are never
    called by an agent during gathering; the only caller is the
    approval-gated executor in harness/writeback.py, which runs them
    after a human approves the draft that carries them. The flag is
    what the executor checks before it calls anything.
    """

    name: str
    description: str
    parameters: dict = field(default_factory=dict)
    handler: Callable[..., dict] | None = None
    summarize: Callable[[dict], dict] | None = None
    write: bool = False

    def run(self, **kwargs) -> dict:
        """Invoke the handler and return the summary form of its result."""
        if self.handler is None:
            raise RuntimeError("Tool %r has no handler." % self.name)
        raw = self.handler(**kwargs)
        if not isinstance(raw, dict):
            raw = {"value": raw}
        if self.summarize is not None:
            return self.summarize(raw)
        return summarize_tool_result(raw)


class ToolRegistry:
    """Holds the tools agents may call, by name.

    `crm` is which CRM the agents gather from: "salesforce" (default),
    "hubspot", or "csv". It is set by build_registry() from the config:
    HubSpot when it is configured and Salesforce is not; CSV when a CSV
    accounts file is configured and neither Salesforce nor HubSpot is.
    A registry built directly (as in the tests) defaults to Salesforce,
    so the demo is unchanged.
    """

    def __init__(
        self,
        crm: str = "salesforce",
        limiter: RateLimiter | None = None,
        cache: TTLCache | None = None,
    ) -> None:
        self._tools: dict[str, Tool] = {}
        self.crm = crm
        # v0.20.7 hardening: every tool call passes the
        # per-connector rate limiter, and read-tool results are
        # cached for the gather TTL. Both default from the
        # environment (harness/throttle.py); tests inject fakes.
        self.limiter = limiter if limiter is not None else connector_limiter()
        self.cache = cache if cache is not None else gather_cache()
        register_cache(self.cache)

    def register(self, tool: Tool) -> None:
        """Register a tool. Re-registering the same name replaces it."""
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool:
        """Return the tool with this name, or raise KeyError."""
        try:
            return self._tools[name]
        except KeyError:
            raise KeyError("Unknown tool: %r" % name) from None

    def list_tools(self) -> list[Tool]:
        """All registered tools, sorted by name."""
        return [self._tools[k] for k in sorted(self._tools)]

    def describe(self) -> list[dict]:
        """Name + description for every tool, for prompts and debugging."""
        return [
            {"name": t.name, "description": t.description}
            for t in self.list_tools()
        ]

    def call(self, name: str, **kwargs) -> dict:
        """Call a tool by name and return its summary form.

        Read tools: a fresh cache hit returns without touching the
        connector (or its rate budget); a miss takes a rate-limit
        token for the connector, calls, and caches the summary.
        Write tools are never cached and always take a token: a
        write must reach the system, and a loop of writes is
        exactly what the limiter exists to slow down. Cache
        invalidation happens on approval/writeback
        (throttle.invalidate_gather_caches) and on TTL expiry.
        """
        tool = self.get(name)
        connector = name.split("_", 1)[0] if "_" in name else name
        cache_key = None
        if not tool.write:
            try:
                cache_key = (name, tuple(sorted(kwargs.items())))
                hash(cache_key)
            except TypeError:
                cache_key = None  # unhashable args: never cached
            if cache_key is not None:
                hit = self.cache.get(cache_key)
                if hit is not None:
                    return hit
        self.limiter.acquire(connector)
        result = tool.run(**kwargs)
        if cache_key is not None:
            self.cache.put(cache_key, result)
        return result

    def invalidate_cache(self) -> int:
        """Drop this registry's cached gathered context."""
        return self.cache.invalidate()
