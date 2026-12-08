"""Weekly digest and deduplicated watch alerts for erniectrl."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from erniectrl.explainer import PlainAmericanExplainer, compute_autopay_health
from erniectrl.models import (
    AutoPaySchedule,
    ConsumptionInterval,
    FuelType,
    NotFoundError,
    TariffAgreement,
)
from erniectrl.store import SQLiteStore


def _parse_iso_utc(value: str) -> Optional[datetime]:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class BriefingEngine:
    """Generates plain-English weekly digests and deduplicated watch alerts."""

    def __init__(self, store: SQLiteStore, explainer: PlainAmericanExplainer) -> None:
        self.store = store
        self.explainer = explainer

    def _collect_intervals(self, account_number: str, limit: int = 336) -> list[ConsumptionInterval]:
        meters = self.store.list_meter_points(account_number=account_number)
        intervals: list[ConsumptionInterval] = []
        for meter in meters:
            intervals.extend(self.store.list_consumption(meter.meter_id, limit=limit))
        intervals.sort(key=lambda item: item.start_at)
        return intervals

    @staticmethod
    def _estimate_cost_gbp(
        intervals: list[ConsumptionInterval],
        tariffs: list[TariffAgreement],
        days_count: int,
    ) -> float:
        tariff_by_fuel: dict[FuelType, TariffAgreement] = {t.fuel_type: t for t in tariffs}
        total_pence = 0.0
        for item in intervals:
            tariff = tariff_by_fuel.get(item.fuel_type)
            if tariff:
                total_pence += item.kwh * tariff.unit_rate_pence
        for tariff in tariff_by_fuel.values():
            total_pence += days_count * tariff.standing_charge_pence
        return round(total_pence / 100.0, 2)

    def weekly_digest(
        self,
        account_number: str,
        autopay: Optional[AutoPaySchedule] = None,
    ) -> dict[str, Any]:
        """Generate a 7-day cost/kWh vs. prior 7 days digest, balance health, and open perks."""
        account = self.store.get_account(account_number)
        if account is None:
            raise NotFoundError(f"Account {account_number} not found.")

        tariffs = self.store.list_tariffs()
        intervals = self._collect_intervals(account_number, limit=672)

        daily_intervals: dict[str, list[ConsumptionInterval]] = defaultdict(list)
        for item in intervals:
            daily_intervals[item.start_at[:10]].append(item)

        sorted_days = sorted(daily_intervals.keys())
        current_days = sorted_days[-7:]
        prior_days = sorted_days[-14:-7]

        current_items = [i for d in current_days for i in daily_intervals[d]]
        prior_items = [i for d in prior_days for i in daily_intervals[d]]

        current_kwh = round(sum(i.kwh for i in current_items), 2)
        prior_kwh = round(sum(i.kwh for i in prior_items), 2)
        current_cost_gbp = self._estimate_cost_gbp(current_items, tariffs, len(current_days))
        prior_cost_gbp = self._estimate_cost_gbp(prior_items, tariffs, len(prior_days))

        balance_info = self.explainer.explain_balance(account, autopay)
        open_perks = [
            {
                "perk_id": p.perk_id,
                "title": p.title,
                "description": p.description,
                "expires_at": p.expires_at,
            }
            for p in self.store.list_perks()
            if not p.is_claimed
        ]

        kwh_delta = round(current_kwh - prior_kwh, 2)
        direction = "up" if kwh_delta > 0 else "down" if kwh_delta < 0 else "flat"
        headline = (
            f"Last 7 days: {current_kwh:.2f} kWh (£{current_cost_gbp:.2f}), "
            f"{direction} {abs(kwh_delta):.2f} kWh vs. prior 7 days. {balance_info['headline']}"
        )

        projected_monthly_gbp = (current_cost_gbp / max(len(current_days), 1)) * 30.0
        autopay_health = compute_autopay_health(autopay, projected_monthly_gbp)

        return {
            "account_number": account_number,
            "headline": headline,
            "current_7d": {
                "days": len(current_days),
                "kwh": current_kwh,
                "estimated_cost_gbp": current_cost_gbp,
            },
            "prior_7d": {
                "days": len(prior_days),
                "kwh": prior_kwh,
                "estimated_cost_gbp": prior_cost_gbp,
            },
            "balance_health": balance_info,
            "autopay_health": autopay_health,
            "next_autopay": (
                {
                    "amount_gbp": round(autopay.amount_pence / 100.0, 2),
                    "collection_day": autopay.collection_day,
                    "is_active": autopay.is_active,
                }
                if autopay is not None
                else None
            ),
            "open_perks": open_perks,
        }

    def _emit_if_new(
        self,
        alert_key: str,
        fingerprint: str,
        alert_payload: dict[str, Any],
        alerts: list[dict[str, Any]],
    ) -> None:
        previous = self.store.get_alert_state(alert_key)
        if previous and previous.get("fingerprint") == fingerprint:
            return
        self.store.set_alert_state(alert_key, {"fingerprint": fingerprint, "alert": alert_payload})
        alerts.append(alert_payload)

    def watch_alerts(
        self,
        account_number: str,
        autopay: Optional[AutoPaySchedule] = None,
        now: Optional[datetime] = None,
    ) -> dict[str, Any]:
        """Detect usage spikes (>30% above 14-day baseline), amount owed >£50, new bills, and open Saving Sessions."""
        account = self.store.get_account(account_number)
        if account is None:
            raise NotFoundError(f"Account {account_number} not found.")

        now_utc = now.astimezone(timezone.utc) if now and now.tzinfo else (now.replace(tzinfo=timezone.utc) if now else datetime.now(timezone.utc))
        alerts: list[dict[str, Any]] = []

        # 1. Usage spike (>30% above 14-day baseline)
        intervals = self._collect_intervals(account_number, limit=672)
        daily_kwh: dict[str, float] = defaultdict(float)
        for item in intervals:
            daily_kwh[item.start_at[:10]] += item.kwh
        sorted_days = sorted(daily_kwh.keys())[-14:]
        if len(sorted_days) >= 2:
            latest_day = sorted_days[-1]
            baseline_days = sorted_days[:-1]
            baseline_avg = sum(daily_kwh[d] for d in baseline_days) / len(baseline_days)
            latest_kwh = daily_kwh[latest_day]
            if baseline_avg > 0 and latest_kwh > baseline_avg * 1.30:
                pct = round(((latest_kwh - baseline_avg) / baseline_avg) * 100.0, 1)
                self._emit_if_new(
                    f"usage_spike:{account_number}",
                    f"{latest_day}:{latest_kwh:.2f}",
                    {
                        "type": "usage_spike",
                        "severity": "warning",
                        "message": (
                            f"Usage spike on {latest_day}: {latest_kwh:.2f} kWh "
                            f"({pct}% above your {baseline_avg:.2f} kWh daily baseline)."
                        ),
                    },
                    alerts,
                )

        # 2. Amount owed > £50 (balance_pence < -5000)
        if account.balance_pence < -5000:
            owed_gbp = abs(account.balance_pence) / 100.0
            self._emit_if_new(
                f"amount_owed:{account_number}",
                str(account.balance_pence),
                {
                    "type": "amount_owed",
                    "severity": "high",
                    "message": f"Amount owed is £{owed_gbp:.2f} (above £50.00 threshold).",
                },
                alerts,
            )

        # 3. New bill issued
        bills = self.store.list_bills(account_number)
        if bills:
            latest_bill = bills[0]
            self._emit_if_new(
                f"new_bill:{account_number}",
                latest_bill.statement_id,
                {
                    "type": "new_bill",
                    "severity": "info",
                    "message": (
                        f"New bill {latest_bill.statement_id} issued for "
                        f"£{latest_bill.amount_pence / 100.0:.2f} "
                        f"({latest_bill.period_start} to {latest_bill.period_end})."
                    ),
                },
                alerts,
            )

        # 4. Open Saving Session
        for perk in self.store.list_perks():
            if not perk.is_claimed and "saving session" in perk.title.lower():
                self._emit_if_new(
                    f"saving_session:{account_number}:{perk.perk_id}",
                    perk.perk_id,
                    {
                        "type": "saving_session",
                        "severity": "info",
                        "message": f"Open Saving Session available: {perk.title}.",
                    },
                    alerts,
                )

        # 5. Auto-pay shortfall (14-day annualized monthly run-rate > autopay * 1.15)
        tariffs = self.store.list_tariffs()
        if autopay is not None and autopay.is_active and sorted_days:
            recent_items = [i for i in intervals if i.start_at[:10] in set(sorted_days)]
            recent_cost_gbp = self._estimate_cost_gbp(recent_items, tariffs, len(sorted_days))
            run_rate_gbp = (recent_cost_gbp / len(sorted_days)) * 30.0
            health = compute_autopay_health(autopay, run_rate_gbp)
            if health is not None and health["status"] == "underpaying":
                self._emit_if_new(
                    f"autopay_shortfall:{account_number}",
                    f"{health['autopay_gbp']:.2f}:{health['projected_monthly_gbp']:.2f}",
                    {
                        "type": "autopay_shortfall",
                        "severity": "warning",
                        "message": health["recommendation"],
                    },
                    alerts,
                )

        # 6. Tariff expiring within 30 days
        for tariff in tariffs:
            if not tariff.valid_to:
                continue
            valid_to_dt = _parse_iso_utc(tariff.valid_to)
            if valid_to_dt is None:
                continue
            days_left = (valid_to_dt - now_utc).days
            if 0 <= days_left <= 30:
                self._emit_if_new(
                    f"tariff_expiring:{account_number}:{tariff.tariff_code}",
                    tariff.valid_to,
                    {
                        "type": "tariff_expiring",
                        "severity": "warning",
                        "message": (
                            f"Tariff {tariff.display_name} ({tariff.tariff_code}) expires in "
                            f"{days_left} day(s) on {tariff.valid_to}."
                        ),
                    },
                    alerts,
                )

        # 7. Stale meter (latest interval > 48 hours before now_utc)
        latest_by_meter: dict[str, datetime] = {}
        for item in intervals:
            dt = _parse_iso_utc(item.start_at)
            if dt is not None:
                prev = latest_by_meter.get(item.meter_id)
                if prev is None or dt > prev:
                    latest_by_meter[item.meter_id] = dt
        for meter_id, latest_dt in latest_by_meter.items():
            if now_utc - latest_dt > timedelta(hours=48):
                self._emit_if_new(
                    f"stale_meter:{account_number}:{meter_id}",
                    latest_dt.isoformat(),
                    {
                        "type": "stale_meter",
                        "severity": "info",
                        "message": (
                            f"Meter {meter_id} has no new readings since {latest_dt.isoformat()} "
                            "(more than 48 hours ago)."
                        ),
                    },
                    alerts,
                )

        return {
            "account_number": account_number,
            "alerts": alerts,
            "count": len(alerts),
        }
