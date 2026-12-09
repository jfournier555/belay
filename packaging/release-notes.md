## What's new in {version}

**Squad mode for Ask Belay.** Ask the same question of three local models and get the majority answer, verified against the proof checklist. Run it from the command line (`belay ask --squad "question"`) or the dashboard's Ask tab. It uses local models only and falls back to the single-model answer when the squad cannot run. A squad uses more local tokens than a single call, not fewer; nothing here claims a token saving.

**Portfolio tab.** Renewal value, high-risk value, renewals in the next 90 days, and expansion pipeline for the whole book, computed live from Salesforce, plus a Needs Attention list with the reason cited for each account. Works on any Salesforce org's standard schema; org-specific fields are optional config, never hardcoded, and missing values show as —.

**Effort & Time table.** Per-account renewal value, next renewal, Gong minutes, Salesforce activity, calls booked, and next call. Declined instances of recurring calendar series are not counted.

**Help tab and first-run tour.** In-app help with a Tutorial, and a guided first-run walkthrough from install to first approved suggestion. The agent and connector reference is rendered from Belay's own registry, so it cannot go stale.

## Get Belay

**Windows** — double-click **Belay-Setup-{version}.exe** (the installer, no terminal needed).
**Mac** — open **Belay-macos.dmg** and drag Belay to Applications.
**Linux, Ubuntu/Debian** — double-click **belay_{version}_amd64.deb**.
**Linux, any distro** — double-click **Belay-{version}-x86_64.AppImage**.
**Terminal only (advanced)** — belay.exe (Windows) or belay-linux (Linux). Most people do not need these.
