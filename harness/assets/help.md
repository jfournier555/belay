# Belay help

One source for the Help tab and the first-run tour. Short and
task-oriented: what to do, in what order, with the control that does
it. It describes only what Belay ships; the Agents and Connectors
reference lists at the end of each page are rendered live from
Belay's own registry, so they cannot go stale.

## Tutorial

First run: install, connect, approve a first draft, ask a question,
and check the portfolio. A new user should reach the first approved
suggestion in under 10 minutes.

1. **Install and launch.** Packaged app: run `belay` (or double-click the app) and the dashboard opens in your browser. From source: run `./bootstrap.sh` once, then start the dashboard with `python -m harness.run dashboard` and open http://127.0.0.1:8000.
2. **Pick a language model.** The first-run wizard opens on an empty install. Ollama is the default: it runs on this machine and needs no key. The wizard offers to install Ollama and pull the model for you. A hosted provider instead needs its API key, saved under Settings. The dashboard header then shows the model name with a readiness dot: green means ready, red means down, amber means unknown or stub sample drafts. The check is a light probe (reachable, model pulled, or key configured); it never runs a generation to test, and a hosted provider shows ready on configuration alone, not a live verification.
3. **Connect your sources.** Open Settings, then the Connectors card. Salesforce needs an instance URL and an access token; Slack needs a bot token; Gong needs an access token. The same card holds HubSpot, Gmail, Zoom, Zendesk, Linear, and Google Calendar. Leave a source unconnected and Belay drafts from realistic sample data instead, labeled STUB.
4. **Approve a first draft.** Open the Queue tab. Every draft waits for a human: Approve to use it, Reject to drop it, Edit to fix it first (the edit is recorded as memory, so the next run learns the correction). Nothing writes back to Salesforce until you approve a draft that carries a write plan.
5. **Ask Belay.** Use the Ask Belay bar at the top of the dashboard. Name the account: `draft a renewal brief for Acme Corp`. A question that spans accounts (for example, which account has the most risk) is answered from the queue and memory instead of drafting.
6. **Try squad mode.** Squad mode asks the same question of three local models and answers by majority vote, checked against the proof checklist. It runs from the command line: `belay ask --squad "what is the renewal risk for Acme Corp"`. When the squad cannot produce an answer, Belay falls back to the single-model answer instead of failing.
7. **Check the portfolio.** Open the Portfolio tab. The KPIs and the Effort table are computed live from your book (see Portfolio views). They are read-only: looking at the numbers never needs approval, and never changes anything.

## Approval queue

The Queue tab is the hero of the dashboard: pending drafts first,
decided drafts below. A draft carries its agent, its account, its
sources, and its completeness check (PASS/FAIL per item). A stub
draft carries a STUB badge and its full gathered context sits behind
an expandable debug view. An empty draft carries an EMPTY pill and a
warning line: the model returned nothing after retries, so re-run
the job or check the language model.

Approve, Reject, and Edit are the only decisions. Approving a draft
with a write plan applies its changes; rejecting or editing never
writes anything. Every decision is recorded as memory for that
account, so later drafts and Ask Belay answers build on what you
decided.

The core agents (risk, brief, renewal, champion change, QBR)
declare the inputs they require. When a required input could not
be gathered, the draft does not fill the gap: it carries an
UNKNOWN pill, an Unknowns list naming each missing input as a
question, and a failed completeness item, so you see the hole
before you approve. Gathering an empty result counts as gathered;
the check proves the look happened, not that the source was fresh
or complete.

From the command line, `belay eval` runs golden cases for those
five agents against the demo book: deterministic checks only
(facts present, citations resolve, numbers match the source, no
other account's names, the approval gate holds, unknowns asked
instead of filled). It uses the stub model, so it proves the
harness plumbing, not a real model's writing.

## Ask Belay

