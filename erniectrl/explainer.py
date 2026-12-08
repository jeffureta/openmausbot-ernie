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


def _build_response(
    headline: str,
    breakdown: list[str],
    details: dict[str, Any],
    compact: bool = False,
) -> dict[str, Any]:
    res: dict[str, Any] = {
        "headline": headline,
        "breakdown": breakdown,
        "details": details,
    }
    if not compact:
        res["jargon_glossary"] = dict(JARGON_GLOSSARY)
    return res


def compute_autopay_health(
    autopay: Optional[AutoPaySchedule],
    projected_monthly_gbp: float,
) -> Optional[dict[str, Any]]:
    """Compare active monthly auto-pay against projected monthly spend (±15% threshold)."""
    if autopay is None or not autopay.is_active or projected_monthly_gbp <= 0:
        return None
    autopay_gbp = round(autopay.amount_pence / 100.0, 2)
    monthly_diff_gbp = round(autopay_gbp - projected_monthly_gbp, 2)
    if projected_monthly_gbp > autopay_gbp * 1.15:
        status = "underpaying"
        recommendation = (
            f"Your monthly auto-pay (£{autopay_gbp:.2f}) is below your projected "
            f"£{projected_monthly_gbp:.2f}/month spend by £{abs(monthly_diff_gbp):.2f}; "
            "consider increasing it to avoid building debt."
        )
    elif projected_monthly_gbp < autopay_gbp * 0.85:
        status = "building_credit"
        recommendation = (
            f"Your monthly auto-pay (£{autopay_gbp:.2f}) is above your projected "
            f"£{projected_monthly_gbp:.2f}/month spend by £{monthly_diff_gbp:.2f}; "
            "you are building account credit."
        )
    else:
        status = "healthy"
        recommendation = (
            f"Your monthly auto-pay (£{autopay_gbp:.2f}) is well-aligned with your "
            f"projected £{projected_monthly_gbp:.2f}/month spend."
        )
    return {
        "status": status,
        "autopay_gbp": autopay_gbp,
        "projected_monthly_gbp": round(projected_monthly_gbp, 2),
        "monthly_diff_gbp": monthly_diff_gbp,
        "recommendation": recommendation,
    }


def _hour_bucket(hour: int) -> str:
    if hour <= 6:
        return "overnight"
    if hour <= 11:
        return "morning"
    if hour <= 15:
        return "afternoon"
    if hour <= 18:
        return "evening_peak"
    return "late_evening"


class PlainAmericanExplainer:
    """Translates UK Octopus Energy balances, bills, usage, and tariffs into plain American English."""

    def explain_balance(
        self,
        account: AccountSnapshot,
        autopay: Optional[AutoPaySchedule] = None,
        compact: bool = False,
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

        return _build_response(headline, breakdown, details, compact=compact)

    def explain_bill(
        self,
        bill: BillStatement,
        tariffs: Optional[list[TariffAgreement]] = None,
        autopay: Optional[AutoPaySchedule] = None,
        compact: bool = False,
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

        return _build_response(headline, breakdown, details, compact=compact)

    def explain_usage(
        self,
        intervals: list[ConsumptionInterval],
        tariffs: Optional[list[TariffAgreement]] = None,
        compact: bool = False,
    ) -> dict[str, Any]:
        """Explain electricity and gas usage intervals, separating energy used from daily base fees."""
        tariff_by_fuel: dict[FuelType, TariffAgreement] = {
            t.fuel_type: t for t in (tariffs or [])
        }
        elec_kwh = sum(i.kwh for i in intervals if i.fuel_type == FuelType.ELECTRICITY)
        gas_kwh = sum(i.kwh for i in intervals if i.fuel_type == FuelType.GAS)

        daily_kwh: dict[str, float] = defaultdict(float)
        bucket_kwh: dict[str, float] = {
            "overnight": 0.0,
            "morning": 0.0,
            "afternoon": 0.0,
            "evening_peak": 0.0,
            "late_evening": 0.0,
        }
        for item in intervals:
            day = item.start_at[:10]
            daily_kwh[day] += item.kwh
            if len(item.start_at) >= 13 and item.start_at[11:13].isdigit():
                bucket = _hour_bucket(int(item.start_at[11:13]))
                bucket_kwh[bucket] += item.kwh

        total_kwh = sum(bucket_kwh.values())
        time_of_day = {
            name: {
                "kwh": round(kwh, 2),
                "share_pct": round((kwh / total_kwh) * 100.0, 1) if total_kwh > 0 else 0.0,
            }
            for name, kwh in bucket_kwh.items()
        }
        peak_window = max(bucket_kwh, key=lambda k: bucket_kwh[k]) if total_kwh > 0 else ""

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
        if time_of_day["evening_peak"]["share_pct"] > 30.0:
            breakdown.append(
                f"Peak-shifting tip: {time_of_day['evening_peak']['share_pct']:.1f}% of your usage is during "
                "evening peak (4pm–7pm); shifting appliances to overnight or morning can lower costs."
            )

        return _build_response(
            headline,
            breakdown,
            {
                "days_count": days_count,
                "electricity_kwh": round(elec_kwh, 2),
                "gas_kwh": round(gas_kwh, 2),
                "daily_average_kwh": avg_daily_kwh,
                "peak_day": peak_day,
                "peak_day_kwh": peak_kwh,
                "estimated_monthly_run_rate_gbp": estimated_monthly_gbp,
                "total_estimated_cost_gbp": _pence_to_gbp(total_pence),
                "anomaly_flags": anomalies,
                "time_of_day": time_of_day,
                "peak_window": peak_window,
            },
            compact=compact,
        )

    def explain_tariff(
        self,
        tariffs: list[TariffAgreement],
        compact: bool = False,
    ) -> dict[str, Any]:
        """Explain tariff rates and fees in plain American English."""
        if not tariffs:
            return _build_response(
                "No active rate plans found.",
                [],
                {"tariffs": []},
                compact=compact,
            )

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

        return _build_response(headline, breakdown, {"tariffs": tariff_details}, compact=compact)

    def explain_summary(
        self,
        account: AccountSnapshot,
        intervals: list[ConsumptionInterval],
        tariffs: list[TariffAgreement],
        bills: list[BillStatement],
        autopay: Optional[AutoPaySchedule] = None,
        compact: bool = False,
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

        autopay_health = compute_autopay_health(
            autopay,
            usage_res["details"]["estimated_monthly_run_rate_gbp"],
        )
        if autopay_health is not None:
            details["autopay_health"] = autopay_health
            breakdown.append(autopay_health["recommendation"])

        return _build_response(headline, breakdown, details, compact=compact)
