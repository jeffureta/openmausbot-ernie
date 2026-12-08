"""Unit tests for BriefingEngine (TDD Red-Green-Refactor)."""

from datetime import datetime, timezone
import unittest

from erniectrl.briefing import BriefingEngine
from erniectrl.explainer import PlainAmericanExplainer
from erniectrl.models import (
    AccountSnapshot,
    AutoPaySchedule,
    BillStatement,
    ConsumptionInterval,
    FuelType,
    MeterPoint,
    PerkOffer,
    TariffAgreement,
)
from erniectrl.store import SQLiteStore


class TestBriefingEngine(unittest.TestCase):
    def setUp(self) -> None:
        self.store = SQLiteStore(":memory:")
        self.explainer = PlainAmericanExplainer()
        self.engine = BriefingEngine(store=self.store, explainer=self.explainer)
        self.account_number = "A-DEMO0001"

        self.store.upsert_account(
            AccountSnapshot(
                account_number=self.account_number,
                balance_pence=-7500,  # £75.00 amount owed (> £50 threshold)
                status="active",
                holder_name="Demo User",
                updated_at="2026-12-06T08:00:00Z",
            )
        )
        self.store.upsert_meter_point(
            MeterPoint(
                meter_id="ELEC-DEMO-01",
                fuel_type=FuelType.ELECTRICITY,
                serial_number="SN-DEMO-01",
                is_smart=True,
                account_number=self.account_number,
            )
        )
        self.store.upsert_tariff(
            TariffAgreement(
                tariff_code="E-1R-VAR-22-11-01-A",
                display_name="Flexible Octopus Electricity",
                fuel_type=FuelType.ELECTRICITY,
                unit_rate_pence=25.0,
                standing_charge_pence=60.0,
            )
        )

        # 14 days baseline: 10 kWh/day for days 1..13, then 30 kWh on day 14 (spike > 30%)
        intervals = []
        for day in range(1, 14):
            intervals.append(
                ConsumptionInterval(
                    meter_id="ELEC-DEMO-01",
                    fuel_type=FuelType.ELECTRICITY,
                    start_at=f"2026-11-{day:02d}T00:00:00Z",
                    end_at=f"2026-11-{day:02d}T23:59:59Z",
                    kwh=10.0,
                )
            )
        intervals.append(
            ConsumptionInterval(
                meter_id="ELEC-DEMO-01",
                fuel_type=FuelType.ELECTRICITY,
                start_at="2026-11-14T00:00:00Z",
                end_at="2026-11-14T23:59:59Z",
                kwh=30.0,
            )
        )
        self.store.insert_consumption(intervals)

        self.store.upsert_bill(
            BillStatement(
                statement_id="BILL-2026-11",
                account_number=self.account_number,
                period_start="2026-11-01",
                period_end="2026-11-30",
                amount_pence=12000,
                issued_at="2026-12-01T09:00:00Z",
            )
        )
        self.store.upsert_perk(
            PerkOffer(
                perk_id="SAVING-SESSION-01",
                title="Saving Session: Dec 6",
                description="Save energy between 5pm and 6pm for bonus points.",
                is_claimed=False,
                expires_at="2026-12-06T18:00:00Z",
            )
        )

    def tearDown(self) -> None:
        self.store.close()

    def test_weekly_digest_structure_and_comparison(self) -> None:
        digest = self.engine.weekly_digest(self.account_number)
        self.assertEqual(digest["account_number"], self.account_number)
        self.assertIn("headline", digest)
        self.assertIn("current_7d", digest)
        self.assertIn("prior_7d", digest)
        self.assertIn("balance_health", digest)
        self.assertIn("open_perks", digest)
        self.assertGreater(digest["current_7d"]["kwh"], digest["prior_7d"]["kwh"])
        self.assertEqual(len(digest["open_perks"]), 1)

    def test_watch_alerts_detects_and_deduplicates(self) -> None:
        first = self.engine.watch_alerts(self.account_number)
        alert_types = {a["type"] for a in first["alerts"]}
        self.assertIn("usage_spike", alert_types)
        self.assertIn("amount_owed", alert_types)
        self.assertIn("new_bill", alert_types)
        self.assertIn("saving_session", alert_types)

        # Second call with identical state should deduplicate all alerts
        second = self.engine.watch_alerts(self.account_number)
        self.assertEqual(len(second["alerts"]), 0)

    def test_weekly_digest_includes_autopay_health(self) -> None:
        autopay = AutoPaySchedule(
            account_number=self.account_number,
            amount_pence=5000,  # £50/month
            collection_day=15,
            is_active=True,
        )
        digest = self.engine.weekly_digest(self.account_number, autopay=autopay)
        self.assertIn("autopay_health", digest)
        self.assertIsNotNone(digest["autopay_health"])
        self.assertEqual(digest["autopay_health"]["status"], "underpaying")

    def test_watch_alerts_autopay_shortfall_tariff_expiring_and_stale_meter(self) -> None:
        self.store.upsert_tariff(
            TariffAgreement(
                tariff_code="E-1R-FIX-26-12-01-A",
                display_name="Fixed Octopus",
                fuel_type=FuelType.ELECTRICITY,
                unit_rate_pence=25.0,
                standing_charge_pence=60.0,
                valid_to="2026-12-20T00:00:00Z",
            )
        )
        autopay = AutoPaySchedule(
            account_number=self.account_number,
            amount_pence=5000,  # £50/month, way below 14-day run-rate
            collection_day=15,
            is_active=True,
        )
        now = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
        res = self.engine.watch_alerts(self.account_number, autopay=autopay, now=now)
        by_type = {a["type"]: a for a in res["alerts"]}
        self.assertIn("autopay_shortfall", by_type)
        self.assertEqual(by_type["autopay_shortfall"]["severity"], "warning")
        self.assertIn("tariff_expiring", by_type)
        self.assertEqual(by_type["tariff_expiring"]["severity"], "warning")
        self.assertIn("stale_meter", by_type)
        self.assertEqual(by_type["stale_meter"]["severity"], "info")

        # Deduplication on second call
        res2 = self.engine.watch_alerts(self.account_number, autopay=autopay, now=now)
        self.assertEqual(len(res2["alerts"]), 0)


if __name__ == "__main__":
    unittest.main()
