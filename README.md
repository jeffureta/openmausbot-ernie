# Ernie (`openmausbot-ernie`)

Ernie is a plain-American-English Octopus Energy UK assistant and CLI (`erniectrl`). It translates UK energy bills, half-hourly smart meter usage, tariffs, and AutoPay schedules into clear, jargon-free summaries, while enforcing **Strict Draft-First Guardrails** on every financial or account-modifying action.

## Quickstart (Offline Mock Mode)

```bash
# 1. Configure demo credentials (no network required)
python3 -m erniectrl.cli auth configure --account A-DEMO0001 --api-key sk_live_DEMO_KEY --transport mock

# 2. Sync mock account, usage, tariffs, bills, and perks (smart-TTL incremental sync; pass --force to bypass TTL)
python3 -m erniectrl.cli sync --scope all --days 30

# 3. Run the default one-shot status check (balance, AutoPay health, and freshness in compact JSON)
python3 -m erniectrl.cli status --json --compact

# 4. Get a plain American English summary
python3 -m erniectrl.cli explain summary --json

# 5. Generate a usage graph (ASCII, SVG, and HTML report)
python3 -m erniectrl.cli usage graph --period week --fuel all --json
```

## Live Account Setup

Log in with your native Google Chrome browser (recommended):

```bash
python3 -m erniectrl.cli auth login
```

Ernie opens Google Chrome, lets you complete the Octopus Energy UK login (including 2FA/SSO), discovers your account number and session tokens automatically, and stores the config with `0600` permissions in `./data/config.json`.

Alternatively, log in with your Octopus Energy UK email and password:

```bash
python3 -m erniectrl.cli auth login --email user@example.com
```

> [!WARNING]
> **Visible Password Input:** Interactive password entry for `auth login --email` is **visible by default** so you can verify what you are typing and avoid accidentally submitting a blank or mistyped password. On shared screens or public terminals, pass `--hide-password` to mask input (or use `--password-stdin` / `ERNIE_PASSWORD`).

Or, if you have an API key (`sk_live_...`) and account number (`A-XXXXXXXX`):

```bash
python3 -m erniectrl.cli auth configure --account A-DEMO0001 --api-key sk_live_DEMO_KEY --transport auto
```

To recover an existing Chrome profile session without re-logging in:

```bash
python3 -m erniectrl.cli auth recover
```

Read-only commands (`account`, `bills`, `usage`, `tariffs`, `perks`, `explain`, `briefing`) automatically fall back to cached SQLite data (`cached_offline: true`) when no credentials are configured.

## Playwright Fallback (Web-Only Actions)

For actions not exposed by the Octopus REST/GraphQL API (such as AutoPay changes, one-off payments, refund requests, or tariff switches), Ernie uses a local Playwright browser session:

```bash
python3 -m erniectrl.cli auth browser-login
```

## Strict Draft-First Guardrails

All account-modifying actions (`meter draft-reading`, `autopay draft-change`, `payment draft-oneoff`, `refund draft-request`, `tariff draft-switch`) create a `pending` draft first:

```bash
python3 -m erniectrl.cli meter draft-reading --fuel elec --value 12345.6 --json
python3 -m erniectrl.cli drafts approve <draft_id> --json
python3 -m erniectrl.cli drafts execute <draft_id> --json
```

Harmless perks (`perks opt-in`, `perks wheel-spin`) execute directly and are logged to the append-only audit log (`erniectrl audit list`).

## OpenMausBot Wiring

See `docs/openmausbot/` for sanitized templates:
- `docs/openmausbot/SOUL.template.md`
- `docs/openmausbot/SKILL.template.md`
- `docs/openmausbot/routines.template.json`

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```
