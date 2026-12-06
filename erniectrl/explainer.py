"""Plain American English explainer for UK Octopus Energy data (keeping GBP £)."""

from __future__ import annotations

from collections import defaultdict
from typing import Any, Optional

from erniectrl.models import (
    AccountSnapshot,
    AutoPaySchedule,
    BillStatement,
    ConsumptionInterval,
    FuelType,
    TariffAgreement,
)

JARGON_GLOSSARY: dict[str, str] = {
    "standing charge": "daily base fee",
    "Direct Debit": "monthly auto-pay",
    "in credit": "account credit",
    "in debit": "amount owed",
    "unit rate": "rate per kWh",
    "MPAN/MPRN": "electricity/gas meter ID",
}


def _pence_to_gbp(pence: int | float) -> float:
    return round(pence / 100.0, 2)


def _fmt_gbp(pence: int | float) -> str:
    return f"£{abs(pence) / 100.0:.2f}"


class PlainAmericanExplainer:
    """Translates UK Octopus Energy balances, bills, usage, and tariffs into plain American English."""

    def explain_balance(
        self,
        account: AccountSnapshot,
        autopay: Optional[AutoPaySchedule] = None,
    ) -> dict[str, Any]:
        """Explain current account balance and monthly auto-pay in plain American English."""
        balance_gbp = _pence_to_gbp(account.balance_pence)
        if account.balance_pence > 0:
            headline = f"You have {_fmt_gbp(account.balance_pence)} in account credit."
            status_label = "account credit"
        elif account.balance_pence < 0:
            headline = f"You have an amount owed of {_fmt_gbp(account.balance_pence)}."
            status_label = "amount owed"
        else:
            headline = "Your account balance is £0.00 (all settled)."
            status_label = "settled"

        breakdown = [
            f"Current balance: {_fmt_gbp(account.balance_pence)} ({status_label})."
        ]
        details: dict[str, Any] = {
            "account_number": account.account_number,
            "balance_gbp": balance_gbp,
            "status": status_label,
        }

        if autopay is not None:
            autopay_gbp = _pence_to_gbp(autopay.amount_pence)
            state = "active" if autopay.is_active else "paused"
            breakdown.append(
                f"Monthly auto-pay ({state}): {_fmt_gbp(autopay.amount_pence)} scheduled on day {autopay.collection_day} of each month."
            )
            details["autopay_gbp"] = autopay_gbp
            details["autopay_collection_day"] = autopay.collection_day
            details["autopay_active"] = autopay.is_active

        return {
            "headline": headline,
            "breakdown": breakdown,
            "jargon_glossary": dict(JARGON_GLOSSARY),
            "details": details,
        }

    def explain_bill(
        self,
        bill: BillStatement,
        tariffs: Optional[list[TariffAgreement]] = None,
        autopay: Optional[AutoPaySchedule] = None,
    ) -> dict[str, Any]:
        """Explain a bill statement in plain American English."""
        amount_gbp = _pence_to_gbp(bill.amount_pence)
        headline = (
            f"Your bill for {bill.period_start} to {bill.period_end} is {_fmt_gbp(bill.amount_pence)}."
        )
        breakdown = [
            f"Total billed: {_fmt_gbp(bill.amount_pence)} for {bill.period_start} through {bill.period_end}."
        ]
        details: dict[str, Any] = {
            "statement_id": bill.statement_id,
            "period_start": bill.period_start,
            "period_end": bill.period_end,
            "amount_gbp": amount_gbp,
            "issued_at": bill.issued_at,
        }

        if autopay is not None and autopay.is_active:
            diff_pence = bill.amount_pence - autopay.amount_pence
            if diff_pence > 0:
                breakdown.append(
                    f"Your actual spend was {_fmt_gbp(diff_pence)} more than your {_fmt_gbp(autopay.amount_pence)} monthly auto-pay."
                )
            elif diff_pence < 0:
                breakdown.append(
                    f"Your actual spend was {_fmt_gbp(diff_pence)} less than your {_fmt_gbp(autopay.amount_pence)} monthly auto-pay."
                )
            else:
                breakdown.append(
                    f"Your actual spend matched your {_fmt_gbp(autopay.amount_pence)} monthly auto-pay."
                )
            details["autopay_vs_spend_gbp"] = _pence_to_gbp(diff_pence)

        if tariffs:
            for t in tariffs:
                fuel_label = "Electricity" if t.fuel_type == FuelType.ELECTRICITY else "Gas"
                breakdown.append(
                    f"{fuel_label} rate: {t.unit_rate_pence:.2f}p per kWh + {_fmt_gbp(t.standing_charge_pence)} daily base fee."
                )

        return {
            "headline": headline,
            "breakdown": breakdown,
            "jargon_glossary": dict(JARGON_GLOSSARY),
            "details": details,
        }

    def explain_usage(
        self,
        intervals: list[ConsumptionInterval],
        tariffs: Optional[list[TariffAgreement]] = None,
    ) -> dict[str, Any]:
        """Explain electricity and gas usage intervals, separating energy used from daily base fees."""
        tariff_by_fuel: dict[FuelType, TariffAgreement] = {
            t.fuel_type: t for t in (tariffs or [])
        }
        elec_kwh = sum(i.kwh for i in intervals if i.fuel_type == FuelType.ELECTRICITY)
        gas_kwh = sum(i.kwh for i in intervals if i.fuel_type == FuelType.GAS)

        daily_kwh: dict[str, float] = defaultdict(float)
        for item in intervals:
            day = item.start_at[:10]
            daily_kwh[day] += item.kwh

        days_count = max(len(daily_kwh), 1)
        peak_day = max(daily_kwh, key=lambda d: daily_kwh[d]) if daily_kwh else ""
        peak_kwh = round(daily_kwh[peak_day], 2) if peak_day else 0.0
        avg_daily_kwh = round((elec_kwh + gas_kwh) / days_count, 2)

        elec_tariff = tariff_by_fuel.get(FuelType.ELECTRICITY)
        gas_tariff = tariff_by_fuel.get(FuelType.GAS)

        elec_energy_pence = elec_kwh * (elec_tariff.unit_rate_pence if elec_tariff else 0.0)
        gas_energy_pence = gas_kwh * (gas_tariff.unit_rate_pence if gas_tariff else 0.0)
        elec_base_pence = days_count * (elec_tariff.standing_charge_pence if elec_tariff else 0.0)
        gas_base_pence = days_count * (gas_tariff.standing_charge_pence if gas_tariff else 0.0)

        total_pence = elec_energy_pence + gas_energy_pence + elec_base_pence + gas_base_pence
        estimated_monthly_gbp = round((total_pence / days_count) * 30.0 / 100.0, 2)

        anomalies: list[str] = []
        if avg_daily_kwh > 0 and peak_kwh > avg_daily_kwh * 1.5:
            anomalies.append(f"High usage day on {peak_day} ({peak_kwh:.2f} kWh vs {avg_daily_kwh:.2f} kWh daily average).")

        headline = (
            f"You used {elec_kwh:.2f} kWh of electricity and {gas_kwh:.2f} kWh of gas "
            f"over {days_count} day(s), averaging {avg_daily_kwh:.2f} kWh/day."
        )
        breakdown = [
            f"Electricity energy used: {elec_kwh:.2f} kWh ({_fmt_gbp(elec_energy_pence)}) + {_fmt_gbp(elec_base_pence)} daily base fee.",
            f"Gas energy used: {gas_kwh:.2f} kWh ({_fmt_gbp(gas_energy_pence)}) + {_fmt_gbp(gas_base_pence)} daily base fee.",
            f"Estimated monthly run-rate: £{estimated_monthly_gbp:.2f} based on your recent daily average.",
        ]

        return {
            "headline": headline,
            "breakdown": breakdown,
            "jargon_glossary": dict(JARGON_GLOSSARY),
            "details": {
                "days_count": days_count,
                "electricity_kwh": round(elec_kwh, 2),
                "gas_kwh": round(gas_kwh, 2),
                "daily_average_kwh": avg_daily_kwh,
                "peak_day": peak_day,
                "peak_day_kwh": peak_kwh,
                "estimated_monthly_run_rate_gbp": estimated_monthly_gbp,
                "total_estimated_cost_gbp": _pence_to_gbp(total_pence),
                "anomaly_flags": anomalies,
            },
        }

    def explain_tariff(self, tariffs: list[TariffAgreement]) -> dict[str, Any]:
        """Explain tariff rates and fees in plain American English."""
        if not tariffs:
            return {
                "headline": "No active rate plans found.",
                "breakdown": [],
                "jargon_glossary": dict(JARGON_GLOSSARY),
                "details": {"tariffs": []},
            }

        headline = f"You have {len(tariffs)} active energy rate plan(s)."
        breakdown: list[str] = []
        tariff_details: list[dict[str, Any]] = []

        for t in tariffs:
            fuel_label = "Electricity" if t.fuel_type == FuelType.ELECTRICITY else "Gas"
            exit_fee_str = _fmt_gbp(t.exit_fee_pence) if t.exit_fee_pence > 0 else "£0.00 (no exit fee)"
            breakdown.append(
                f"{fuel_label} ({t.display_name}): {t.unit_rate_pence:.2f}p rate per kWh, "
                f"{_fmt_gbp(t.standing_charge_pence)} daily base fee, {exit_fee_str} early exit fee."
            )
            tariff_details.append(
                {
                    "tariff_code": t.tariff_code,
                    "display_name": t.display_name,
                    "fuel_type": t.fuel_type.value,
                    "rate_per_kwh_pence": t.unit_rate_pence,
                    "daily_base_fee_pence": t.standing_charge_pence,
                    "exit_fee_gbp": _pence_to_gbp(t.exit_fee_pence),
                }
            )

        return {
            "headline": headline,
            "breakdown": breakdown,
            "jargon_glossary": dict(JARGON_GLOSSARY),
            "details": {"tariffs": tariff_details},
        }

    def explain_summary(
        self,
        account: AccountSnapshot,
        intervals: list[ConsumptionInterval],
        tariffs: list[TariffAgreement],
        bills: list[BillStatement],
        autopay: Optional[AutoPaySchedule] = None,
    ) -> dict[str, Any]:
        """Produce a complete plain American English summary of the account."""
        balance_res = self.explain_balance(account, autopay)
        usage_res = self.explain_usage(intervals, tariffs)
        latest_bill = bills[0] if bills else None

        headline = balance_res["headline"]
        breakdown = list(balance_res["breakdown"]) + list(usage_res["breakdown"])
        details: dict[str, Any] = {
            **balance_res["details"],
            **usage_res["details"],
        }

        if latest_bill is not None:
            bill_res = self.explain_bill(latest_bill, tariffs, autopay)
            breakdown.append(bill_res["headline"])
            details["latest_bill_gbp"] = bill_res["details"]["amount_gbp"]
            details["latest_bill_id"] = latest_bill.statement_id

        return {
            "headline": headline,
            "breakdown": breakdown,
            "jargon_glossary": dict(JARGON_GLOSSARY),
            "details": details,
        }
