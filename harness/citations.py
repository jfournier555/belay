"""Cited RAG: numbered gathered records, [Sn] citations, verification.

Every context entry the prompt builder puts in front of the model
(gathered connector records, memory, prior drafts, computed
figures) is numbered [S1], [S2], ... in prompt order. The prompt
instructs the model to cite [Sn] for every factual claim taken
from a numbered entry. After drafting, the verifier checks the
citations actually in the text:

- unresolvable: a citation [Sn] with no numbered entry behind it
  (n past the entry count) is flagged by name;
- uncited: a quantified claim (a sentence carrying a number, the
  claims a reviewer most needs to check) with no citation in the
  same sentence is flagged, as is a draft with no citations at
  all when records were gathered.

This is a flag for the human reviewer, integrated with the proof
checklist, never a block: the draft still queues either way, same
as every other proof item. There is no embedding or vector layer:
numbering is deterministic, in prompt order, and the citation map
(entry name, deep link when the gather step produced one for that
entry) is stored with the draft so the dashboard can render [Sn]
as a link to the source record.

How the map travels: _build_prompt is the single choke point every
agent and the ask path build prompts through, but its return value
is the prompt string the agents already consume. The map is
recorded in a contextvar scoped to the job's execution context;
Agent._finish (and the ask verifier) read it back and attach it to
the draft. An explicit Draft.citations always wins, and a recorded
map is only used when it overlaps the draft's own sources, so a
stale map from a previous job in the same thread is never attached
to an unrelated draft.

Stub drafts are not citation-checked: the stub echoes the gathered
context, it does not write prose, so flagging its lines would be
noise. The proof item says so plainly instead of passing silently.
"""

from __future__ import annotations

import contextvars
import re

CITATION_RE = re.compile(r"\[S(\d+)\]")

_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")

# The stub's debug-context marker (harness/llm.py). Everything
# after it is the echoed context, not draft prose.
_STUB_CONTEXT_MARKER = "--- Full context (debug) ---"

_current: contextvars.ContextVar[list[dict] | None] = contextvars.ContextVar(
    "belay_prompt_citations", default=None
)


def citation_id(index: int) -> str:
    """The citation label for the index-th context entry (1-based)."""
    return "S%d" % index


def build_citations(
    entry_names: list[str], links: list[dict] | None = None
) -> list[dict]:
    """The citation map for a list of context entry names, in
    order. Each entry carries its name and, when a gathered deep
    link was stamped with that entry as its source, the first such
    link's label and URL (a tool that returned several records
    keeps all of them in the draft's link list)."""
    citations = []
    for index, name in enumerate(entry_names or [], start=1):
        entry = {"id": citation_id(index), "source": str(name)}
        for link in links or []:
            if link.get("source") == entry["source"] and link.get("url"):
                entry["label"] = link.get("label", "")
                entry["url"] = link["url"]
                break
        citations.append(entry)
    return citations


def record_prompt_citations(entry_names: list[str]) -> list[dict]:
    """Record the citation map for the prompt just built, in this
    execution context. Returns the map (without link URLs; links
    are attached when the draft is finished, from its own link
    list)."""
    citations = build_citations(list(entry_names or []))
    _current.set(citations)
    return citations


def current_citations() -> list[dict]:
    """The citation map recorded for the most recent prompt in
    this execution context, or empty when none was built."""
    return list(_current.get() or [])


def attach_links(citations: list[dict], links: list[dict]) -> list[dict]:
    """Fill in deep-link label/URL on citation entries from the
    draft's gathered links (stamped with their source entry at
    gather time). Returns new dicts; inputs are not mutated."""
    by_source: dict[str, dict] = {}
    for link in links or []:
        source = link.get("source")
        if source and source not in by_source and link.get("url"):
            by_source[source] = link
    attached = []
    for entry in citations or []:
        entry = dict(entry)
        link = by_source.get(entry.get("source"))
        if link and not entry.get("url"):
            entry["label"] = link.get("label", "")
            entry["url"] = link["url"]
        attached.append(entry)
    return attached


def find_citations(text: str) -> list[int]:
    """Citation numbers used in the text, sorted, deduplicated."""
    return sorted({int(n) for n in CITATION_RE.findall(text or "")})


def _claim_sentences(text: str) -> list[str]:
    """Sentences that carry a quantified factual claim: a digit,
    declarative (not a question), not a heading or the task echo.
    The stub header and the debug-context echo are not prose.
    Harness-computed blocks appended after the model prose (the
    commitments table, quantified figures, and friends, marked
    "(harness" in their header) are not model claims either:
    scanning stops at the first such header."""
    body = (text or "").split(_STUB_CONTEXT_MARKER)[0]
    claims = []
    for line in body.splitlines():
        if "(harness" in line.lower():
            break
        stripped = line.strip().lstrip("-*#> ").strip()
        if not stripped or stripped.startswith("[STUB"):
            continue
        if stripped.lower().startswith("task:"):
            continue
        for sentence in _SENTENCE_SPLIT.split(stripped):
            sentence = sentence.strip()
            if not sentence or sentence.endswith("?"):
                continue
            if any(ch.isdigit() for ch in sentence):
                claims.append(sentence)
    return claims


def verify_citations(text: str, citations: list[dict]) -> dict:
    """One proof-checklist result for the draft's citations.

    Passes when every [Sn] in the text resolves to a numbered
    entry and every quantified claim sentence carries a citation.
    With no numbered entries there is nothing to cite and the item
    passes saying so. A stub draft passes saying it was not
    checked (see module docstring)."""
    label = "Claims cite gathered records [Sn]"
    if not citations:
        return {
            "label": label,
            "passed": True,
            "detail": "no gathered records to cite",
        }
    if (text or "").startswith("[STUB DRAFT"):
        return {
            "label": label,
            "passed": True,
            "detail": "stub draft, citations not checked",
        }
    problems: list[str] = []
    used = find_citations(text)
    unresolvable = [n for n in used if n < 1 or n > len(citations)]
    if unresolvable:
        problems.append(
            "unresolvable citation(s) %s: only %d record(s) gathered (%s)"
            % (
                ", ".join("[S%d]" % n for n in unresolvable),
                len(citations),
                ", ".join(c["id"] for c in citations),
            )
        )
    uncited = [
        sentence
        for sentence in _claim_sentences(text)
        if not CITATION_RE.search(sentence)
    ]
    if uncited:
        problems.append(
            "%d quantified claim(s) without a citation, first: %r"
            % (len(uncited), uncited[0][:120])
        )
    if not used and not uncited:
        problems.append(
            "no [Sn] citations in the draft, %d record(s) gathered"
            % len(citations)
        )
    return {
        "label": label,
        "passed": not problems,
        "detail": "; ".join(problems) if problems else "ok",
    }
