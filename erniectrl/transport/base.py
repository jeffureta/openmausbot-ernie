"""OctopusTransport protocol and deterministic MockOctopusTransport."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Protocol, runtime_checkable

from erniectrl.models import (
    AccountSnapshot,
    AutoPaySchedule,
    BillStatement,
    ConsumptionInterval,
    FuelType,
    MeterPoint,
    MutationType,
    NotFoundError,
    PerkOffer,
    TariffAgreement,
)


@runtime_checkable
class OctopusTransport(Protocol):
    """Protocol for Octopus Energy read and mutation transports."""

    def discover_accounts(self) -> list[str]:
        return [self._account.account_number]

    def get_account(self, account_number: str) -> AccountSnapshot: ...

    def list_meter_points(self, account_number: str) -> list[MeterPoint]: ...

    def get_consumption(
        self,
        meter_id: str,
        fuel_type: FuelType,
        limit: int = 48,
        period_from: Optional[str] = None,
    ) -> list[ConsumptionInterval]: ...

    def get_tariffs(self, account_number: str) -> list[TariffAgreement]: ...

    def get_bills(self, account_number: str) -> list[BillStatement]: ...

    def get_autopay(self, account_number: str) -> AutoPaySchedule: ...

    def get_perks(self, account_number: str) -> list[PerkOffer]: ...

    def execute_mutation(
        self,
        mutation_type: MutationType,
        payload: dict[str, Any],
    ) -> dict[str, Any]: ...


class MockOctopusTransport:
    """Deterministic in-memory Octopus transport for offline dev, demos, and tests."""

    def __init__(self, account_number: str = "A-DEMO0001") -> None:
        self._account = AccountSnapshot(
            account_number=account_number,
            balance_pence=12450,
            status="active",
            holder_name="Demo Customer",
            updated_at="2026-12-06T09:00:00Z",
        )
        self._meters = [
            MeterPoint(
                meter_id="1200012345678",
                fuel_type=FuelType.ELECTRICITY,
                serial_number="E26DEMO001",
                is_smart=True,
                account_number=account_number,
            ),
            MeterPoint(
                meter_id="9876543210",
                fuel_type=FuelType.GAS,
                serial_number="G26DEMO002",
                is_smart=True,
                account_number=account_number,
            ),
        ]
        self._tariffs = [
            TariffAgreement(
                tariff_code="E-1R-VAR-22-11-01-A",
                display_name="Flexible Octopus",
                fuel_type=FuelType.ELECTRICITY,
                unit_rate_pence=24.5,
                standing_charge_pence=60.1,
                exit_fee_pence=0,
                valid_from="2026-01-01T00:00:00Z",
            ),
            TariffAgreement(
                tariff_code="G-1R-VAR-22-11-01-A",
                display_name="Flexible Octopus",
                fuel_type=FuelType.GAS,
                unit_rate_pence=6.24,
                standing_charge_pence=31.65,
                exit_fee_pence=0,
                valid_from="2026-01-01T00:00:00Z",
            ),
        ]
        self._bills = [
            BillStatement(
                statement_id="BILL-2026-10",
                account_number=account_number,
                period_start="2026-10-01",
                period_end="2026-10-31",
                amount_pence=11840,
                issued_at="2026-11-02T08:00:00Z",
                pdf_url="https://octopus.energy/mock/bills/BILL-2026-10.pdf",
            ),
            BillStatement(
                statement_id="BILL-2026-11",
                account_number=account_number,
                period_start="2026-11-01",
                period_end="2026-11-30",
                amount_pence=14290,
                issued_at="2026-12-02T08:00:00Z",
                pdf_url="https://octopus.energy/mock/bills/BILL-2026-11.pdf",
            ),
        ]
        self._autopay = AutoPaySchedule(
            account_number=account_number,
            amount_pence=13500,
            collection_day=1,
            is_active=True,
        )
        self._perks = [
            PerkOffer(
                perk_id="saving-session-001",
                title="Saving Session #1",
                description="Shift peak electricity usage 17:00-18:00 for 1800 Octopoints/kWh.",
                is_claimed=False,
                expires_at="2026-12-06T17:00:00Z",
            )
        ]
        self._intervals = self._build_intervals()
        self.readings: list[dict[str, Any]] = []
        self.wheel_spins: list[dict[str, Any]] = []

    def _build_intervals(self) -> dict[str, list[ConsumptionInterval]]:
        base_end = datetime(2026, 12, 6, 0, 0, tzinfo=timezone.utc)
        total_slots = 15 * 48  # 15 days of half-hourly intervals
        elec: list[ConsumptionInterval] = []
        gas: list[ConsumptionInterval] = []
        for idx in range(total_slots):
            end_dt = base_end - timedelta(minutes=30 * idx)
            start_dt = end_dt - timedelta(minutes=30)
            hour = start_dt.hour
            # Realistic diurnal curve: evening peak 17-21, low overnight 0-5
            elec_kwh = 0.42 if 17 <= hour <= 21 else (0.14 if hour <= 5 else 0.24)
            gas_kwh = 0.85 if (6 <= hour <= 8 or 17 <= hour <= 21) else 0.12
            elec.append(
                ConsumptionInterval(
                    meter_id="1200012345678",
                    fuel_type=FuelType.ELECTRICITY,
                    start_at=start_dt.isoformat().replace("+00:00", "Z"),
                    end_at=end_dt.isoformat().replace("+00:00", "Z"),
                    kwh=round(elec_kwh + (idx % 5) * 0.01, 3),
                )
            )
            gas.append(
                ConsumptionInterval(
                    meter_id="9876543210",
                    fuel_type=FuelType.GAS,
                    start_at=start_dt.isoformat().replace("+00:00", "Z"),
                    end_at=end_dt.isoformat().replace("+00:00", "Z"),
                    kwh=round(gas_kwh + (idx % 4) * 0.02, 3),
                )
            )
        return {"1200012345678": elec, "9876543210": gas}

    def _check_account(self, account_number: str) -> None:
        if account_number != self._account.account_number:
            raise NotFoundError(f"Unknown mock account: {account_number}")

    def discover_accounts(self) -> list[str]:
        return [self._account.account_number]

    def get_account(self, account_number: str) -> AccountSnapshot:
        self._check_account(account_number)
        return self._account

    def list_meter_points(self, account_number: str) -> list[MeterPoint]:
        self._check_account(account_number)
        return list(self._meters)

    def get_consumption(
        self,
        meter_id: str,
        fuel_type: FuelType,
        limit: int = 48,
        period_from: Optional[str] = None,
    ) -> list[ConsumptionInterval]:
        intervals = self._intervals.get(meter_id, [])
        filtered = [i for i in intervals if i.fuel_type == fuel_type]
        if period_from:
            filtered = [i for i in filtered if i.start_at >= period_from]
        return filtered[:limit]

    def get_tariffs(self, account_number: str) -> list[TariffAgreement]:
        self._check_account(account_number)
        return list(self._tariffs)

    def get_bills(self, account_number: str) -> list[BillStatement]:
        self._check_account(account_number)
        return list(self._bills)

    def get_autopay(self, account_number: str) -> AutoPaySchedule:
        self._check_account(account_number)
        return self._autopay

    def get_perks(self, account_number: str) -> list[PerkOffer]:
        self._check_account(account_number)
        return list(self._perks)

    def execute_mutation(
        self,
        mutation_type: MutationType,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        if mutation_type == MutationType.METER_READING:
            self.readings.append(dict(payload))
            return {"status": "submitted", "meter_id": payload.get("meter_id", ""), "reading": payload.get("reading")}
        if mutation_type == MutationType.AUTOPAY_CHANGE:
            self._autopay = AutoPaySchedule(
                account_number=self._account.account_number,
                amount_pence=int(payload.get("amount_pence", self._autopay.amount_pence)),
                collection_day=int(payload.get("collection_day", self._autopay.collection_day)),
                is_active=bool(payload.get("is_active", True)),
            )
            return {
                "status": "updated",
                "amount_pence": self._autopay.amount_pence,
                "collection_day": self._autopay.collection_day,
            }
        if mutation_type == MutationType.ONEOFF_PAYMENT:
            amount = int(payload.get("amount_pence", 0))
            self._account.balance_pence += amount
            return {"status": "paid", "amount_pence": amount, "balance_pence": self._account.balance_pence}
        if mutation_type == MutationType.REFUND_REQUEST:
            amount = int(payload.get("amount_pence", 0))
            self._account.balance_pence -= amount
            return {"status": "refund_requested", "amount_pence": amount, "balance_pence": self._account.balance_pence}
        if mutation_type == MutationType.TARIFF_SWITCH:
            code = str(payload.get("tariff_code", "E-1R-TRACKER-24-04-01-A"))
            return {"status": "switched", "tariff_code": code}
        if mutation_type == MutationType.PERK_OPT_IN:
            perk_id = str(payload.get("perk_id", ""))
            for perk in self._perks:
                if perk.perk_id == perk_id:
                    perk.is_claimed = True
                    return {"status": "opted_in", "opted_in": True, "perk_id": perk_id}
            raise NotFoundError(f"Perk not found: {perk_id}")
        if mutation_type == MutationType.WHEEL_SPIN:
            spin = {"status": "spun", "reward": "8 Octopoints"}
            self.wheel_spins.append(spin)
            return spin
        raise NotFoundError(f"Unsupported mutation type: {mutation_type}")
