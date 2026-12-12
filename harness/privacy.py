"""Privacy switch: deterministic scrubbing before a prompt reaches a model.

Three modes, chosen by BELAY_PRIVACY_MODE (default strict), with a
per-agent override in BELAY_PRIVACY_MODE_<AGENT> (agent name uppercased,
dashes become underscores, e.g. BELAY_PRIVACY_MODE_RENEWAL_DESK) or in
Config.privacy_mode_by_agent:

- strict (default): secrets, emails, and phone numbers are scrubbed,
  and person/company names are scrubbed where they are deterministically
  detectable: labeled fields (Account:, Contact:, Champion:, Owner:,
  name/company labels in context lines, quoted dict-style fields),
  email local parts, capitalized name sequences adjacent to a label or
  a title, and capitalized sequences ending in a company suffix
  (Corp, Inc, LLC, ...). A name found once is also replaced at its
  other exact occurrences in the same call, including a standalone
  first/last name or distinctive company token.
- secrets_only: only secrets are scrubbed. Names, emails, and phones
  pass through as written.
- bypass: nothing is scrubbed. Bypass is explicit only (it is never
  the default and never a fallback), and every bypassed completion is
  logged as a warning naming the agent, never the content.

An unrecognized mode is strict, with a warning: a typo fails closed,
never open.

Scrubbed values become placeholders like [PERSON_1], [COMPANY_1],
[EMAIL_1], [PHONE_1], [SECRET_1]. Numbering is stable within one call
(the same value always gets the same placeholder across the prompt and
the system text) and collision-safe: placeholder-shaped text already
present in the prompt keeps its numbers reserved, so a generated
placeholder never collides with one the prompt already contained, and
rehydration never rewrites the prompt's own placeholder text. After
the model answers, placeholders in the response are rehydrated to the
original values before the text returns to the agent or the approval
queue, so the human sees real names while the model saw placeholders.
A standalone name part ("Jane" for Jane Smith, "Acme" for Acme Corp)
shares the full name's placeholder, so it rehydrates to the full
name: identity linkage for the model over byte-exact round trips.

Honest limits. This is deterministic pattern matching, not named-entity
recognition, and it is not a guarantee:

- A person or company named only in free prose, with no label, title,
  email, or company suffix nearby, can pass through in strict mode.
  "Jane Smith called about the renewal" with no other signal is not
  caught; "Champion: Jane Smith", "Jane Smith, VP of Sales", and
  "jane.smith@acme.example" are.
- Single-token names and names that are also common words (Will,
  Grace) are only caught through a label or an email, not standalone.
- Secret detection covers the common credential shapes (sk-..., Bearer
  tokens, xoxb-, ghp_, AKIA..., JWTs, PEM blocks, long hex/base64
  values assigned to key/token/secret/password labels, and a few
  provider prefixes). A credential in a shape not listed here, split
  across lines, or encoded can pass through.
- Rehydration restores placeholders the model echoes back. If the
  model mangles a placeholder (drops the brackets, renumbers it), the
  mangled text stays as the model wrote it.

Scrubbed values are never logged. Warnings name the mode and the
agent only.
"""

from __future__ import annotations

import contextlib
import contextvars
import logging
import os
import re
from collections.abc import Iterator, Mapping

logger = logging.getLogger(__name__)

STRICT = "strict"
SECRETS_ONLY = "secrets_only"
BYPASS = "bypass"
MODES = (STRICT, SECRETS_ONLY, BYPASS)
DEFAULT_MODE = STRICT

ENV_MODE = "BELAY_PRIVACY_MODE"
ENV_AGENT_PREFIX = "BELAY_PRIVACY_MODE_"

# Agent identity for the completion in flight. execute_job sets it
# (router first, then the routed agent); the ask path sets "ask".
# The wrapper also carries an agent label of its own, because squad
# spokes run in worker threads where contextvars do not propagate:
# the contextvar wins when set, the wrapper label is the fallback.
_current_agent: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "belay_privacy_agent", default=None
)


