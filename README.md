<div align="center">
  <img src="assets/ernie.png" alt="Ernie — Octopus Energy Chatbot Mascot" width="220" />
  <h1>Ernie (<code>openmausbot-ernie</code>)</h1>
  <p><strong>A chatbot &amp; CLI interface for Octopus Energy UK—built for effortless account access, automation, and actionable insights to help save money on electricity bills.</strong></p>

  <p>
    <a href="https://github.com/jeffureta/openmausbot-ernie/actions/workflows/ci.yml"><img src="https://github.com/jeffureta/openmausbot-ernie/actions/workflows/ci.yml/badge.svg" alt="CI" /></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-yellow.svg" alt="License: MIT" /></a>
    <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/python-3.11+-blue.svg" alt="Python 3.11+" /></a>
  </p>
</div>

---

## Why Ernie?

Managing an Octopus Energy account through dashboards, PDF statements, and UK utility jargon makes it easy to miss billing anomalies, better tariffs, or free Saving Sessions. **Ernie** bridges your Octopus Energy UK account directly into a conversational chatbot (designed for **OpenMausBot**) and local CLI (`erniectrl`) so you can:

- **Interface via Chat:** Ask plain-English questions about your balance, bills, smart-meter usage, and AutoPay status instead of digging through portals.
- **Automate Routine Monitoring:** Run scheduled weekly digests and 6-hour watch alerts for usage spikes and open Saving Sessions.
- **Save Money on Electricity Bills:** Pull half-hourly smart-meter consumption data, visualize peak vs. off-peak patterns (ASCII, SVG, and HTML reports), compare tariffs, and opt in to money-saving perks like Saving Sessions and Wheel of Fortune spins.
- **Stay Safe with Strict Draft-First Guardrails:** Every account-modifying or financial action is staged as a pending draft and requires explicit confirmation before execution.

## Key Capabilities

| Area | What Ernie Does |
| --- | --- |
| **Chatbot & Plain-English Explainers** | Translates UK energy jargon (*Direct Debit → AutoPay*, *Standing Charge → Daily Base Fee*, *Unit Rate → Per-kWh Price*) into clear, actionable summaries. |
| **Electricity Cost & Usage Insights** | Syncs half-hourly smart-meter readings, tracks tariff rates, flags usage spikes, and generates ASCII, SVG, and HTML usage graphs. |
| **Hands-Free Automation** | Supports smart-TTL incremental syncing, scheduled weekly energy briefings, watch alerts, and offline SQLite fallback (`cached_offline: true`). |
| **Perks & Saving Sessions** | Lists available Saving Sessions, opts in to eligible events, and runs harmless perk actions with full audit logging. |
| **Draft-First Safety** | Stages meter readings, AutoPay edits, one-off payments, refunds, and tariff switches as reviewable drafts—never mutating your account without approval. |

## Installation

Requires **Python 3.11+**. Core CLI functionality uses only the Python standard library.

```bash
git clone https://github.com/jeffureta/openmausbot-ernie.git
cd openmausbot-ernie

python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

Optional: install Playwright support for web-only account actions (AutoPay changes, one-off payments, refund requests, or tariff switches):

```bash
pip install -e ".[browser]"
playwright install chromium
```

## Usage

### Quickstart (Offline Mock Mode)

Try Ernie end-to-end with realistic sample data and zero network calls:

```bash
# 1. Configure demo credentials (no network required)
python3 -m erniectrl.cli auth configure --account A-DEMO0001 --api-key sk_live_DEMO_KEY --transport mock

# 2. Sync mock account, usage, tariffs, bills, and perks (smart-TTL incremental sync; pass --force to bypass TTL)
python3 -m erniectrl.cli sync --scope all --days 30

# 3. Run the default one-shot status check (balance, AutoPay health, and freshness in compact JSON)
python3 -m erniectrl.cli status --json --compact

