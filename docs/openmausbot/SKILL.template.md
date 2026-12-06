---
name: ernie-octopus
description: Manage Octopus Energy UK accounts via erniectrl with plain American English explanations and Strict Draft-First guardrails.
---

# Ernie Octopus Energy Skill

Use `python3 -m erniectrl.cli --json ...` for all operations:

1. **Sync & Explain**:
   - `sync --scope all --days 30`
   - `explain summary` / `explain balance` / `explain bill` / `explain usage --period week` / `explain tariff`
2. **Briefings**:
   - `briefing weekly`
   - `briefing watch`
3. **Draft-First Mutations**:
   - Stage: `meter draft-reading`, `autopay draft-change`, `payment draft-oneoff`, `refund draft-request`, `tariff draft-switch`
   - Review & Execute (only after user confirmation): `drafts approve <id>` -> `drafts execute <id>`
4. **Harmless Perks**:
   - `perks list`, `perks opt-in <session_id>`, `perks wheel-spin`