@contextlib.contextmanager
def agent_context(agent: str | None) -> Iterator[None]:
    """Mark completions inside the block as belonging to `agent`, for
    per-agent privacy overrides and token-ledger attribution."""
    token = _current_agent.set(agent)
    try:
        yield
    finally:
        _current_agent.reset(token)


def current_agent() -> str | None:
    return _current_agent.get()


_warned_invalid: set[str] = set()


def normalize_mode(raw: object, *, warn: bool = True) -> str:
    """A mode string as one of MODES. Missing/empty means the default
    (strict). Anything unrecognized is strict with a warning: a typo
    fails closed. The raw value is not logged (it is configuration,
    but warnings here never carry user-supplied text)."""
    if raw is None:
        return DEFAULT_MODE
    mode = str(raw).strip().lower().replace("-", "_").replace(" ", "_")
    if not mode:
        return DEFAULT_MODE
    if mode in MODES:
        return mode
    if warn and mode not in _warned_invalid:
        _warned_invalid.add(mode)
        logger.warning(
            "Unrecognized privacy mode; using strict. "
            "Valid modes: strict, secrets_only, bypass."
        )
    return STRICT


def agent_env_key(agent: str) -> str:
    """The per-agent override variable for an agent name:
    renewal-desk -> BELAY_PRIVACY_MODE_RENEWAL_DESK."""
    slug = re.sub(r"[^A-Z0-9]+", "_", str(agent or "").upper()).strip("_")
    return ENV_AGENT_PREFIX + slug


