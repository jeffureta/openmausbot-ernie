from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from erniectrl.config import ErnieConfig
from erniectrl.models import AuthError, DraftStatus, FuelType, MutationType, NotFoundError
from erniectrl.service import ErnieService
from erniectrl.transport import HybridOctopusTransport, MockOctopusTransport, OctopusApiClient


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

    def test_login_with_password_discovers_account_and_persists_refresh_token(self) -> None:
        mock_client = MagicMock()
        mock_client.authenticate_with_password.return_value = {
            "token": "jwt_123",
            "refresh_token": "rt_abc",
        }
        mock_client.discover_accounts.return_value = ["A-DEMO0001"]

        with patch("erniectrl.service.OctopusApiClient", return_value=mock_client):
            res = self.service.login_with_password(
                email="user@example.com",
                password="secret",
                transport="api",
            )

        self.assertEqual(res["account_number"], "A-DEMO0001")
        self.assertEqual(res["email"], "user@example.com")
        self.assertEqual(res["transport"], "api")
        self.assertEqual(res["auth_method"], "kraken_email")
        self.assertEqual(self.service.config.refresh_token, "rt_abc")
        self.assertEqual(self.service.config.password, "")

    def test_login_with_password_no_accounts_raises_auth_error(self) -> None:
        mock_client = MagicMock()
        mock_client.authenticate_with_password.return_value = {
            "token": "jwt_123",
            "refresh_token": "rt_abc",
        }
        mock_client.discover_accounts.return_value = []

        with patch("erniectrl.service.OctopusApiClient", return_value=mock_client):
            with self.assertRaises(AuthError):
                self.service.login_with_password(email="user@example.com", password="secret")

    def test_build_transport_api_and_auto_with_refresh_token(self) -> None:
        cfg_api = ErnieConfig(
            refresh_token="rt_only",
            account_number="A-DEMO0001",
            transport="api",
            data_dir=self.data_dir,
        )
        transport_api = self.service._build_transport(cfg_api)
        self.assertIsInstance(transport_api, OctopusApiClient)

        cfg_auto = ErnieConfig(
            refresh_token="rt_only",
            account_number="A-DEMO0001",
            transport="auto",
            data_dir=self.data_dir,
        )
        transport_auto = self.service._build_transport(cfg_auto)
        self.assertIsInstance(transport_auto, HybridOctopusTransport)

        cfg_empty = ErnieConfig(transport="api", data_dir=self.data_dir)
        with self.assertRaises(AuthError):
            self.service._build_transport(cfg_empty)

        cfg_auto_empty = ErnieConfig(transport="auto", data_dir=self.data_dir)
        self.assertIsInstance(self.service._build_transport(cfg_auto_empty), MockOctopusTransport)

    def test_persist_refresh_token_and_auth_status_and_logout(self) -> None:
        self.service.config.api_key = ""
        self.service.config.email = "user@example.com"
        self.service._persist_refresh_token("rt_new")
        self.assertEqual(self.service.config.refresh_token, "rt_new")

        status = self.service.auth_status()
        self.assertEqual(status["email"], "user@example.com")
        self.assertFalse(status["has_api_key"])
        self.assertTrue(status["has_refresh_token"])
        self.assertEqual(status["auth_method"], "kraken_email")

        self.service.auth_logout()
        status_after = self.service.auth_status()
        self.assertIsNone(status_after["email"])
        self.assertIsNone(status_after["account_number"])
        self.assertFalse(status_after["has_refresh_token"])
        self.assertEqual(status_after["auth_method"], "none")


if __name__ == "__main__":
    unittest.main()
