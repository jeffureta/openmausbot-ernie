---
name: ernie-octopus
description: Manage Octopus Energy UK accounts via erniectrl with plain American English explanations and Strict Draft-First guardrails.
---

# Ernie Octopus Energy Skill

Use `python3 -m erniectrl.cli --json ...` for all operations:

0. **Authentication**:
   - Primary live setup (recommended; `/api-access/` may 404 on newer accounts): `auth login --email user@example.com` (prompts for password or reads `ERNIE_PASSWORD` / `--password-stdin`)
   - Recover an existing Chrome profile session: `auth recover`
   - Alternative API key setup: `auth configure --account A-DEMO0001 --api-key sk_live_DEMO_KEY --transport auto`
1. **One-Shot Status & Sync** (read-only commands fall back to cached SQLite data with `cached_offline: true` when unauthenticated):
   - Default one-shot check: `erniectrl status --json --compact` (returns account, balance, AutoPay health, and freshness in a single compact payload)
   - Incremental smart-TTL sync: `sync --scope all --days 30` (use `sync --force` to bypass TTL and force a full live refresh)
   - `explain summary` / `explain balance` / `explain bill` / `explain usage --period week` / `explain tariff`
   - `usage graph --period <day|week|month> --fuel <all|elec|gas>` (display `ascii_chart`, summarize `insights.plain_summary`, and share `html_path`)
2. **Briefings**:
   - `briefing weekly`
   - `briefing watch`
3. **Draft-First Mutations**:
   - Stage: `meter draft-reading`, `autopay draft-change`, `payment draft-oneoff`, `refund draft-request`, `tariff draft-switch`
   - Review & Execute (only after user confirmation): `drafts approve <id>` -> `drafts execute <id>`
4. **Harmless Perks**:
   - `perks list`, `perks opt-in <session_id>`, `perks wheel-spin`

## Operational Rules
- **Fail-Fast & Copy-Paste Diagnostics**: On `ok: false` or non-zero exit, stop immediately, never scrape Gmail/SQLite, and reply with summary + `hint` + exact `copy_paste_report`.
- **Programmable `> 10s` ETA**: Run `erniectrl estimate <op> --json`; only announce `"It'll take me about [time]"` if `should_announce` is `true`.
- **Live Staged Progress Updates**: For multi-stage ops `> 10s`, run stage-by-stage and send brief plain-English updates between stages.