def env_agent_overrides(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """Per-agent overrides declared in the environment, keyed by the
    agent slug (RENEWAL_DESK). The bare BELAY_PRIVACY_MODE is the
    global mode, not an override for an agent named ""."""
    env = os.environ if environ is None else environ
    overrides: dict[str, str] = {}
    for key, value in env.items():
        if key.startswith(ENV_AGENT_PREFIX) and len(key) > len(ENV_AGENT_PREFIX):
            overrides[key[len(ENV_AGENT_PREFIX):]] = value
    return overrides


def _agent_slug(agent: str) -> str:
    return re.sub(r"[^A-Z0-9]+", "_", str(agent or "").upper()).strip("_")


def resolve_mode(
    global_mode: object = None,
    by_agent: Mapping[str, str] | None = None,
    agent: str | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> str:
    """The mode in effect for one completion.

    Order: an explicit per-agent entry in `by_agent` (keyed by agent
    name or slug), then BELAY_PRIVACY_MODE_<AGENT> in the environment,
    then `global_mode`, then BELAY_PRIVACY_MODE, then strict. Every
    candidate is normalized, so an invalid override is strict, never
    a silent fall-through to a weaker global mode."""
    env = os.environ if environ is None else environ
    if agent:
        if by_agent:
            for key in (agent, _agent_slug(agent), str(agent).lower()):
                if key in by_agent:
                    return normalize_mode(by_agent[key])
        env_key = agent_env_key(agent)
        if env_key in env:
            return normalize_mode(env[env_key])
    if global_mode is not None and str(global_mode).strip():
        return normalize_mode(global_mode)
    return normalize_mode(env.get(ENV_MODE))


def log_bypass(agent: str | None) -> None:
    """Record that a completion ran unscrubbed. Names the agent and
    the mode only; prompt content is never logged."""
    logger.warning(
        "Privacy mode bypass: completion for agent %r sent without scrubbing.",
        agent or "unknown",
    )


# ----------------------------------------------------------------------
# Placeholder registry
# ----------------------------------------------------------------------

_PLACEHOLDER_RE = re.compile(r"\[(PERSON|COMPANY|EMAIL|PHONE|SECRET)_(\d+)\]")

# Values that look like a labeled name but are states, not names.
_NON_VALUES = {
    "", "none", "null", "unknown", "n/a", "na", "true", "false",
    "yes", "no", "missing", "required", "redacted", "tbd", "pending",
    "unassigned", "not set", "not provided", "stub", "system",
    "the user", "user", "customer", "account", "contact",
}

# Standalone name parts that are common words: never replaced on their
# own (the full name still is). Capitalized "Will" at a sentence start
# is usually the verb.
_COMMON_WORDS = {
    "will", "bill", "mark", "grace", "hope", "faith", "rich", "young",
    "king", "brown", "white", "green", "black", "gray", "grey",
    "long", "short", "best", "west", "east", "north", "south",
    "major", "general", "chief", "head", "lead", "team", "group",
    "global", "national", "first", "prime", "core", "plus",
}


class ScrubSession:
    """One call's scrubbing state: the placeholder registry shared by
    the prompt and the system text, so a value gets one placeholder
    everywhere in the call and rehydration restores it everywhere.

    Usage: session = ScrubSession(mode); scrubbed = session.scrub_all(
    [prompt, system]); ...; answer = session.rehydrate(response)."""

    def __init__(self, mode: str = STRICT) -> None:
        self.mode = normalize_mode(mode)
        # placeholder -> original value (first-seen spelling).
        self.mapping: dict[str, str] = {}
        # (kind, casefolded value) -> placeholder.
        self._by_value: dict[tuple[str, str], str] = {}
        # kind -> numbers already taken (by us or by the prompt itself).
        self._reserved: dict[str, set[int]] = {}
        # (kind, value) in registration order, for the global pass.
        self._registered: list[tuple[str, str]] = []

    # -- registry ------------------------------------------------------

    def _reserve_existing(self, text: str) -> None:
        for kind, number in _PLACEHOLDER_RE.findall(text or ""):
            self._reserved.setdefault(kind, set()).add(int(number))

    def placeholder(self, kind: str, value: str) -> str:
        """The placeholder for `value`, registering it if new. The
        same value (case-insensitively, except secrets) always maps
        to the same placeholder within the session."""
        key_value = value if kind == "SECRET" else value.casefold()
        key = (kind, key_value)
        existing = self._by_value.get(key)
        if existing is not None:
            return existing
        taken = self._reserved.setdefault(kind, set())
        number = 1
        while number in taken:
            number += 1
        taken.add(number)
        placeholder = "[%s_%d]" % (kind, number)
        self._by_value[key] = placeholder
        self.mapping[placeholder] = value
        self._registered.append((kind, value))
        return placeholder

    # -- public ---------------------------------------------------------

    def scrub(self, text: str) -> str:
        return self.scrub_all([text])[0]

    def scrub_all(self, texts: list[str]) -> list[str]:
        """Scrub several texts as one call: collisions are reserved
        from all of them first, patterns run per text, then every
        registered value is replaced at its remaining exact
        occurrences in every text."""
        texts = [text or "" for text in texts]
        if self.mode == BYPASS:
            return list(texts)
        for text in texts:
            self._reserve_existing(text)
        scrubbed = [self._scrub_patterns(text) for text in texts]
        if self.mode == STRICT:
            scrubbed = [self._replace_registered(text) for text in scrubbed]
        return scrubbed

    def rehydrate(self, text: str) -> str:
        """Restore placeholders in a model response to the original
        values. Only placeholders this session issued are restored;
        placeholder-shaped text the prompt itself contained is left
        exactly as written."""
        if not text or not self.mapping:
            return text or ""
        # Longest first so [PERSON_10] is restored before [PERSON_1]
        # could match inside it (the closing bracket already prevents
        # that, but the order keeps it obvious). Case-insensitive:
        # models sometimes lowercase a placeholder.
        for placeholder in sorted(self.mapping, key=len, reverse=True):
            text = re.sub(
                re.escape(placeholder),
                lambda _m, value=self.mapping[placeholder]: value,
                text,
                flags=re.IGNORECASE,
            )
        return text

    # -- pattern passes --------------------------------------------------

    def _scrub_patterns(self, text: str) -> str:
        text = self._scrub_secrets(text)
        if self.mode != STRICT:
            return text
        text = self._scrub_emails(text)
        text = self._scrub_phones(text)
        text = self._scrub_labeled(text)
        text = self._scrub_titled(text)
        text = self._scrub_company_suffixes(text)
        return text

    def _sub_secret(self, match: re.Match) -> str:
        return self.placeholder("SECRET", match.group(0))

    def _scrub_secrets(self, text: str) -> str:
        # PEM private-key blocks first: the body is base64 lines the
        # generic patterns would only partly catch.
        text = re.sub(
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
            self._sub_secret,
            text,
            flags=re.DOTALL,
        )
        # Provider-shaped credentials.
        for pattern in (
            r"\bsk-[A-Za-z0-9][A-Za-z0-9_-]{15,}",          # OpenAI-style
            r"\bxox[baprs]-[A-Za-z0-9-]{10,}",              # Slack
            r"\bghp_[A-Za-z0-9]{20,}",                      # GitHub PAT
            r"\bgithub_pat_[A-Za-z0-9_]{20,}",              # GitHub fine-grained
            r"\bgh[ousr]_[A-Za-z0-9]{20,}",                 # GitHub OAuth/app
            r"\bAKIA[0-9A-Z]{16}\b",                        # AWS access key id
            r"\bASIA[0-9A-Z]{16}\b",                        # AWS session key id
            r"\bAIza[0-9A-Za-z_-]{30,}",                    # Google API key
            r"\bglpat-[A-Za-z0-9_-]{15,}",                  # GitLab PAT
            r"\bhf_[A-Za-z0-9]{20,}",                       # Hugging Face
            r"\bnpm_[A-Za-z0-9]{20,}",                      # npm
            r"\bSG\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}",  # SendGrid
        ):
            text = re.sub(pattern, self._sub_secret, text)
        # JWTs: three base64url segments, header starts eyJ.
        text = re.sub(
            r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}",
            self._sub_secret,
            text,
        )
        # Bearer tokens: keep the scheme word, scrub the credential.
        text = re.sub(
            r"\b(Bearer)\s+([A-Za-z0-9._~+/=-]{8,})",
            lambda m: "%s %s" % (m.group(1), self.placeholder("SECRET", m.group(2))),
            text,
            flags=re.IGNORECASE,
        )
        # Credentials embedded in a URL: scheme://user:password@host.
        text = re.sub(
            r"([a-zA-Z][a-zA-Z0-9+.-]*://[^\s/:@]+:)([^\s/@]{4,})(@)",
            lambda m: "%s%s%s"
            % (m.group(1), self.placeholder("SECRET", m.group(2)), m.group(3)),
            text,
        )
        # Labeled assignments: api_key=..., "token": "...", password: ...
        # The label is what makes a short or plain-looking value a
        # secret; state words (none, required) are not values.
        def _labeled_secret(match: re.Match) -> str:
            value = match.group("value")
            # "Authorization: Bearer [SECRET_1]" was already scrubbed
            # by the Bearer pass; the scheme word is not a value.
            if value.strip().strip("\"'").casefold() in _NON_VALUES | {
                "bearer", "basic",
            }:
                return match.group(0)
            quote = match.group("quote") or ""
            return "%s%s%s%s" % (
                match.group("prefix"),
                quote,
                self.placeholder("SECRET", value),
                quote,
            )

        text = re.sub(
            r"(?P<prefix>[\"']?(?:api[_-]?key|access[_-]?token|auth[_-]?token|"
            r"refresh[_-]?token|id[_-]?token|token|secret|client[_-]?secret|"
            r"password|passwd|credential|private[_-]?key|authorization)"
            r"[\"']?\s*[:=]\s*)"
            r"(?P<quote>[\"']?)(?P<value>[^\s\"',;\[\]}|]{4,})(?P=quote)",
            _labeled_secret,
            text,
            flags=re.IGNORECASE,
        )
        # Long hex blobs (32+): session ids, hashes used as credentials.
        text = re.sub(r"\b[0-9a-fA-F]{32,}\b", self._sub_secret, text)
        # Long base64/base64url blobs (40+) mixing letters and digits.
        # The mix requirement keeps long plain words and slugs intact.
        def _maybe_base64(match: re.Match) -> str:
            value = match.group(0)
            # Mixed case plus a digit, or base64 punctuation: a long
            # lowercase slug with digits is a URL path, not a token.
            mixed = (
                any(c.isdigit() for c in value)
                and any(c.islower() for c in value)
                and any(c.isupper() for c in value)
            )
            if mixed or ("+" in value and any(c.isdigit() for c in value)):
                return self.placeholder("SECRET", value)
            return value

        # No "/" in the charset: a slash makes it a URL path segment
        # far more often than a standard-base64 token.
        text = re.sub(r"\b[A-Za-z0-9+_-]{40,}={0,2}", _maybe_base64, text)
        return text

    def _scrub_emails(self, text: str) -> str:
        def _email(match: re.Match) -> str:
            value = match.group(0)
            # The local part often spells the person's name
            # (jane.smith@...): register it so the name is scrubbed
            # where it appears in prose too. Registration only; the
            # placeholder appears if the name itself occurs.
            local = value.split("@", 1)[0]
            parts = [p for p in re.split(r"[._\-+]+", local) if p.isalpha() and len(p) >= 2]
            if len(parts) >= 2:
                self.placeholder(
                    "PERSON", " ".join(part.capitalize() for part in parts[:3])
                )
            return self.placeholder("EMAIL", value)

        return re.sub(
            r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b",
            _email,
            text,
        )

    def _scrub_phones(self, text: str) -> str:
        # Separator- or +-prefixed numbers only, so amounts, dates,
        # and record ids are not mistaken for phones.
        pattern = (
            r"(?<![\w$])"
            r"(?:\+\d{1,3}[\s.-]?)?"
            r"(?:\(\d{3}\)\s?|\d{3}[\s.-])"
            r"\d{3}[\s.-]\d{4}"
            r"(?:\s*(?:x|ext\.?)\s*\d{1,6})?"
            r"(?!\w)"
        )
        return re.sub(
            pattern,
            lambda m: self.placeholder("PHONE", m.group(0)),
            text,
        )

    # -- names -----------------------------------------------------------

    _PERSON_LABELS = (
        "contact name", "customer contact", "primary contact",
        "executive sponsor", "decision maker", "account owner",
        "opportunity owner", "case owner", "created by",
        "last modified by", "updated by", "submitted by",
        "prepared by", "signed by", "reported by", "requested by",
        "contact", "champion", "owner", "author", "sender", "from",
        "to", "cc", "sponsor", "stakeholder", "signer", "attendee",
        "participant", "assignee", "reporter", "requester", "manager",
        "approver", "csm", "ae", "rep", "user", "employee",
    )
    _COMPANY_LABELS = (
        "account name", "company name", "customer name",
        "organization name", "organisation name",
        "account", "company", "customer", "organization",
        "organisation", "org", "client", "employer", "vendor",
        "partner",
    )
    _COMPANY_SUFFIX = (
        r"(?:Corp\.?|Corporation|Inc\.?|LLC|L\.L\.C\.|Ltd\.?|Limited|"
        r"GmbH|S\.A\.|B\.V\.|PLC|Company|Co\.|Group|Holdings|"
        r"Technologies|Systems|Solutions|Labs|Industries|Partners)"
    )

    def _clean_labeled_value(self, raw: str) -> str:
        """A labeled field's value trimmed to the name itself: cut at
        a parenthetical, a dash descriptor ("Acme Corp - Renewal"),
        or a trailing possessive; drop trailing punctuation."""
        value = raw.strip().strip("\"'")
        value = re.split(r"\s+\(", value)[0]
        value = re.split(r"\s+[-–—]\s+", value)[0]
        value = value.strip().rstrip(".,;:!?")
        if value.endswith("'s") or value.endswith("’s"):
            value = value[:-2]
        return value.strip()

    def _kind_for_name_value(self, value: str) -> str:
        if re.search(r"\b%s$" % self._COMPANY_SUFFIX, value):
            return "COMPANY"
        return "PERSON"

    def _scrub_labeled(self, text: str) -> str:
        """Labeled fields: `Account: Acme Corp`, `'champion': 'Jane
        Smith'`, `"owner": "Jane Smith"`, `Contact = Jane Smith`.
        The value runs to the next delimiter; the name part of it is
        replaced and any descriptor after it is left in place."""
        label_kind: dict[str, str] = {}
        for label in self._PERSON_LABELS:
            label_kind[label] = "PERSON"
        for label in self._COMPANY_LABELS:
            label_kind[label] = "COMPANY"
        # Generic "name" is decided by the value's shape.
        label_kind["name"] = ""
        labels = "|".join(
            re.escape(label) for label in sorted(label_kind, key=len, reverse=True)
        )
        pattern = re.compile(
            r"(?P<prefix>(?<![\w-])[\"']?(?:%s)[\"']?\s*[:=]\s*)"
            r"(?P<quote>[\"']?)"
            r"(?P<value>[^\n\"';|<>,\[\]}]+)"
            r"(?P=quote)" % labels,
            re.IGNORECASE,
        )

        def _replace(match: re.Match) -> str:
            raw = match.group("value")
            value = self._clean_labeled_value(raw)
            if (
                not value
                or value.casefold() in _NON_VALUES
                or not any(c.isalpha() for c in value)
                or _PLACEHOLDER_RE.fullmatch(value)
                or len(value.split()) > 6
            ):
                return match.group(0)
            # A value that is only a number/date/id is not a name.
            if not re.search(r"[A-Za-z]{2,}", value):
                return match.group(0)
            label = re.search(
                r"([A-Za-z][A-Za-z ]*?)[\"']?\s*[:=]\s*$", match.group("prefix")
            )
            label_text = label.group(1).strip().casefold() if label else ""
            # Weak labels (from:, to:, user:) also appear in prose
            # with non-name values, so they need a capitalized value.
            # Strong labels (Champion:, Account:) name a person or a
            # company by definition; a lowercase multi-word value
            # there is still a name.
            strong = label_text not in ("from", "to", "cc", "user", "author", "rep")
            if not any(c.isupper() for c in value) and not (
                strong and len(value.split()) >= 2
            ):
                return match.group(0)
            kind = label_kind.get(label_text, "")
            if not kind:
                kind = self._kind_for_name_value(value)
            placeholder = self.placeholder(kind, value)
            # Keep whatever followed the name inside the captured
            # value (a dash descriptor, a parenthetical, trailing
            # whitespace before the next field) untouched.
            stripped = raw.strip()
            suffix = stripped[len(value):] if stripped.startswith(value) else ""
            suffix += raw[len(raw.rstrip()):]
            quote = match.group("quote") or ""
            return "%s%s%s%s%s" % (
                match.group("prefix"), quote, placeholder, suffix, quote
            )

        return pattern.sub(_replace, text)

    def _scrub_titled(self, text: str) -> str:
        """Capitalized name sequences adjacent to a title or a role:
        `Dr. Jane Smith`, `Jane Smith, VP of Sales`,
        `champion Jane Smith` (label with no separator)."""
        # [ \t] between name words, never \s: a name sequence must
        # not span a newline into the next line's first words.
        name = r"[A-Z][a-z]+(?:[-'][A-Z][a-z]+)?(?:[ \t]+(?:[A-Z]\.|[A-Z][a-z]+(?:[-'][A-Z][a-z]+)?)){1,2}"
        # Honorific before the name.
        text = re.sub(
            r"\b(Mr|Mrs|Ms|Miss|Dr|Prof)\.\s+(%s)" % name,
            lambda m: "%s. %s" % (m.group(1), self.placeholder("PERSON", m.group(2))),
            text,
        )
        # Role title after the name.
        text = re.sub(
            r"\b(%s)(\s*,\s*(?:VP|Vice President|Director|Manager|CEO|CFO|"
            r"CTO|COO|CIO|Chief|Head of|President|Founder|Owner|"
            r"Administrator|Admin|Lead|Engineer|Analyst)\b)" % name,
            lambda m: "%s%s" % (self.placeholder("PERSON", m.group(1)), m.group(2)),
            text,
        )
        # Person label directly before a capitalized name, no colon.
        labels = "|".join(
            re.escape(label)
            for label in sorted(self._PERSON_LABELS, key=len, reverse=True)
            if " " not in label
        )
        # The label is case-insensitive; the name must stay
        # capitalized, so the flag is scoped to the label group.
        text = re.sub(
            r"\b((?i:%s)\s+)(%s)" % (labels, name),
            lambda m: "%s%s" % (m.group(1), self.placeholder("PERSON", m.group(2))),
            text,
        )
        return text

    def _scrub_company_suffixes(self, text: str) -> str:
        """Capitalized sequences ending in a company suffix, labeled
        or not: `Acme Corp`, `Globex Corporation`, `Initech LLC`."""
        pattern = re.compile(
            r"\b((?:[A-Z][A-Za-z0-9&.'-]*[ \t]+){0,3}[A-Z][A-Za-z0-9&.'-]*[ \t]+%s)\b"
            % self._COMPANY_SUFFIX
        )

        def _replace(match: re.Match) -> str:
            value = match.group(1).strip()
            # A lone suffix word with a generic lead ("The Group")
            # is prose, not a company.
            words = value.split()
            if len(words) < 2:
                return match.group(0)
            if words[0].casefold() in ("the", "a", "an"):
                if len(words) == 2:
                    # "The Group" is prose, not a company.
                    return match.group(0)
                value = " ".join(words[1:])
                return "%s %s" % (words[0], self.placeholder("COMPANY", value))
            return self.placeholder("COMPANY", value)

        return pattern.sub(_replace, text)

    def _replace_registered(self, text: str) -> str:
        """Replace remaining exact occurrences of every registered
        person/company (and a distinctive standalone part) so a name
        found in a labeled field does not leak in prose later in the
        same call. Longest values first."""
        entries = [
            (kind, value)
            for kind, value in self._registered
            if kind in ("PERSON", "COMPANY")
        ]
        for kind, value in sorted(entries, key=lambda e: len(e[1]), reverse=True):
            placeholder = self._by_value[(kind, value.casefold())]
            text = re.sub(
                r"(?<![A-Za-z0-9])%s(?![A-Za-z0-9])" % re.escape(value),
                lambda _m, p=placeholder: p,
                text,
                flags=re.IGNORECASE,
            )
            # Standalone part: a person's first/last name, a company's
            # distinctive first token. Never a common word, so prose
            # keeps its meaning. Parts of 4+ chars also match
            # lowercase, which catches handles and channel slugs
            # (jane-csm, #acme-corp); short parts stay capitalized-only.
            parts = [p.strip(".,") for p in value.split() if len(p.strip(".,")) >= 3]
            if kind == "PERSON":
                parts = parts[:1] + parts[-1:]
            elif parts:
                parts = parts[:1]
            for part in dict.fromkeys(parts):
                if part.casefold() in _COMMON_WORDS or part == value:
                    continue
                if re.fullmatch(r"(?:%s)" % self._COMPANY_SUFFIX, part):
                    continue
                text = re.sub(
                    r"(?<![A-Za-z0-9])%s(?![A-Za-z0-9])" % re.escape(part),
                    lambda _m, p=placeholder: p,
                    text,
                    flags=re.IGNORECASE if len(part) >= 4 else 0,
                )
        return text


def scrub_text(text: str, mode: str = STRICT) -> tuple[str, dict[str, str]]:
    """Scrub one text; returns (scrubbed, placeholder -> original)."""
    session = ScrubSession(mode)
    return session.scrub(text), dict(session.mapping)


def rehydrate_text(text: str, mapping: Mapping[str, str]) -> str:
    """Restore placeholders from a scrub_text mapping in `text`."""
    session = ScrubSession(STRICT)
    session.mapping = dict(mapping)
    return session.rehydrate(text)
