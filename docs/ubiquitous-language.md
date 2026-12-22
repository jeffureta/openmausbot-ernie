# Ernie Ubiquitous Language & Domain Glossary

This document defines the canonical domain entities and plain-English terminology used across `erniectrl`.

## Canonical Entities

- **Account** (`AccountSnapshot`): Top-level Octopus Energy customer account (`A-DEMO0001`), holding current balance, status, and linked meter points.
- **MeterPoint** (`MeterPoint`): A physical electricity or gas supply point identified by an MPAN (electricity) or MPRN (gas), with serial number and smart-meter status.
- **FuelType** (`FuelType`): `electricity` or `gas`.
- **ConsumptionInterval** (`ConsumptionInterval`): A half-hourly (or daily) energy usage record in kWh with `start_at`, `end_at`, and `kwh`.
- **BillStatement** (`BillStatement`): A periodic billing statement with period dates, total amount, and PDF/reference metadata.
- **TariffAgreement** (`TariffAgreement`): An active or historical energy tariff plan specifying `tariff_code`, `display_name`, `unit_rate_pence` (rate per kWh), `standing_charge_pence` (daily base fee), and `exit_fee_pence`.
- **AccountBalance**: The monetary balance on an account (stored in pence/integer minor units or GBP float), where positive/credit means *account credit* and negative/debit means *amount owed*.
- **AutoPaySchedule** (`AutoPaySchedule`): Recurring monthly payment configuration (amount in GBP, collection day `1..28`, active status).
- **AutoPayHealth** (`AutoPayHealth`): Assessment of whether the current AutoPay schedule and account balance are on track, underpaying, or overpaying relative to recent usage and tariff rates.
- **TimeOfDayBreakdown** (`TimeOfDayBreakdown`): Aggregated electricity usage split across time-of-day windows (e.g., peak, off-peak, night) to highlight when energy is consumed.
- **FreshnessStatus** (`FreshnessStatus`): Cache staleness and smart-TTL state for synced scopes (last synced timestamp, TTL remaining, and whether a live refresh is needed).
- **TokenCache** (`TokenCache`): Local cached authentication/session token metadata used to avoid unnecessary re-authentication while respecting expiry.
- **PerkOffer** (`PerkOffer`): Harmless promotional/loyalty perks (e.g., Octoplus perk opt-in, Wheel of Fortune spin) that do not alter billing or contracts.
- **ActionDraft** (`ActionDraft`): A staged, human-reviewable mutation proposal (`D-001`, `D-002`, ...) with `status` (`pending`, `approved`, `rejected`, `executed`, `failed`) and a unique `idempotency_key`.
- **AuditEntry** (`AuditEntry`): An immutable, append-only log record of every guardrail decision, draft transition, or direct harmless perk execution.
- **PlainEnglishBriefing**: A concise, jargon-free summary of account status, usage, bills, and pending drafts translated for everyday understanding.
- **DreoHeater** (`DreoHeater`): A Wi-Fi-connected Dreo Smart PTC Fan Heater (e.g., Atom One S `DR-HSH004S`) with `device_sn`, `name`, `model`, `power_on`, `mode` (`power_heat`, `eco`, `fan_only`), `target_temp_c`, `heat_level` (`1..3`), and `is_online`.
- **HeaterSnapshot** (`HeaterSnapshot`): A point-in-time capture of a `DreoHeater`'s state taken immediately before a Saving Session shutoff so it can be restored accurately afterward (or skipped if manually overridden mid-session).
- **SavingSessionWindow** (`SavingSessionWindow`): An Octopus Energy Saving Session event with `session_id`, `title`, `start_at`, `end_at`, `is_opted_in`, and optional `reward_points`.
- **SavingSessionRun** (`SavingSessionRun`): Persistent SQLite state tracking Ernie's autonomous execution for a `SavingSessionWindow` (`scheduled`, `active`, `restored`, `skipped`, `failed`) along with its `HeaterSnapshot` records.

## UK -> US Energy Glossary

| UK / Octopus Term | Plain-English / US Equivalent |
| --- | --- |
| standing charge | daily base fee |
| Direct Debit | monthly auto-pay |
| in credit | account credit |
| in debit | amount owed |
| unit rate | rate per kWh |
| MPAN / MPRN | electricity / gas meter ID |
| `UsageGraph` | `UsageGraphResult` containing aggregated buckets, insights, ASCII chart, and SVG/HTML report paths |
| `UsageGraphBucket` | A single chronological time-bucketed energy usage slice (electricity kWh, gas kWh, total kWh, optional £ cost) |
| `UsageGraphInsights` | Plain-English summary, totals, peak/low labels, period delta %, and spike detection for a `UsageGraph` |