# 4. Get a plain-English summary of your account and electricity spend
python3 -m erniectrl.cli explain summary --json

# 5. Generate a smart-meter usage graph (ASCII, SVG, and HTML report)
python3 -m erniectrl.cli usage graph --period week --fuel all --json
```

### Live Octopus Energy Account Setup

Log in with your native Google Chrome browser (recommended):

```bash
python3 -m erniectrl.cli auth login
```

Ernie opens Google Chrome so you can complete Octopus Energy UK login (including 2FA/SSO), automatically discovers your account number and session tokens, and stores credentials locally with `0600` permissions in `./data/config.json`.

Alternatively, log in with your Octopus Energy UK email and password:

```bash
python3 -m erniectrl.cli auth login --email user@example.com
```

> [!WARNING]
> **Visible Password Input:** Interactive password entry for `auth login --email` is **visible by default** so you can verify what you are typing and avoid submitting a blank or mistyped password. On shared screens or public terminals, pass `--hide-password` to mask input (or use `--password-stdin` / `ERNIE_PASSWORD`).

Or configure with an Octopus API key (`sk_live_...`) and account number (`A-XXXXXXXX`):

```bash
python3 -m erniectrl.cli auth configure --account A-DEMO0001 --api-key sk_live_DEMO_KEY --transport auto
```

Recover an existing Chrome profile session without re-logging in:

```bash
python3 -m erniectrl.cli auth recover
```

Read-only commands (`account`, `bills`, `usage`, `tariffs`, `perks`, `explain`, `briefing`) automatically fall back to cached SQLite data (`cached_offline: true`) when no credentials are configured.

### Automation & Cost-Saving Insights

```bash
# Generate a weekly plain-English digest (spend, trends, and tariff notes)
python3 -m erniectrl.cli briefing weekly --json

# Check for recent electricity usage spikes and open Saving Sessions
python3 -m erniectrl.cli briefing watch --json

# Inspect and join Saving Sessions or harmless account perks
python3 -m erniectrl.cli perks list --json
python3 -m erniectrl.cli perks opt-in <session_id> --json
```

### Playwright Fallback (Web-Only Actions)

For actions not exposed by the Octopus REST/GraphQL API (AutoPay changes, one-off payments, refund requests, or tariff switches), initialize a local Playwright session:

```bash
python3 -m erniectrl.cli auth browser-login
```

### Strict Draft-First Guardrails

All account-modifying actions (`meter draft-reading`, `autopay draft-change`, `payment draft-oneoff`, `refund draft-request`, `tariff draft-switch`) create a `pending` draft first and never execute without explicit approval:

```bash
python3 -m erniectrl.cli meter draft-reading --fuel elec --value 12345.6 --json
python3 -m erniectrl.cli drafts approve <draft_id> --json
python3 -m erniectrl.cli drafts execute <draft_id> --json
```

Harmless perks (`perks opt-in`, `perks wheel-spin`) execute directly and are recorded in the append-only audit log (`erniectrl audit list`).

## OpenMausBot Integration

Sanitized templates for wiring Ernie into **OpenMausBot** live in `docs/openmausbot/`:

- `docs/openmausbot/SOUL.template.md` — Persona, plain-English translation rules, and draft-first guardrails.
- `docs/openmausbot/SKILL.template.md` — CLI command reference for the chatbot.
- `docs/openmausbot/routines.template.json` — Scheduled weekly digest and 6-hour Saving Session / spike watch routines.

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```

## Contributing & Security

- Contributions are welcome—see [CONTRIBUTING.md](CONTRIBUTING.md) for guidelines.
- To report a security issue privately, see [SECURITY.md](SECURITY.md).

<!-- kat:coffee:start -->
### Buy Me a Coffee

- [Stripe](https://buy.stripe.com/fZu5kD4IrgmI6ss2Jt0Ba00)
- [PayPal](https://paypal.me/jeffureta)
<!-- kat:coffee:end -->
