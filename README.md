# Belay

**A sales co-pilot.** Current version: **v0.20.10** (v0.20.11 Phases A-C on main, unreleased), 32 agents, 10 connectors.

![Belay: A sales co-pilot. You pilot, Belay drafts with sources, nothing leaves without approval. Red rock mountains at golden hour.](assets/belay-banner.jpg)

Post-sales is a hard climb. Every account is a steep peak: the renewal, the expansion, proving the value is real. The reps climbing them are doing it with a full book and no rope. Belay is the rope and the harness. It is everything around the model: routing, tools, memory, approvals. The model is the engine, Belay is the chassis, and the dashboard is what post sales teams operate from. It keeps you from falling while you climb,

Belay is the sequel to ["AI is taking the admin. The judgment is the job."](https://jfournier.net/articles/ai-admin-judgment/): the article's "the wiring is the job" productized.

Runs on your machine side-by-side as you work. Approve the drafts in the evening. Post sales just do their post sale thing.

## First run

Install it like a real app, no Python, no terminal:

- **Windows:** `Belay-Setup-<version>.exe` from the [latest release](https://github.com/jfournier555/belay/releases). Run it: Start Menu shortcut, optional desktop icon and PATH entry. Or the bare `belay.exe`: double-click it and the dashboard opens in your browser.
- **macOS:** `Belay-macos.dmg` from the [latest release](https://github.com/jfournier555/belay/releases). Double-click it, then drag `Belay.app` to Applications. It starts the dashboard and opens it in your browser, no Terminal.
- **Linux:** `belay_<version>_amd64.deb` from the [latest release](https://github.com/jfournier555/belay/releases): double-click it in your file manager, or `sudo apt install ./belay_<version>_amd64.deb`. It installs `belay` plus an app menu entry. Or `Belay-<version>-x86_64.AppImage`: `chmod +x` it and double-click to run. Or the bare `belay-linux`: `chmod +x belay-linux`, then `./belay-linux`. On Arch, the AUR package (`yay -S belay`, PKGBUILD in `packaging/aur/`) installs the same binary. The first run also creates a Belay launcher in the applications menu, which is the double-click path: double-clicking the bare binary in a file manager does not run it (on KDE/Dolphin it shows a "Choose Application" dialog instead), so use the launcher or the terminal route.

Install from the command line, if that is your way:

```bash
curl -fsSL https://raw.githubusercontent.com/jfournier555/belay/main/packaging/install.sh | bash
```

```powershell
powershell -ExecutionPolicy Bypass -c "irm https://raw.githubusercontent.com/jfournier555/belay/main/packaging/install.ps1 | iex"
```

Linux installs `belay` to `~/.local/bin`; macOS installs `Belay.app` to `/Applications` and links `belay` to `~/.local/bin`; Windows installs to `%LOCALAPPDATA%\Programs\Belay` and adds it to your user PATH. Latest release by default. To pin one, download the script first (`BELAY_VERSION=0.18.3 bash install.sh`, or `.\install.ps1 -Version 0.18.3`). Re-running is safe: it overwrites the binary.

A bare `belay` with no arguments opens the dashboard the same way. `belay launch` does it explicitly, from any terminal. The CLI (`run`, `approvals`, `setup --wizard`, and the rest) stays as the power-user path.

The first run is setup in the dashboard: open Settings to pick an LLM (Ollama is the default, no key) and connect your sources, or fill the dashboard with demo data from the first-run banner. The CLI wizard (`belay setup`) asks the same questions from a terminal: one question with two answers, Fill with Demo data or Run Setup Wizard. Ollama is the default LLM and is not bundled with the app (it is a separate runtime): the wizard detects it and offers to install it for you. Your data (`.env`, approvals, memory, schedules, escalations) lives in your user data folder, never next to the app: `%APPDATA%\Belay` on Windows, `~/Library/Application Support/Belay` on macOS, `~/.local/share/belay` on Linux. At the end of the CLI wizard Belay creates a desktop launcher for you, so the next launch is a double-click.

Unsigned, first release: the app is not code-signed yet. The warnings, and what to click:
- **macOS:** Gatekeeper says Belay cannot be opened because the developer cannot be verified. Right-click (Control-click) `Belay.app`, choose Open, then click Open in the dialog.
- **Windows:** SmartScreen says Windows protected your PC. Click More info, then Run anyway. The installer is unsigned too, so it shows the same warning.
- **Linux:** no warning; the executable bit is the only step.

Build from source, if the download is not for you. One command, from clone to a running harness:

```bash
git clone https://github.com/jfournier555/belay.git
cd belay
bash bootstrap.sh
```

That creates `.venv`, installs the dependencies, installs Belay, copies `.env.example` to `.env` when `.env` is missing, prints one line about Ollama, then launches the first-run wizard. Re-running it is safe: an existing `.venv` is reused and an existing `.env` is left alone. It never asks you to activate anything, so it works the same from bash, zsh, and fish.

Windows, from source:

```powershell
git clone https://github.com/jfournier555/belay.git
cd belay
py -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt
.\.venv\Scripts\pip.exe install -e .
Copy-Item .env.example .env
.\.venv\Scripts\python.exe -m harness.run setup
```

Manual install, if the script is not for you:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/pip install -e .
cp .env.example .env
```

Python 3.11 or newer; without it the script prints one line telling you what to install, not a traceback. The commands above call the venv binaries directly (`.venv/bin/python`), so they work in bash, zsh, and fish alike with no activation step. If you prefer to activate the venv, use `source .venv/bin/activate` in bash/zsh or `source .venv/bin/activate.fish` in fish; plain `python` then works, but the bare `activate` script is bash syntax and fails in fish.

Then run the first-run wizard. It asks one question with two answers:

```bash
.venv/bin/python -m harness.run setup
```

1. **Fill with Demo data?** Seeds the stores with a fictional 10-account book across health states (healthy, at-risk, champion departed, expansion-ready, renewals in about 30/60/90 days): 44 drafts from all 32 agents at varying degrees of usage (6 approved, 3 edited, 2 rejected, 33 pending), the approved Monday brief (portfolio digest) as the centerpiece, a champion-departure scenario, an edit correction recorded as memory with a follow-up draft that uses it, 11 memory records, 2 schedules, and 1 open escalation, so the dashboard shows a lived-in harness instead of empty views. Core drafts are generated through Ollama when it is reachable (real responses); otherwise they are stub-labeled and the output says so plainly. Showcase drafts for the remaining agents are seeded demo content, labeled in the draft, with no LLM call, so seeding stays fast. Refuses to seed over real data without explicit confirmation; clear it anytime with `python -m harness.run setup --clear-demo`.
2. **Run Setup Wizard?** Walks the LLM provider choice plus the ten connectors (Salesforce, Slack, Gong, HubSpot, Gmail, Zoom, Zendesk, Linear, Google Calendar, CSV), writes them to `.env` preserving existing entries, and verifies each one live where a check exists. Secrets are never printed.

### The LLM: Ollama is the default

A new user gets real responses out of the box with no API key. The default LLM is **Ollama**, self-hosted and local (`llama3.1:8b`), reached at `http://localhost:11434`. The resolution order is: Ollama if reachable, then a configured API key provider, then the stub. The stub is the labeled fallback, never the silent default: every stub draft says so in its header.

If Ollama is not installed, the wizard offers to install it for you (official distribution only, explicit yes, exact command shown first): Linux via the official install script, macOS via Homebrew or the official download, Windows via winget or the official installer. After install it starts the server, verifies reachability, and offers to pull the model. Decline, and it falls back to an API key or stub.

To install Ollama by hand:

```bash
# Linux
curl -fsSL https://ollama.com/install.sh | sh
# macOS
brew install --cask ollama
# Windows
winget install Ollama.Ollama
```

Then pull the default model and start the server:

```bash
ollama pull llama3.1:8b
ollama serve
```

The wizard also lists the hosted providers it can talk to (OpenAI, OpenRouter, Groq, Together, DeepSeek, Mistral) plus a Custom endpoint for anything else OpenAI-compatible. Each provider entry carries its default base URL and model; the wizard prompts for the API key and model only. A provider picked in the wizard wins over a locally running Ollama: your choice is not overridden.

To go live with real accounts, fill in `.env` with the credentials you have (or run the wizard), then run without `--stub`:

```bash
.venv/bin/python -m harness.run run --agent renewal-desk --account "Acme Corp"
```

Missing credentials fall back to stub mode for that connector, so you can connect one source at a time. The account is the unit: every run names one account, and every agent works from it. Connect each source once in `.env`; there is no per-agent or per-subaccount setup, subaccounts follow the account hierarchy in your CRM.

## How it works

```
Job (free text or --agent + --account)
  -> Router (keyword first, small-model LLM only when ambiguous)
  -> Specialist agent (1 of 28, all implemented; see the table below)
  -> Tools (10 connectors, summary-first results)
  -> Draft
  -> Proof checklist (the agent self-checks "done" before queueing)
  -> Approval queue (a human approves, rejects, or edits)
  -> Only an approved draft leaves the harness
```

![Belay architecture: the AI model at the center, the harness around it.](assets/belay-diagram.png)

Three rules, enforced in code:
1. **Model-agnostic.** Any LLM that speaks the OpenAI-compatible chat API
   works: OpenAI, Ollama, vLLM, anything. Point `HARNESS_LLM_BASE_URL` at
   it. No vendor lock-in.
2. **Low token use is real architecture.** Small model for the router.
   Tools return summaries, never raw transcripts. A per-job token budget
   stops one bad tool call from blowing up the context window.
3. **A human reads the draft, not the whole thread.** No agent output is
   sent, posted, or acted on directly. Every draft goes to the approval
   queue first. Nothing writes back to Salesforce until a human approves
   it. The queue gates writes as well as sends: the updater agent drafts
   changes, and only an approved write draft executes, through the
   executor in harness/writeback.py. Rejected drafts never execute.

## Proof checklist

Each agent self-checks its draft against a proof checklist before it
reaches the queue, and every draft carries clickable deep links to the
records it cites, so the reviewer checks the source, not a score. The
checklist is a completeness gate, not a grade: each item is a fact the
draft must contain or a source it must have gathered, and one item
checks the draft carries source links at all. A failed item is a flag,
never a block: the draft still goes to the queue either way, and human
approval remains the final gate. No aggregate score is shown anywhere:
a score would let the reviewer trust the number instead of opening the
record.

The links are built by the harness, never by the model: the Salesforce
tools return record ids and the instance URL, the Slack tool carries
each message's permalink, and the harness turns those into Lightning
record links and Slack permalinks. The model is never shown a URL and
is told never to write one, so a link can never be hallucinated. In
stub mode the links point at clearly fake hosts (`.invalid`), so a
demo link can never be mistaken for a real record.

## Quick start

```bash
pip install -r requirements.txt

# Demo with no credentials and no network: stub data + stub LLM.
python -m harness.run run --agent renewal-desk --account "Acme Corp" --stub --show

# Free-text routing (the router picks the agent).
python -m harness.run run --text "draft a renewal plan for Acme Corp" --stub

# Value report with quantified time saved. The rate and the hours are
# explicit inputs, never assumed: --hourly-rate, or
# HARNESS_LOADED_HOURLY_RATE in the environment.
python -m harness.run run --agent value-finder --account "Acme Corp" --stub --hourly-rate 150 --hours-saved 10 --show

# See the thirty-two agents and the registered tools.
python -m harness.run agents
python -m harness.run tools

# Sweep the whole book for risk and rank it, worst first. No drafts
# are queued and no LLM is called: the sweep is risk-watcher's own
# harness-computed signals, ranked. The result is stored for the
# Overview page (and shown there on the next dashboard load).
python -m harness.run sweep --stub

# Review and approve the draft. <id> is a placeholder: copy a real
# draft id from `approvals list` (in fish, typing <id> literally
# errors, since < is a redirect).
python -m harness.run approvals list
python -m harness.run approvals show <id>
python -m harness.run approvals approve <id>
```

## With real credentials

Copy `.env.example` to `.env` and fill in what you have. Everything is
optional: missing credentials fall back to stub mode for that connector,
and the LLM falls back to Ollama when it is reachable, then to the stub
(when neither Ollama nor an API key is available).

```bash
cp .env.example .env
# HARNESS_LLM_API_KEY=...        (only for a hosted provider; Ollama needs no key)
# SALESFORCE_INSTANCE_URL=...    (e.g. https://mycompany.my.salesforce.com)
# SALESFORCE_ACCESS_TOKEN=...    (OAuth access token)
# SLACK_BOT_TOKEN=...            (xoxb-...)
```

Then run without `--stub`:
```bash
python -m harness.run run --agent renewal-desk --account "Acme Corp"
```

## The thirty-two agents

Each agent owns one job, not a schedule. Cadence is the scheduler,
a separate architecture piece.

| Agent | Status | What it does |
|---|---|---|
| renewal-desk | implemented | Drafts a renewal plan: health, risks, next steps. |
| briefer | implemented | Drafts a pre-meeting brief: snapshot, changes, questions. |
| scout | implemented | Finds new information: stakeholders, org changes, hiring signals. |
| onboarding-guide | implemented | Drafts onboarding plans and first-value checklists. |
| expansion-spotter | implemented | Finds expansion openings: usage gaps, new teams. |
| qbr-builder | implemented | Drafts a quarterly business review: outcomes, adoption, risks. Composes from prior renewal-desk, expansion-spotter, and voice-of-customer drafts when they exist; gathers directly otherwise. |
| advocate-finder | implemented | Finds champions and advocates: who uses it most, who praises it, how much influence each carries, and which champions changed jobs. |
| voice-of-customer | implemented | Summarizes customer feedback: requests, pain points, sentiment. |
| value-finder | implemented | Finds realized and unrealized outcomes in money or time: time saved, revenue protected, gaps not yet captured. Every dollar figure is labeled measured or modeled with its basis. |
| salesforce-updater | implemented | Drafts Salesforce changes for approval: field changes, activity logs, stage moves. The draft carries a dry-run preview (old -> new) and the write plan; nothing applies until a human approves it. |
| risk-watcher | implemented | Watches for churn signals: champion departure, ticket spikes, stalled renewals, sponsor disengagement. Drafts a risk brief with signals ranked by severity (harness-computed), evidence, and a next step. On champion departure it asks whether the mandate changed, who the successor is, and what the successor's priorities are. With no signals the draft is a clean bill. Composes from prior renewal-desk, advocate-finder, and voice-of-customer drafts when they exist; gathers directly otherwise. |
| escalation-manager | implemented | Owns escalations end to end: drafts the escalation plan (situation with evidence, people to loop in, the ask, exec update and customer comms as drafts, fallback if it does not land) for high-severity signals, and tracks each escalation open, escalated, resolved in one file per signal per account. A second run for the same signal drafts a status note, not a second plan; approving a plan moves its record to escalated; a resolved record stays resolved. Composes from prior risk-watcher, renewal-desk, and voice-of-customer drafts when they exist; gathers directly otherwise. |
| competitive-defense | implemented | Watches for displacement risk: competitor mentions, evaluation signals, champion doubt. Drafts a defense brief with threats ranked by severity (harness-computed), evidence with its source, where the account is vulnerable, the wedge to hold the account, and the proof points to use. A rival is named only when the gathered records name one. With no signals the draft is a clean bill. Composes from prior voice-of-customer, expansion-spotter, and risk-watcher drafts when they exist; gathers directly otherwise. |
| stakeholder-mapper | implemented | Builds the relationship map: users, champions, economic buyers, blockers, and how they connect. Each person carries a role and an influence score (harness-computed, from observable signals only), the evidence behind both, and the relationships the records show. A role the records do not support stays unknown; the coverage gaps (no economic buyer, a departed champion with no successor named, a stakeholder known only by a display name or handle) are named, never papered over. With no people the map is empty. Composes from prior advocate-finder, risk-watcher, and voice-of-customer drafts when they exist; gathers directly otherwise. |
| case-triage | implemented | Triages the incoming cases, tickets, and issues: Salesforce cases, Zendesk tickets, Linear issues, and Gmail threads that read like support requests. Drafts a triage brief with the items grouped by subject across systems, ranked by priority (harness-computed from severity, age, and blocking impact), each with a suggested owner and a draft first response or internal summary. Items that are stale, duplicated across systems, or already covered by another agent's draft are flagged, not re-triaged. With no open items the draft is a clean bill. Composes from prior risk-watcher, escalation-manager, and voice-of-customer drafts when they exist; gathers directly otherwise. |
| champion-change | implemented | Catches a champion departure and rebuilds the relationship map: the departed champion with the evidence, the relationship-map impact, ranked successor candidates (a title is claimed only with a source link), and the rebuild plan from the Champion Departure playbook's 7/14/30 spine. With no champion on record the draft names the gap, never a departure. Composes from prior advocate-finder, stakeholder-mapper, and risk-watcher drafts when they exist; gathers directly otherwise. |
| handoff | implemented | Drafts the handoff brief for an inherited account: the account's current state, open items ranked by urgency (harness-computed), risks flagged with evidence, the champion and stakeholder picture, what is already in flight (pending drafts, scheduled jobs, open escalations), and the first-week actions for the new CSM. A missing previous owner or missing history is a named gap, never an error. Composes from prior briefer, renewal-desk, risk-watcher, stakeholder-mapper, and champion-change drafts when they exist; gathers directly otherwise. |
| adoption-gaps | implemented | Finds features and teams bought but never used: unused seats, unused features, unonboarded teams, ranked by value at stake (harness-computed). A gap without evidence is dropped, never drafted; where usage data is missing the draft names what to collect instead of guessing. Composes from prior expansion-spotter and value-finder drafts when they exist; gathers directly otherwise. |
| call-recap-and-commitments | implemented | Tracks what was promised on calls and who owns it: a short recap (discussed, decided, left open) plus a commitments table with owner, due date, and status (new, carried over, overdue). Commitments are harness-computed from Zoom action items, Gong key points phrased as an action, and transcript sentences with a first-person promise; a commitment without a source excerpt is dropped, never drafted, and an ownerless commitment is flagged, never assigned by guess. A prior commitment the new material shows as done is closed since the last recap. Composes from prior call-recap drafts when they exist; gathers directly otherwise. |
| trust-repair | implemented | Recovers trust after an outage, a bad escalation, or a missed promise: the trust-hit summary with evidence, the impact on relationships and renewals, and a recovery plan (acknowledge and own it, fix it, the follow-up cadence, the proof the customer will see). The hit, the impact, and the plan are harness-computed; each step names an owner and a date where the evidence supports one, and says so where it does not. With no incident named anywhere the draft names the gap, never a recovery for a failure that did not happen. Composes from prior escalation-manager, risk-watcher, call-recap-and-commitments, and case-triage drafts when they exist; gathers directly otherwise. |
| ebr-prep | implemented | Prepares an executive business review for a specific executive meeting, distinct from qbr-builder's quarterly cadence deck: outcomes and value delivered, not activity, and ends with an ask (a renewal, an expansion, or a decision the executives must make). The executive summary, the value figures, the risks and their mitigations, the ask, the executive audience, and the last review's goals are harness-computed; every number carries a source, and a missing number is named as a gap. Composes from prior qbr-builder, briefer, value-finder, expansion-spotter, risk-watcher, adoption-gaps, trust-repair, stakeholder-mapper, and call-recap-and-commitments drafts when they exist; gathers directly otherwise. |
| churn-post-mortem | implemented | Documents why a churned account left and hands the record to sales for a future re-approach, not a CS win-back: the churn reason with evidence, what was lost, and the re-approach plan (when, who, what would have to change) with a do-not list for the SDR. The reason, the timing, and the contact are harness-computed; a reason is claimed only when evidence names it, the window comes from a named date, the replacement contract's renewal, or a cooling-off window counted from the closed-lost date (labeled proposed), and the contact is a successor, the departed champion at a named new company, or the account owner. With no evidence the draft names the gap instead of inventing a reason, a window, or a contact. Composes from prior risk-watcher, escalation-manager, champion-change, trust-repair, call-recap-and-commitments, adoption-gaps, renewal-desk, and briefer drafts when they exist; gathers directly otherwise. |
| inbox-triage | implemented | Triages the inbox for an account: sorts incoming messages by urgency, flags what needs action vs. what can wait, drafts first replies for the urgent ones. |
| portfolio-digest | implemented | Drafts a weekly portfolio digest across the whole book: health changes, what moved, what needs attention, and the accounts to act on first. |
| at-risk-report | implemented | Drafts a deep-dive report on one at-risk account: the signals, the evidence, the severity, and the save plan. |
| health-drop-diagnosis | implemented | Diagnoses why an account's health score dropped: traces the drop back to the signal that caused it and names the fix. |
| customer-health-review | implemented | Runs a periodic health review on an account: scores it, flags what changed since the last review, and names the next actions. |
| churn-save-plan | implemented | Builds the save plan for an account at churn risk: the outreach sequence, the escalation path, and the win-back offer. |
| outbound-sequence | implemented | Drafts a four-touch outbound sequence for an existing account (reason, bump, channel switch, breakup) with a harness cadence table and stop conditions. Nothing sends without approval; each touch goes by hand. |
| success-plan-tracker | implemented | Tracks joint outcomes, dated milestones, and drift from what was promised. |
| contract-billing-checker | implemented | Checks seats vs use, true-up or shelfware, notice window, and escalator against the record before renewal. Read-only. |
| procurement-navigator | implemented | Maps budget, security review, legal, and signature stages, each evidenced or named an open unknown. |

## Composition

Agents build on each other's outputs. The approval queue is the only
channel between them: no new store, no new framework.

The first use is qbr-builder. When prior drafts from renewal-desk,
expansion-spotter, and voice-of-customer exist for the account, the
QBR is built from those drafts instead of re-gathering the same
context. Only the account record is gathered directly. The composed
draft carries the deep links from its source drafts, and a
harness-written line names the agents it was composed from.

When no prior drafts exist, qbr-builder gathers directly, exactly as
before. Composition is an optimization, never a hard dependency.

The second use is risk-watcher. When prior drafts from renewal-desk,
advocate-finder, and voice-of-customer exist for the account, the risk
brief is built from those drafts; only the fresh risk signals (account
record, champion job changes, champion list, Zendesk tickets, Salesforce
cases) are gathered directly.

The third use is escalation-manager. When prior drafts from
risk-watcher, renewal-desk, and voice-of-customer exist for the account,
the escalation plan is built from those drafts; only the fresh
escalation signals (account record, opportunities, cases, champion job
changes, champion list, Zendesk tickets) are gathered directly.

The fourth use is competitive-defense. When prior drafts from
voice-of-customer, expansion-spotter, and risk-watcher exist for the
account, the defense brief is built from those drafts; only the fresh
competitive signals (account record, opportunities, champion list,
Gmail, Gong, Zoom, Zendesk, Slack) are gathered directly, and
Salesforce cases are left to the source drafts.

The fifth use is stakeholder-mapper. When prior drafts from
advocate-finder, risk-watcher, and voice-of-customer exist for the
account, the map is built from those drafts; only the fresh person
signals (account record, champion list and job changes, Gmail, Gong
calls, Zoom recordings, Slack) are gathered directly, and the
transcripts are left to the source drafts.

The sixth use is case-triage. When prior drafts from risk-watcher,
escalation-manager, and voice-of-customer exist for the account, the
brief is built from those drafts as well as the fresh gather: an item
the other agents already covered is flagged, not re-triaged. The
items themselves are always gathered directly (cases, tickets,
issues, Gmail threads); they are the job, not the context.

## Memory

The harness remembers what the human decided. Every decision in the
approval queue is recorded for that draft's account: approved,
rejected, and edited. An edit stores the correction itself, a diff
when the change is small, the edited text when the draft was
rewritten. The next run for the same account loads that memory as
context, newest first, bounded by the token budget. Fresh tool results
still come first; memory only spends what the budget has left.

Memory never crosses accounts, and it is local only: one JSON file
(`memory.json`, `HARNESS_MEMORY_FILE` to move it). Nothing in it is
ever sent anywhere. At most 50 records are kept per account.

```bash
# Run cold, without memory.
python -m harness.run run --agent renewal-desk --account "Acme Corp" --no-memory

# Inspect one account's memory, or forget it.
python -m harness.run memory show "Acme Corp"
python -m harness.run memory clear "Acme Corp"
python -m harness.run memory accounts
```

## Write-back

The first write tools plus approval-gated execution. The updater agent
drafts Salesforce changes for an account (field changes, activity logs,
stage moves) from the account context other agents gathered. The draft
carries a harness-computed dry-run preview (old -> new for every
change) and the machine-readable write plan. Nothing executes until a
human approves the draft in the queue; the executor in
harness/writeback.py then runs the plan, exactly once per change, and
records the result on the draft. A rejected draft never executes. A
failed change can be retried by approving again; a change that already
applied is never run twice, so an activity log is never created twice.

```bash
# Draft a stage move and an activity log (stub mode: simulated, nothing changes).
python -m harness.run run --agent salesforce-updater --account "Acme Corp" --stub \
  --change "stage 006STUB000000001 Closed Won" \
  --change "log 001STUB000000001 Call with Acme Corp | Discussed renewal" --show

# Review the preview, then approve: the write applies and is recorded.
python -m harness.run approvals show <id>
python -m harness.run approvals approve <id>
```

Changes are named explicitly with `--change`, repeatable:
`update <Object> <id> <Field>=<value>[, ...]`, `stage <id>
<StageName>`, `log <id> <Subject> [| <Description>]`. In stub mode a
write reports what would change and changes nothing; the result is
marked simulated, so a demo can never be mistaken for a real change.
Editing a write draft's text does not change its write plan; to change
what will execute, re-run the updater.

## Escalations

Escalation-manager owns escalations end to end. When a high-severity
signal fires (from a risk-watcher brief or from its own gather), it
drafts the escalation plan: the situation with evidence and deep links,
the people to loop in (account owner, active champions), the ask, the
exec update and the customer comms as drafts, and what happens if it
does not land. The plan, the ask, and the fallback are harness-written,
never model prose.

One record per signal per account lives in the escalation store
(`escalations.json`, `HARNESS_ESCALATIONS_FILE` to move it), with three
states: open, escalated, resolved. A second run for the same signal
drafts a status note, not a second plan. Approving a plan in the queue
moves its records to escalated. A rejected plan leaves its records
open: the human rejected the plan, not the risk, so the next run may
draft again (the rejection is in memory, so the next draft knows).
Resolving is a human decision only, two paths: the `escalations
resolve` command, or approving a closure draft the agent wrote when the
signal was no longer detected in a fresh gather. A resolved record
stays resolved even if the signal fires again, and the agent never
resolves a record on its own.

```bash
# Draft an escalation plan for the account's high-severity signals.
python -m harness.run run --agent escalation-manager --account "Acme Corp" --stub --show

# See the escalation records and their states.
python -m harness.run escalations list
python -m harness.run escalations show <id>

# Close one out, once the underlying issue is fixed.
python -m harness.run escalations resolve <id>
```

## Scheduling

A schedule names an agent, an account, and a cadence: daily or weekly,
at a wall-clock time in a named timezone. The scheduler runs due jobs
through the same path as a manual `run`, so a scheduled run drafts
into the approval queue exactly like a typed one: it never writes
back without human approval, it respects the per-job token budget and
the memory controls, and a failed run is logged on its schedule and
does not block the next job. A missed run fires once, not once per
missed cadence.

```bash
# A daily briefer at 07:00 Los Angeles time.
python -m harness.run schedules add --agent briefer --account "Acme Corp" --cadence daily --time 07:00 --timezone America/Los_Angeles

# A weekly renewal check on Mondays.
python -m harness.run schedules add --agent renewal-desk --account "Acme Corp" --cadence weekly --weekday Mon --time 08:00 --timezone America/Los_Angeles

python -m harness.run schedules list
python -m harness.run schedules remove <id>

# Run due jobs once, then exit. The mode a system cron calls.
python -m harness.run scheduler --once

# Or run the daemon: it holds a lock so two cannot run at once, wakes
# when the next job is due, and stops cleanly on Ctrl-C.
python -m harness.run scheduler
```

Schedules live in one JSON file (`schedules.json`, `HARNESS_SCHEDULES_FILE`
to move it), human-editable, same file-backed pattern as the approval
queue and memory. The daemon reloads it every cycle, so edits take
effect without a restart.

## MCP client

Until the MCP client, the harness only called its own connector tools
in-process; the MCP servers in `connectors/` were standalone, for
other clients to call. The MCP client turns that around: it connects
to MCP servers the user already runs, over stdio or SSE, and
registers their tools in the registry alongside the built-ins. That
is the multiplier: instead of building connectors one by one, Belay
can use any MCP server the user already has connected.

Servers live in one JSON file (`mcp-servers.json`,
`HARNESS_MCP_SERVERS_FILE` to move it), human-editable, same
file-backed pattern as schedules and memory. A missing file means no
external servers. In the packaged app, an external stdio server whose
command is `python` needs a real Python on PATH; the built-in
connectors run inside the app and are unaffected.

```bash
# A stdio server: the harness's own Gmail server, as an external server.
python -m harness.run mcp-servers add --name gmail --stdio "python -m connectors.gmail.server" --read-only

# An SSE server.
python -m harness.run mcp-servers add --name docs --sse https://example.com/mcp

# List servers and their live status (tool count, or why unreachable).
python -m harness.run mcp-servers list
python -m harness.run mcp-servers remove gmail
```

External tools are namespaced by server (`gmail.gmail_search_messages`),
so a tool name can never collide with a built-in tool or with the same
tool from another server. Tool selection is by description: the job
text is scored against each external tool's name and description with
the same whole-word matching the router uses for agents, and only the
matching tools are called, with arguments filled from the job (the
account for account-like parameters, the account or job text for
search-like ones). A tool whose required arguments the job cannot fill
is skipped, never guessed.

Adapters: where an external tool's shape does not fit the harness, an
explicit adapter wraps it summary-first. Adapters are registered by
bare tool name (`register_adapter` in `harness/mcp_client.py`). The
shipped example adapts `gmail_search_messages`: it keeps only the
summary keys, caps matches at 5, and truncates excerpts to 200 chars,
so a full message body can never reach a prompt through that tool.

Safety: an external tool is a write tool unless its MCP annotations
declare `readOnlyHint=true`. A write tool is never selected for
gathering; it only ever runs through the approval-gated write-back
path, same as a built-in write tool. A server can also assert
read-only in its config (`--read-only`): the user states every tool
on that server only reads, which is how servers whose tools carry no
annotations become usable for gathering. The assertion is the user's
word, not a check, so assert it only for servers known to be
read-only. A server that fails to connect is reported and skipped,
never fatal. Connections are per call: each tool call opens a fresh
session, calls the tool, and closes it.

## MCP server mode

The other direction from the MCP client (v0.19.0): Belay itself is an
MCP server, so any MCP-capable client can call Belay's agents as tools.
The client lists the thirty-two agents, runs one for an account, and
works the approval queue. Agent runs draft into the queue only; a
human approves before anything leaves, exactly as the CLI does. A
write draft executes only through the approval choke point, once per
op, after approval.

```bash
python -m harness.mcp_server
# or: belay mcp
```

The server speaks MCP over stdio. Configure credentials with the same
env vars as the harness; without credentials it serves stub data
(`HARNESS_STUB=1` forces stub mode).

Tools: `belay_list_agents`, `belay_run_agent` (agent, account, optional
text, changes, stub), `belay_list_approvals`, `belay_approve_draft`,
`belay_reject_draft`.

Approval decisions can require a token: set
`BELAY_MCP_APPROVAL_TOKEN` in the server environment and pass the same
value as `approval_token` to the approve/reject tools. Treat it like a
password and supply it from the MCP client configuration, never from a
prompt. When the variable is unset, decisions still work but the server
warns on stderr that they are unauthenticated.

## Privacy switch and token ledger

Every model completion passes a privacy guard before the prompt leaves
the harness. Modes, set with `BELAY_PRIVACY_MODE` (per agent:
`BELAY_PRIVACY_MODE_<AGENT>`, for example
`BELAY_PRIVACY_MODE_BRIEFER=secrets_only`):

- **strict** (default): secrets, emails, phones, and detectable person
  and company names are replaced with deterministic placeholders
  (`[PERSON_1]`, `[COMPANY_1]`, `[SECRET_1]`) before the model sees the
  prompt, then restored in the draft before it reaches the approval
  queue.
- **secrets_only**: secrets are scrubbed, names stay. For research
  agents that need real names to look anything up.
- **bypass**: no scrubbing. Explicit opt-in only, and every bypassed
  completion is logged.

The scrubber is deterministic pattern matching, not named-entity
recognition: it catches labeled fields, emails, phones, key/token
shapes, and name-shaped sequences near labels and titles. It is a
guardrail, not a guarantee that every identifier is caught.

The token ledger records each completion: agent, model, route
(local/cloud/stub), input and output tokens. Counts the provider
reports are recorded as measured; counts Belay estimates are labeled
estimated. Read the receipt with `belay tokens`, or in the dashboard
token panel. The ledger reports calls and tokens only.

## Security notes

- Credentials live in the OS keychain. Reading secrets from the
  environment or `.env` now requires explicit opt-in:
  `BELAY_ALLOW_ENV_SECRETS=1`. Without it, env secrets are refused and
  the warning names the fix (`belay secrets migrate`). Existing
  `.env`-only installs must migrate or opt in.
- `belay update` requires the release `SHA256SUMS` listing and refuses
  to stage an asset it cannot verify against it. Binaries are not
  code-signed yet (no signing certificates), so the checksum proves
  the download matches the release listing, not publisher identity.
- Gathered connector context is fenced as untrusted data in agent
  prompts, and dashboard rendering escapes connector data.
- The eleven things AI-coded apps are accused of skipping, and where
  each one lives here (pinned by `tests/test_hardening_checklist.py`):
  rate limiting (per-connector and per-LLM-endpoint token buckets,
  `BELAY_CONNECTOR_RATE_PER_MIN` / `BELAY_LLM_RATE_PER_MIN`, plus
  backoff-and-retry on a provider 429); caching (TTL cache on gathered
  read-tool context, `BELAY_GATHER_CACHE_TTL_SECONDS`, invalidated on
  approval and writeback; write tools are never cached); error
  handling (a failing connector degrades to a recorded failure, the
  gather continues); input validation (change specs and dashboard
  inputs are parsed and rejected server-side before anything runs);
  secrets management (OS keychain first, environment secrets refused
  without `BELAY_ALLOW_ENV_SECRETS=1`, `.env` written `0600`); session
  management (per-launch dashboard token, foreign Host/Origin
  rejected before the token check); race conditions (atomic
  tmp-plus-rename store saves, scheduler flock); least privilege
  (Gmail and Calendar readonly OAuth scopes, write tools flagged and
  unreachable from gathering); authentication vs authorization (the
  dashboard token authenticates the local UI, approval authorizes a
  write, and MCP approve/reject can require their own token);
  server-side validation (the write executor refuses any tool not
  flagged as a write tool, whatever a draft claims); broken access
  control (only an approved draft's write plan executes, exactly once
  per op).

## Dashboard

The dashboard is the UI the CSM operates from, in seller language:
Today, Needs You, Book, Renewals, Alerts, Search, Ask, Memory,
Schedules, Escalations, CRM updates, MCP servers, Agents, Settings,
Help. All numbers come from real harness state, nothing invented.
Nothing sends without you.

- **Today:** the stat strip (accounts watched, at-risk drafts,
  drafts ready, advocates found) plus open escalations, due
  schedules, accounts with memory, write drafts pending, sources,
  activity, token use under Activity detail, and the risk sweep:
  the whole book ranked by risk-watcher's signals (severity, then
  renewal proximity), with a Run sweep button. A sweep runs on
  demand, never on page load, so the 30-second state poll stays
  fast. High-severity sweep rows become risk notifications.
- **Needs You:** every draft with a plain summary first, its checks
  one tap away (pass/fail counts always visible), unknowns, and
  source links; approve, edit, and reject call the same approval
  queue the CLI uses, and an edit is recorded as memory with the
  correction. An approved QBR draft exports as a branded PDF
  (key figures pulled at export time, citations and sources
  listed, export recorded in the audit log; pending, edited, and
  rejected drafts refuse).
- **Renewals:** the renewal calendar by month, overdue first, with
  next 30/60/90-day windows. Dates are calendar dates, never
  timezone-shifted; a missing amount is unknown, never guessed.
- **Alerts:** risk notifications and engagement alerts, batched by
  account and deduped so repeats refresh one row instead of
  stacking. Engagement feeds are free per-account Google Alerts /
  Talkwalker / RSS URLs, no keys, fetched only on demand.
- **Search:** drafts and memory, searched live from the stores.
  There is no index to go stale.
- **Memory:** per-account records, newest first, with the correction
  on edited drafts; forget one account from here.
- **Schedules:** every schedule with its next run time and last-run
  state; add and remove from here.
- **Escalations:** every escalation record with its state; resolve
  one from here, with a note.
- **CRM updates:** write drafts with their plan and, once approved,
  what applied, op by op.
- **MCP servers:** configured external servers; add and remove from
  here, and probe one to list its tools or see why it is unreachable.
- **Agents:** the thirty-two agents, one line each, with last-run state.

When a store is empty the view says so; a missing or corrupt store
file renders as an empty view, never a crash. Everything is a draft
until a human approves it.

```bash
python -m harness.run dashboard
# or: python -m harness.dashboard
```

Then open http://127.0.0.1:8000. Local-only, localhost, protected by a
per-launch request token: the server generates a random token when it
starts, injects it into the page, and the page sends it back on every
POST/DELETE, so a webpage open in the browser cannot forge a call.
A request with a foreign Host or Origin header is rejected. The user
never sees the token and never types it. Approve
and reject buttons call the same approval queue the CLI uses.

## Architecture (all shipped)

Architecture first, then agents. All shipped and current.

| Piece | Target | What it will do |
|---|---|---|
| dashboard | v0.8.0 (shipped) | Local web UI over the live harness state, one interface for the whole harness: overview, queue (approve/edit/reject), memory, schedules, escalations, write-back, MCP servers, agents. Pulled forward at Justin's Nov 20 decision; the spec reserves v2.0.0 for a major new capability family. |
| composition | (shipped) | Agents build on each other's outputs; the QBR is built from renewal-desk, expansion-spotter, and voice-of-customer drafts, falling back to direct gathering when no prior drafts exist. |
| memory | (shipped) | Persistent memory across runs: past drafts, decisions, and corrections per account, injected as context next run, bounded by the token budget. Capture in the approval queue; edits store the correction itself. Local only, never crosses accounts. |
| write-back | (shipped) | The first write tools plus approval-gated execution. The Salesforce updater agent drafts field changes, activity logs, and stage moves; only an approved write draft executes, exactly once per change. |
| scheduling | (shipped) | A daemon that runs the harness on its own, so watch agents actually watch: file-backed schedules (daily/weekly, named timezone), a run-once mode for system cron, a single-instance daemon, scheduled runs draft into the approval queue only. |
| MCP client | (shipped) | A harness-side MCP client that picks up MCP servers the user already has connected: stdio and SSE, namespaced tools, selection by description, adapters, write-flag safety. |
| MCP server mode | v0.19.0 (shipped) | Belay itself as an MCP server over stdio: list agents, run one for an account, work the approval queue. Agent runs draft into the queue only; writes execute only through the approval choke point, once per op, after approval. |

## Agents (all shipped)

| Agent | Target | What it will do |
|---|---|---|
| risk-watcher | (shipped) | Watches continuously for churn signals: usage drops, ticket spikes, champion departure, sponsor disengagement. When a champion leaves, it asks whether the org mandate changed, names the successor question, and validates the successor's priorities. |
| escalation-manager | (shipped) | Owns escalations end to end: drafts the escalation plan (situation, people, ask, exec update, customer comms, fallback) for high-severity signals, and tracks each escalation open, escalated, resolved, one record per signal per account. |
| competitive-defense | (shipped) | Watches for displacement risk: competitor mentions, evaluation signals, champion doubt. Drafts the defense brief: threats ranked by severity (harness-computed), evidence with its source, the vulnerability, the wedge to hold the account, and the proof points to use. A rival is named only when the records name one. |
| stakeholder-mapper | (shipped) | Builds the relationship map: users, champions, economic buyers, blockers, and how they connect. Records influence, not just titles. |
| case-triage | (shipped) | Triages incoming cases, tickets, and issues: groups them by subject across systems, ranks them by priority (harness-computed), and drafts a first response or internal summary per item with a suggested owner. Stale, duplicated, or already-covered items are flagged, not re-triaged. |

## Connectors

| Connector | Status | Tools |
|---|---|---|
| Salesforce | v0.2, writes | `salesforce_get_account`, `salesforce_list_opportunities`, `salesforce_list_cases`, `salesforce_update_fields`, `salesforce_log_activity`, `salesforce_move_stage` |
| Slack | v0.2 | `slack_search_messages`, `slack_list_channels`, `slack_get_thread` |
| Gong | v0.8.2 | `gong_list_calls`, `gong_get_call_summary`, `gong_search_transcripts` |
| HubSpot | v0.8.3 | `hubspot_get_company`, `hubspot_list_deals`, `hubspot_list_tickets` |
| Gmail | v0.8.4 | `gmail_search_messages`, `gmail_get_thread` |
| Zoom | v0.8.5 | `zoom_list_recordings`, `zoom_get_recording_summary`, `zoom_search_transcripts` |
| Zendesk | v0.8.6 | `zendesk_list_tickets`, `zendesk_search_tickets`, `zendesk_get_ticket` |
| Linear | v0.8.7 | `linear_list_issues`, `linear_search_issues`, `linear_get_issue` |
| Google Calendar | read-only | `gcal_list_events`, `gcal_get_event` |
| CSV accounts | v0.18.0, read-only, local file | `csv_list_accounts`, `csv_get_account`, `csv_list_opportunities`, `csv_list_cases` |

Each connector exposes its tools two ways, from one implementation
(`tools.py`): in-process, through the harness tool registry (the v0.2 path),
and as a standalone MCP server (`server.py`, FastMCP over stdio) that any
MCP-capable LLM can call. Run a connector as an MCP server with:

```bash
python -m connectors.salesforce.server
python -m connectors.slack.server
python -m connectors.gong.server
python -m connectors.hubspot.server
python -m connectors.gmail.server
python -m connectors.zoom.server
python -m connectors.zendesk.server
python -m connectors.linear.server
python -m connectors.gcal.server
python -m connectors.csv.server
```

The MCP servers are also callable from the harness via an MCP client:
external servers connect over stdio or SSE and their tools
register in the registry, namespaced by server, alongside the
in-process connector tools.

## What is real vs scaffolded

**Real, tested (1,664 tests; 1,661 passing, 3 skipped pending workflow scope):**
- Router (explicit, keyword, small-model LLM, default), tool registry
  (summary-first), approval queue (file-backed, persists), token budget,
  stub LLM, OpenAI-compatible LLM client (tested with a mocked transport).
- All thirty-two agents, end to end, in stub mode: renewal desk, briefer,
  expansion spotter, onboarding guide, scout, qbr builder, advocate
  finder, voice of customer, value finder, Salesforce updater, risk
  watcher, escalation manager, competitive defense, stakeholder
  mapper, case triage, champion change, handoff, adoption gaps, call recap and commitments,
  trust repair, ebr prep, churn post-mortem, inbox triage, portfolio
  digest, at-risk report, health-drop diagnosis, customer health
  review, churn save plan, outbound sequence, success-plan
  tracker, contract-billing checker, and procurement navigator.
- Write-back: the updater agent drafts changes with a harness-computed
  dry-run preview; only an approved write draft executes, exactly once
  per change, and rejected drafts never execute; stub writes simulate
  and change nothing.
- Anti-shortcut checks (v0.20.10): an LLM ready indicator in the
  dashboard header (dot plus model name, green ready, red down, amber
  unknown or stub, light probe, no generation call); a router
  confidence floor that asks a clarifying question when a request ties
  between agents instead of guessing, with an Ask more / Balanced /
  Ask less setting (Balanced default); a required-sources contract
  (the five core agents in v0.20.10, all agents in unreleased
  v0.20.11; outbound-sequence carries the contract from day one), where a missing required input surfaces as an
  unknown question in the draft, the proof checklist, and the approval
  queue, never filler; and `belay eval`, 42 golden cases (15 core,
  one missing-input case for each other agent) against the demo book
  plus routing calibration checks, deterministic only; the Phase C LLM judge is a separate
  report-only surface and never gates.
  Phase A also resolves router keyword ownership ("save plan",
  "business review", "stakeholder", "at-risk" have one owner each),
  gives the five thin agents harness-computed evidence blocks, brings
  the escalation-manager proof checklist to core parity, and composes
  the portfolio digest from prior risk/health drafts when they exist.
  Limits: the router floor is
  keyword-margin based and crude, it stops tied guesses and does not
  prove the chosen agent is right; the required-inputs check proves a
  source was gathered, not that it was fresh or complete; evals run on
  the stub model and prove harness plumbing, not real-model writing
  quality; a hosted provider shows ready on configuration alone and is
  not live-verified.
- Capability (unreleased v0.20.11 Phase B): live-store search across
  drafts and memory (dashboard and `belay search`, no index);
  renewal calendar by month with overdue and 30/60/90-day windows
  (dashboard and `belay renewals`); one-click branded QBR PDF from
  an approved qbr-builder draft only, key figures auto-pulled at
  export time, citations and sources listed, every export appended
  to the audit log, refusals write and audit nothing; risk
  notifications from the sweep (high severity by default, deduped,
  batched by account, acknowledged items reopen after a 7-day
  cooldown) and free per-account engagement-alert feeds (Google
  Alerts / Talkwalker / RSS URLs, no keys, fetched on demand,
  deduped by item); the outbound-sequence agent (roster 29, with
  required-inputs contract and eval case from day one); PyPI
  packaging metadata and package data verified by building a wheel
  locally (not published); seller-language dashboard (Today, Needs
  You, Book), plain summary first on draft cards with checks
  expandable, warm dark theme, mobile layout with sticky
  Approve/Edit/Reject. Limits: search is a linear scan of local
  stores, sized for one seller's book; the QBR PDF is stdlib
  typography, no charts, non-Latin-1 characters render as "?";
  notifications cap at 500 rows (acknowledged history drops
  first); alert feeds check only when asked, there is no
  background polling; connectors remain not live-verified, so KPI
  pulls and calendar rows are only as real as the configured
  source (stub or CSV in the demo).
- Phase C (unreleased v0.20.11): hybrid search (`belay search
  --mode bm25|hybrid`, dashboard `mode=`): BM25 always, local
  Ollama embeddings only when BELAY_EMBED_MODEL is set, RRF
  fusion with BM25 weighted above embeddings, exact-phrase/title
  rerank, degrade to BM25 named in mode_used when no model or
  the model errors, BM25-vs-hybrid baseline comparison in code;
  LLM judge (`belay judge <id>`): fixed rubric locked in code
  (grounded, unknowns honest, actionable, seller voice, concise),
  report only, never approves or gates, stub-safe unavailable
  with no invented scores; account health timeline (`belay
  health <account>`, /api/health-timeline) from health/risk
  drafts, memory, and book rows, movement stated, nothing
  interpolated; dynamic approval thresholds (light/balanced/
  strict preset, BELAY_APPROVAL_PRESET): review level scales
  with amount, risk language, and write plans, hard floor that
  failed proof or open unknowns is never standard, never
  auto-approve, never bypass proof; three new agents
  (success-plan-tracker, contract-billing-checker,
  procurement-navigator, roster 32) each with required-inputs
  contract, eval golden case, and demo showcase draft; toolbar
  dropdown: Today, Needs You, Book, Ask Belay always visible,
  one More menu (Renewals, Alerts, Search, CRM updates,
  Activity, Settings, then Memory/Schedules/Escalations/MCP
  servers/Agents/Help), alerts badge on More itself, ESC and
  arrow keys, mobile chips plus accordion panel. Limits:
  hybrid semantic quality is only as good as the configured
  local embedding model and is unproven against a real book;
  judge scores are one model's opinion against the rubric, not
  ground truth; timeline points exist only where a draft or
  record stated a band; thresholds read amounts from the draft
  text when the job carries none, so a draft quoting a large
  unrelated figure reviews stricter, never looser.
- Proof checklist: every agent self-checks its draft against a "done"
  checklist before queueing, and every draft carries clickable deep
  links to the records it cites; failures are flagged in the draft
  metadata and shown in `approvals show`, never a block, and no
  aggregate score is shown anywhere.
- Salesforce, Slack, Gong, HubSpot, Gmail, Zoom, Zendesk, and Linear MCP servers: verified over the real MCP protocol
  (a client connected over stdio, listed tools, called one, got a result).
- The demo loop (`run` -> draft -> approval queue) in stub mode.
- Scheduling: file-backed schedules (daily/weekly, named timezone),
  a run-once mode for system cron, and a single-instance daemon.
  Scheduled runs draft into the approval queue only; a failed run is
  logged on its schedule and never blocks the next job.
- MCP client: stdio and SSE servers connect over the real MCP
  protocol and their tools register namespaced by server; tools are
  selected by description and called with arguments filled from the
  job; a server that fails to connect is reported and skipped; write
  tools are never gathered, only approval-gated execution runs them.
- The dashboard (v0.8.0): local FastAPI server
  reading the live store files. Overview, approval queue with
  completeness checks, source links, and working approve/edit/reject,
  memory, schedules, escalations, write-back, MCP servers, agents.
  Every number comes from harness state; an empty store renders an
  honest empty state, and a corrupt store file degrades to empty,
  never a crash.

**Written, not verified against a live system:**
- The live Salesforce REST/SOQL calls, the live Slack Web API calls,
  the live Gong REST API calls, the live HubSpot CRM API calls, the
  live Gmail API calls, the live Zoom API calls, the live Zendesk API
  calls, the live Linear GraphQL API calls,
  and the live Salesforce write calls (PATCH for field changes and
  stage moves, POST for activity logs). They are real code, written
  against the documented APIs, but no credentials were available while
  building v0.2 (Salesforce/Slack), v0.8.2 (Gong), v0.8.3 (HubSpot),
  v0.8.4 (Gmail), v0.8.5 (Zoom), v0.8.6 (Zendesk), v0.8.7 (Linear),
  or write-back (Salesforce writes), so they have not run
  against a real org, workspace, Gong account, HubSpot portal, mailbox,
  Zoom account, Zendesk instance, or Linear workspace.
  Treat them as "written, not verified" until someone runs them with
  real credentials. Stub mode is what runs in the demo and the tests.

**Shipped, nothing scaffolded left:**
- Architecture pieces: composition, memory, write-back, scheduling, MCP client.
- New agents: risk-watcher, escalation-manager, competitive-defense, stakeholder-mapper, case-triage.
- Finished dashboard.

## Adding a connector

Copy `connectors/slack/` to `connectors/<name>/`. Write the pure tool
functions in `tools.py` (plain functions, return dicts, summary-first).
Wrap them in `server.py` with FastMCP. Register them in
`harness/run.py` `build_registry()`. Add the env vars to `.env.example`.
See `connectors/base.py` for the pattern, and `connectors/gong/` for a
worked example of a built connector.

## Related work

- [MCP Readiness Checker](https://jfournier.net/tools/mcp-readiness/):
  scores whether a team is ready to run agents against their data. Run
  it before wiring this harness to a real org.
- ["AI is taking the admin. The judgment is the job."](https://jfournier.net/articles/ai-admin-judgment/):
  the positioning piece this harness follows from.

## License

MIT. See [LICENSE](LICENSE).
