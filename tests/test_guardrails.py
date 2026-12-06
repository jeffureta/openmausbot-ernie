import unittest

from erniectrl.guardrails import GuardrailsEngine
from erniectrl.models import DraftStatus, GuardrailError, MutationType, ValidationError
from erniectrl.store import SQLiteStore


class TestGuardrailsEngine(unittest.TestCase):
    def setUp(self):
        self.store = SQLiteStore(":memory:")
        self.engine = GuardrailsEngine(self.store)

    def tearDown(self):
        self.store.close()

    def test_draft_first_lifecycle_execute_success(self):
        draft = self.engine.stage_draft(
            mutation_type=MutationType.METER_READING,
            payload={"meter_id": "1012345678901", "reading": 4500},
            idempotency_key="read-1",
            reason="Monthly read",
        )
        self.assertEqual(draft.status, DraftStatus.PENDING)

        # Cannot execute pending draft
        with self.assertRaises(GuardrailError):
            self.engine.execute_draft(draft.draft_id, executor=lambda d: {"ok": True})

        approved = self.engine.approve_draft(draft.draft_id, actor="user")
        self.assertEqual(approved.status, DraftStatus.APPROVED)

        executed = self.engine.execute_draft(
            draft.draft_id, executor=lambda d: {"submitted": True}, actor="system"
        )
        self.assertEqual(executed.status, DraftStatus.EXECUTED)
        self.assertEqual(executed.result, {"submitted": True})

        # Cannot re-execute
        with self.assertRaises(GuardrailError):
            self.engine.execute_draft(draft.draft_id, executor=lambda d: {"ok": True})

    def test_reject_draft_prevents_execution(self):
        draft = self.engine.stage_draft(
            mutation_type=MutationType.ONEOFF_PAYMENT,
            payload={"amount_gbp": 100},
            idempotency_key="pay-1",
        )
        rejected = self.engine.reject_draft(draft.draft_id, reason="Not needed")
        self.assertEqual(rejected.status, DraftStatus.REJECTED)

        with self.assertRaises(GuardrailError):
            self.engine.approve_draft(draft.draft_id)

    def test_input_bounds_validation(self):
        # Negative meter reading
        with self.assertRaises(ValidationError):
            self.engine.stage_draft(
                mutation_type=MutationType.METER_READING,
                payload={"meter_id": "1012345678901", "reading": -5},
                idempotency_key="bad-read",
            )

        # Amount out of bounds (< 1 or > 5000)
        with self.assertRaises(ValidationError):
            self.engine.stage_draft(
                mutation_type=MutationType.ONEOFF_PAYMENT,
                payload={"amount_gbp": 0.5},
                idempotency_key="bad-pay-low",
            )
        with self.assertRaises(ValidationError):
            self.engine.stage_draft(
                mutation_type=MutationType.REFUND_REQUEST,
                payload={"amount_gbp": 5001},
                idempotency_key="bad-refund-high",
            )

        # Autopay day out of bounds (1..28)
        with self.assertRaises(ValidationError):
            self.engine.stage_draft(
                mutation_type=MutationType.AUTOPAY_CHANGE,
                payload={"amount_gbp": 120, "collection_day": 31},
                idempotency_key="bad-day",
            )

    def test_idempotency_key_enforced(self):
        self.engine.stage_draft(
            mutation_type=MutationType.TARIFF_SWITCH,
            payload={"tariff_code": "VAR-22-11-01"},
            idempotency_key="switch-1",
        )
        with self.assertRaises(GuardrailError):
            self.engine.stage_draft(
                mutation_type=MutationType.TARIFF_SWITCH,
                payload={"tariff_code": "VAR-22-11-01"},
                idempotency_key="switch-1",
            )

    def test_harmless_perks_direct_execution_audit_logged(self):
        result = self.engine.execute_harmless_perk(
            mutation_type=MutationType.WHEEL_SPIN,
            payload={"account_number": "A-DEMO0001"},
            executor=lambda p: {"prize": "800 Octoplus points"},
            actor="user",
        )
        self.assertEqual(result["prize"], "800 Octoplus points")
        logs = self.store.list_audit_log()
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs[0].mutation_type, "wheel_spin")
        self.assertEqual(logs[0].status, "executed")

        # Financial mutation cannot use execute_harmless_perk
        with self.assertRaises(GuardrailError):
            self.engine.execute_harmless_perk(
                mutation_type=MutationType.ONEOFF_PAYMENT,
                payload={"amount_gbp": 50},
                executor=lambda p: {},
            )


if __name__ == "__main__":
    unittest.main()
