import tempfile
import unittest
from pathlib import Path

from erniectrl.models import (
    AccountSnapshot,
    BillStatement,
    ConsumptionInterval,
    DraftStatus,
    FuelType,
    GuardrailError,
    MeterPoint,
    MutationType,
    NotFoundError,
    PerkOffer,
    TariffAgreement,
)
from erniectrl.store import SQLiteStore


class TestSQLiteStore(unittest.TestCase):
    def setUp(self):
        self.store = SQLiteStore(":memory:")

    def tearDown(self):
        self.store.close()

    def test_file_backed_wal_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "sub" / "ernie.db"
            file_store = SQLiteStore(db_path)
            try:
                mode = file_store.conn.execute("PRAGMA journal_mode;").fetchone()[0]
                self.assertEqual(mode.lower(), "wal")
            finally:
                file_store.close()

    def test_account_and_meter_crud(self):
        acc = AccountSnapshot(
            account_number="A-DEMO0001",
            balance_pence=12500,
            status="active",
            holder_name="Demo User",
        )
        self.store.upsert_account(acc)
        fetched = self.store.get_account("A-DEMO0001")
        self.assertIsNotNone(fetched)
        self.assertEqual(fetched.balance_pence, 12500)

        mp = MeterPoint(
            meter_id="1012345678901",
            fuel_type=FuelType.ELECTRICITY,
            serial_number="E-SERIAL-01",
            is_smart=True,
            account_number="A-DEMO0001",
        )
        self.store.upsert_meter_point(mp)
        meters = self.store.list_meter_points("A-DEMO0001")
        self.assertEqual(len(meters), 1)
        self.assertEqual(meters[0].meter_id, "1012345678901")

    def test_consumption_tariffs_bills_perks_and_alerts(self):
        intervals = [
            ConsumptionInterval(
                meter_id="1012345678901",
                fuel_type=FuelType.ELECTRICITY,
                start_at="2026-01-01T00:00:00Z",
                end_at="2026-01-01T00:30:00Z",
                kwh=0.45,
            )
        ]
        inserted = self.store.insert_consumption(intervals)
        self.assertEqual(inserted, 1)
        self.assertEqual(len(self.store.list_consumption("1012345678901")), 1)

        self.store.upsert_tariff(
            TariffAgreement(
                tariff_code="VAR-22-11-01",
                display_name="Flexible Octopus",
                fuel_type=FuelType.ELECTRICITY,
                unit_rate_pence=24.5,
                standing_charge_pence=60.0,
            )
        )
        self.assertEqual(len(self.store.list_tariffs(FuelType.ELECTRICITY)), 1)

        self.store.upsert_bill(
            BillStatement(
                statement_id="STMT-001",
                account_number="A-DEMO0001",
                period_start="2026-01-01",
                period_end="2026-01-31",
                amount_pence=8500,
            )
        )
        self.assertEqual(len(self.store.list_bills("A-DEMO0001")), 1)

        self.store.upsert_perk(PerkOffer(perk_id="PERK-1", title="Free Coffee"))
        self.assertEqual(len(self.store.list_perks()), 1)

        self.store.set_alert_state("low_balance", {"notified": True})
        self.assertEqual(self.store.get_alert_state("low_balance"), {"notified": True})

    def test_drafts_short_ids_and_unique_idempotency(self):
        d1 = self.store.create_draft(
            mutation_type=MutationType.METER_READING,
            payload={"meter_id": "1012345678901", "reading": 1234},
            idempotency_key="idem-1",
            reason="Monthly reading",
        )
        d2 = self.store.create_draft(
            mutation_type=MutationType.ONEOFF_PAYMENT,
            payload={"amount_gbp": 50},
            idempotency_key="idem-2",
        )
        self.assertEqual(d1.draft_id, "D-001")
        self.assertEqual(d2.draft_id, "D-002")
        self.assertEqual(d1.status, DraftStatus.PENDING)

        with self.assertRaises(GuardrailError):
            self.store.create_draft(
                mutation_type=MutationType.METER_READING,
                payload={"meter_id": "1012345678901", "reading": 1234},
                idempotency_key="idem-1",
            )

        updated = self.store.update_draft_status("D-001", DraftStatus.APPROVED)
        self.assertEqual(updated.status, DraftStatus.APPROVED)

        with self.assertRaises(NotFoundError):
            self.store.get_draft("D-999")

    def test_audit_log_append_only(self):
        e1 = self.store.append_audit(
            action="draft_created",
            mutation_type="meter_reading",
            actor="user",
            status="pending",
            details={"reading": 1234},
            draft_id="D-001",
        )
        self.assertEqual(e1.entry_id, 1)
        logs = self.store.list_audit_log()
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs[0].action, "draft_created")

    def test_get_latest_account_number(self):
        self.assertIsNone(self.store.get_latest_account_number())

        # Bills-only fallback -> latest by issued_at
        self.store.upsert_bill(
            BillStatement(
                statement_id="STMT-001",
                account_number="A-OLD0001",
                period_start="2026-01-01",
                period_end="2026-01-31",
                amount_pence=5000,
                issued_at="2026-02-01T00:00:00Z",
            )
        )
        self.store.upsert_bill(
            BillStatement(
                statement_id="STMT-002",
                account_number="A-NEW0002",
                period_start="2026-02-01",
                period_end="2026-02-28",
                amount_pence=6000,
                issued_at="2026-03-01T00:00:00Z",
            )
        )
        self.assertEqual(self.store.get_latest_account_number(), "A-NEW0002")

        # account_snapshot takes precedence, latest by updated_at
        self.store.upsert_account(
            AccountSnapshot(
                account_number="A-SNAP001",
                balance_pence=1000,
                status="active",
                holder_name="Older",
                updated_at="2026-03-05T00:00:00Z",
            )
        )
        self.store.upsert_account(
            AccountSnapshot(
                account_number="A-SNAP002",
                balance_pence=2000,
                status="active",
                holder_name="Newer",
                updated_at="2026-03-10T00:00:00Z",
            )
        )
        self.assertEqual(self.store.get_latest_account_number(), "A-SNAP002")

    def test_sync_timestamp_roundtrip(self) -> None:
        self.assertIsNone(self.store.get_sync_timestamp("account"))
        ts = self.store.set_sync_timestamp("account", "2026-12-07T10:00:00Z")
        self.assertEqual(ts, "2026-12-07T10:00:00Z")
        self.assertEqual(self.store.get_sync_timestamp("account"), "2026-12-07T10:00:00Z")

        auto_ts = self.store.set_sync_timestamp("consumption")
        self.assertTrue(auto_ts)
        self.assertEqual(self.store.get_sync_timestamp("consumption"), auto_ts)

    def test_replace_perks_purges_stale_rows(self) -> None:
        self.store.upsert_perk(
            PerkOffer(
                perk_id="saving-session-001",
                title="Stale Mock Session",
                description="Old mock",
                is_claimed=False,
            )
        )
        self.assertEqual(len(self.store.list_perks()), 1)

        self.store.replace_perks(
            [
                PerkOffer(
                    perk_id="SS-LIVE-01",
                    title="Live Session",
                    description="New live",
                    is_claimed=False,
                )
            ]
        )
        perks = self.store.list_perks()
        self.assertEqual([p.perk_id for p in perks], ["SS-LIVE-01"])

        self.store.replace_perks([])
        self.assertEqual(self.store.list_perks(), [])

    def test_mark_perk_claimed_updates_flag(self) -> None:
        self.store.replace_perks(
            [
                PerkOffer(
                    perk_id="SS-LIVE-01",
                    title="Live Session",
                    description="New live",
                    is_claimed=False,
                )
            ]
        )
        self.store.mark_perk_claimed("SS-LIVE-01")
        perks = self.store.list_perks()
        self.assertEqual(len(perks), 1)
        self.assertTrue(perks[0].is_claimed)


if __name__ == "__main__":
    unittest.main()
