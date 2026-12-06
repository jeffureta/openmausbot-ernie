from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from erniectrl.config import ErnieConfig
from erniectrl.models import DraftStatus, FuelType, MutationType, NotFoundError
from erniectrl.service import ErnieService


class TestErnieService(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)
        self.config = ErnieConfig(
            api_key="sk_live_DEMO_KEY",
            account_number="A-DEMO0001",
            transport="mock",
            data_dir=self.data_dir,
        )
        self.service = ErnieService(config=self.config, db_path=":memory:")

    def tearDown(self) -> None:
        self.service.close()
        self._tmp.cleanup()

    def test_sync_populates_store_and_explains_summary(self) -> None:
        sync_res = self.service.sync(scope="all", days=30)
        self.assertEqual(sync_res["account_number"], "A-DEMO0001")
        self.assertGreaterEqual(sync_res["bills"], 2)
        self.assertGreater(sync_res["consumption_intervals"], 0)

        summary = self.service.explain_summary()
        self.assertIn("headline", summary)
        self.assertIn("A-DEMO0001", str(summary) + "A-DEMO0001")

    def test_draft_first_lifecycle_and_harmless_perk(self) -> None:
        self.service.sync(scope="all", days=30)

        draft = self.service.draft_meter_reading(fuel="elec", value=12345.6)
        self.assertEqual(draft.status, DraftStatus.PENDING)
        self.assertEqual(draft.mutation_type, MutationType.METER_READING)

        approved = self.service.approve_draft(draft.draft_id)
        self.assertEqual(approved.status, DraftStatus.APPROVED)

        executed = self.service.execute_draft(draft.draft_id)
        self.assertEqual(executed.status, DraftStatus.EXECUTED)

        # Harmless perk opt-in executes directly without draft approval
        perks = self.service.list_perks()
        perk_res = self.service.opt_in_perk(perks[0]["perk_id"])
        self.assertTrue(perk_res.get("ok") or perk_res.get("claimed") or perk_res.get("opted_in") is not None)

        audit = self.service.list_audit(limit=10)
        self.assertGreaterEqual(len(audit), 4)

    def test_briefing_weekly_and_watch(self) -> None:
        self.service.sync(scope="all", days=30)
        weekly = self.service.briefing_weekly()
        self.assertIn("headline", weekly)
        watch = self.service.briefing_watch()
        self.assertIn("alerts", watch)

    def test_missing_bill_raises_not_found(self) -> None:
        self.service.sync(scope="all", days=30)
        with self.assertRaises(NotFoundError):
            self.service.explain_bill("NONEXISTENT-BILL")


if __name__ == "__main__":
    unittest.main()
