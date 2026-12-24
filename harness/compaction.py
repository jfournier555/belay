"""Context compaction: bounded prompt context, deterministic.

Memory and gathered context used to grow the prompt without a
hard bound: memory rendering stopped at the first record that did
not fit the token budget (older decisions vanished silently, and
with an unlimited budget all 50 stored records rendered in full),
and a context entry of any size went into the prompt whole.

Compaction is deterministic (no LLM summary call): the newest
memory records render in full, older ones collapse to one-line
summaries, and the whole block is capped. Gathered context is
capped per entry and in total at prompt-build time; overflow
entries collapse to an explicit placeholder instead of vanishing.

Guards:
- Prompt context only. Stores are never touched: compaction
  decides what the model sees, not what Belay remembers.
- Active queue state is never dropped: prior-agent-drafts,
  escalation, queue, and pending-work entries are exempt from
  both caps, and the memory entry (already compacted upstream)
  is never placeholder-dropped. If protected state alone exceeds
  the total cap, the prompt exceeds the cap rather than losing
  the state the draft depends on.
- Nothing is silently cut: every truncation carries a marker
  saying how much was omitted.

Environment knobs (read at call time):
- BELAY_MEMORY_CONTEXT_MAX_CHARS (default 6000)
- BELAY_CONTEXT_MAX_CHARS (default 48000, total across entries)
"""

from __future__ import annotations

import os

MEMORY_CONTEXT_MAX_CHARS = 6000
MEMORY_FULL_RECORDS = 5
MEMORY_RECORD_MAX_CHARS = 1500
CONTEXT_MAX_CHARS = 48000
CONTEXT_ENTRY_MAX_CHARS = 12000

# Context keys that carry active queue state: never dropped or
# truncated by compaction. Substring match, so escalation and
# queue variants are covered.
_PROTECTED_MARKERS = ("prior_agent_drafts", "escalation", "queue", "pending")


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return default


def truncate_middle(text: str, max_chars: int) -> str:
    """Cap text at max_chars keeping head and tail, with a marker
    naming how much was cut. No-op when it already fits."""
    text = str(text or "")
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    marker = "\n[... %d chars compacted away ...]\n" % (
        len(text) - max_chars
    )
    keep = max(0, max_chars - len(marker))
    head = keep * 2 // 3
    tail = keep - head
    return text[:head] + marker + (text[-tail:] if tail else "")


def _record_summary_line(record) -> str:
    """One older memory record as a single line: when, which
    agent, what was decided, and a short excerpt. An edited
    record's correction is summarized, not reproduced; the full
    correction stays in the store."""
    excerpt = " ".join(str(getattr(record, "excerpt", "") or "").split())
    if getattr(record, "outcome", "") == "edited" and getattr(
        record, "correction", ""
    ):
        excerpt = " ".join(str(record.correction).split())
    if len(excerpt) > 100:
        excerpt = excerpt[:100] + " ..."
    line = "- [%s] %s %s" % (
        getattr(record, "timestamp", ""),
        getattr(record, "agent", ""),
        getattr(record, "outcome", ""),
    )
    if excerpt:
        line += ": " + excerpt
    return line


def compact_memory_text(
    records: list,
    max_chars: int | None = None,
    header: str = "Past work for this account (what the human decided last time):",
) -> str:
    """Per-account memory as bounded prompt context.

    `records` is newest-first (AccountMemory.records_for order).
    The newest MEMORY_FULL_RECORDS render in full (each capped),
    the rest as one-line summaries, all inside max_chars. Parts
    are added in priority order and only while they fit; records
    that do not fit are counted in a closing line when that line
    itself fits. Empty when nothing fits."""
    if not records:
        return ""
    cap = (
        _env_int("BELAY_MEMORY_CONTEXT_MAX_CHARS", MEMORY_CONTEXT_MAX_CHARS)
        if max_chars is None
        else max(0, int(max_chars))
    )
    if cap <= 0:
        return ""
    parts = [header]
    used = len(header)
    included = 0
    # Reserve room for the dropped-count note when there are more
    # records than render in full: the note is how the reader
    # knows compaction happened, so it is not left to leftovers.
    parts_cap = cap - 100 if len(records) > MEMORY_FULL_RECORDS else cap
    for index, record in enumerate(records):
        if index < MEMORY_FULL_RECORDS:
            text = truncate_middle(record.render(), MEMORY_RECORD_MAX_CHARS)
        else:
            text = _record_summary_line(record)
        if used + 1 + len(text) > parts_cap:
            # A full record that does not fit may still fit as a
            # summary line; try that before dropping it.
            if index < MEMORY_FULL_RECORDS:
                text = _record_summary_line(record)
                if used + 1 + len(text) > parts_cap:
                    continue
            else:
                continue
        parts.append(text)
        used += 1 + len(text)
        included += 1
    if included == 0:
        return ""
    dropped = len(records) - included
    if dropped:
        note = "[%d older record(s) compacted away; full history in the memory store]" % dropped
        if used + 1 + len(note) <= cap:
            parts.append(note)
    return "\n".join(parts)


def _is_protected(key: str) -> bool:
    lowered = str(key).lower()
    if lowered == "memory":
        return True
    return any(marker in lowered for marker in _PROTECTED_MARKERS)


def compact_context(
    context: dict,
    total_max_chars: int | None = None,
    entry_max_chars: int = CONTEXT_ENTRY_MAX_CHARS,
) -> dict:
    """Bound a prompt context dict: per-entry cap, then total cap.

    Entry order and keys are preserved (citation numbering and
    source presence stay stable); an entry that overflows the
    total cap collapses to a placeholder naming its size.
    Protected entries (active queue state, memory) are exempt
    from both caps and are never dropped. Returns a new dict;
    the input is not mutated."""
    if not context:
        return {}
    total_cap = (
        _env_int("BELAY_CONTEXT_MAX_CHARS", CONTEXT_MAX_CHARS)
        if total_max_chars is None
        else max(0, int(total_max_chars))
    )
    compacted: dict = {}
    used = 0
    for key, value in context.items():
        text = value if isinstance(value, str) else str(value)
        if _is_protected(str(key)):
            compacted[key] = text
            used += len(text)
            continue
        text = truncate_middle(text, entry_max_chars)
        if total_cap and used + len(text) > total_cap:
            room = total_cap - used
            if room >= 200:
                text = truncate_middle(text, room)
            else:
                text = (
                    "[compacted: %d chars of gathered context omitted "
                    "to bound the prompt]" % len(text)
                )
        compacted[key] = text
        used += len(text)
    return compacted