The Ask Belay bar sits at the top of every dashboard page. It takes
natural language and does one of three things: it drafts (a work
request naming an account goes to the right agent and lands in the
approval queue), it answers (a cross-account question is answered
from the queue and memory data Belay already has, with links to the
drafts it cites), or it asks which account (when no account can be
resolved, it says so and offers a working example instead of
drafting for the wrong account).

The same question-and-answer path is available from the command
line as `belay ask "question"`, with `--account` to name the
account. Work requests from Ask Belay always go through the
approval queue; questions never queue a draft.

When a request could plausibly go to two agents, Belay asks a
clarifying question naming the candidates instead of guessing,
and no draft is queued until you say which. Settings holds the
preference: Ask more, Balanced (the default), or Ask less. Naming
the agent or the work plainly always routes straight through.
The match behind this is keyword-based and crude; it stops a
coin-flip guess, it does not prove the chosen agent is right.

## Squad mode

Squad mode is Ask Belay with three local models instead of one.
The same brief fans out to three models already pulled on this
machine, the answers are compared, and the consensus (statements
at least two models agree on) is verified against the proof
checklist before it comes back. It is invoked explicitly, never the
default path, and it uses local models only.

Run it from the command line: `belay ask --squad "question"`. In
the dashboard, open the Ask tab, tick "Squad mode", and ask there.
When the squad cannot run (no models pulled, Ollama unreachable,
every spoke empty, or no statement reaches agreement), Belay falls
back to the single-model answer. A squad uses more local tokens
than a single call, not fewer; it saves no tokens and no billing
is claimed for it.

## Portfolio views

The Portfolio tab shows the whole book, computed live from the
book-wide opportunity query through the registry. It is read-only:
the approval queue governs drafts and actions, not displaying data.

**KPIs.** Total renewal value (opportunities whose Type is a
renewal type; the default is `Renewal`, overridable in config),
high-risk value (renewal value on accounts the generic risk model
rates bad), renewals in the next 90 days (count and value), and
expansion pipeline (open opportunities whose Type is not a renewal
type).

**Needs Attention.** Accounts the generic risk model rates bad or
warn, worst first, each with a plain-language reason cited from
its signal: no activity in 30 days, a slipped or past-due close
date, a stalled stage, open high-priority cases, or no next call
booked. Risk is judged from standard signals only; there is no
health score or risk field in a generic org, so a missing signal
is shown as unknown, never invented.

**Effort and time.** One sortable row per account: renewal value,
next renewal, Gong time in minutes over the last 90 days,
Salesforce events in the last 90 days, calls booked, and next call.
Calls booked counts upcoming calls on the calendar (the calendar
tool lists at most the next 30 days), with declined instances of
recurring series excluded. A missing value renders as an em dash;
it is never guessed.

## Agents

Belay ships 29 specialist agents. The list below is rendered from
the live agent registry at request time, so it always matches what
is installed. Each agent gathers from the connectors, drafts with
sources and a completeness check, and waits in the approval queue.

## Connectors

Belay ships 10 connectors. The list below is rendered from the
live tool registry at request time, grouped by connector, so it
always matches what is installed. A connector with no credentials
configured serves realistic sample data labeled STUB; a connector
with credentials serves live data.

## Search, renewals, alerts, QBR PDF

**Search** finds anything Belay drafted or anything you decided,
across drafts and memory. It searches the live stores, so results
are never out of date. Every word you type must match; use fewer
words for more results.

**Renewals** is the renewal calendar: what renews month by month,
what is overdue, and the next 30/60/90 days. Dates are calendar
dates from your book. A missing amount shows as unknown.

**Alerts** collects high-risk accounts from the risk sweep and new
items from free alert feeds. Add the RSS link Google Alerts or
Talkwalker gives you for an account; no keys, and Belay checks only
when you press the button. Repeats fold into one row. Acknowledge
what you have seen; if it is still firing in a week, it returns.

**QBR PDF.** An approved QBR draft can be exported as a branded
PDF with key figures pulled at export time and its sources listed.
Only approved QBRs export, and every export is recorded in the
audit log. Nothing sends without you.
