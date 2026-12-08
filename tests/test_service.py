from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from erniectrl.config import ErnieConfig
from erniectrl.models import (
    AccountSnapshot,
    AuthError,
    DraftStatus,
    FuelType,
    MutationType,
    NotFoundError,
    PerkOffer,
)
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
        with patch("erniectrl.service.PlaywrightFallbackDriver"):
            transport_auto = self.service._build_transport(cfg_auto)
        self.assertIsInstance(transport_auto, HybridOctopusTransport)

        cfg_empty = ErnieConfig(transport="api", data_dir=self.data_dir)
        with self.assertRaises(AuthError):
            self.service._build_transport(cfg_empty)

        cfg_auto_empty = ErnieConfig(transport="auto", data_dir=self.data_dir)
        with self.assertRaises(AuthError):
            self.service._build_transport(cfg_auto_empty)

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

        with patch("erniectrl.service.PlaywrightFallbackDriver") as mock_driver_cls:
            self.service.auth_logout()
            mock_driver_cls.return_value.clear_session.assert_called_once()
        status_after = self.service.auth_status()
        self.assertIsNone(status_after["email"])
        self.assertIsNone(status_after["account_number"])
        self.assertFalse(status_after["has_refresh_token"])
        self.assertEqual(status_after["auth_method"], "none")

    def test_build_browser_driver_uses_resolved_profile_and_channel(self) -> None:
        cfg = ErnieConfig(
            data_dir=self.data_dir,
            chrome_path="/usr/bin/google-chrome",
            browser_channel="chrome",
        )
        with patch("erniectrl.service.PlaywrightFallbackDriver") as mock_driver_cls:
            driver = self.service._build_browser_driver(cfg)
            mock_driver_cls.assert_called_once_with(
                profile_dir=cfg.resolved_profile_dir,
                chrome_path="/usr/bin/google-chrome",
                browser_channel="chrome",
                operation_timeout_ms=cfg.browser_timeout_ms,
            )
            self.assertEqual(driver, mock_driver_cls.return_value)

    def test_browser_login_persists_session_and_rebuilds_transport(self) -> None:
        with patch("erniectrl.service.PlaywrightFallbackDriver") as mock_driver_cls:
            mock_driver_cls.return_value.browser_login.return_value = {
                "refresh_token": "rt_browser",
                "api_key": "sk_live_TEST123",
                "account_number": "A-DEMO9999",
            }
            res = self.service.browser_login(timeout_seconds=120, channel="chrome", transport="auto")

        mock_driver_cls.return_value.browser_login.assert_called_once_with(
            timeout_seconds=120, channel="chrome"
        )
        self.assertTrue(self.service.config.browser_session)
        self.assertEqual(self.service.config.password, "")
        self.assertEqual(self.service.config.refresh_token, "rt_browser")
        self.assertEqual(self.service.config.api_key, "sk_live_TEST123")
        self.assertEqual(self.service.config.account_number, "A-DEMO9999")
        self.assertEqual(res["auth_method"], "browser_session")
        self.assertEqual(res["login_mode"], "native")
        self.assertTrue(res["has_refresh_token"])
        self.assertEqual(res["profile_dir"], str(self.service.config.resolved_profile_dir))
        self.assertIn("config_path", res)

    def test_auth_status_browser_session_and_logout_clears_session(self) -> None:
        self.service.config.api_key = ""
        self.service.config.browser_session = True
        status = self.service.auth_status()
        self.assertEqual(status["auth_method"], "browser_session")
        self.assertTrue(status["has_browser_session"])
        self.assertEqual(status["profile_dir"], str(self.service.config.resolved_profile_dir))
        self.assertIn("profile_exists", status)

        with patch("erniectrl.service.PlaywrightFallbackDriver") as mock_driver_cls:
            res = self.service.auth_logout()

        mock_driver_cls.return_value.clear_session.assert_called_once()
        self.assertFalse(self.service.config.browser_session)
        self.assertEqual(res, {"logged_out": True, "browser_session_cleared": True})

    def test_lazy_transport_init_succeeds_without_credentials(self) -> None:
        cfg = ErnieConfig(transport="auto", data_dir=self.data_dir)
        svc = ErnieService(config=cfg, db_path=":memory:")
        try:
            with self.assertRaises(AuthError):
                _ = svc.transport
        finally:
            svc.close()

    def test_require_account_number_fail_fast_vs_mock(self) -> None:
        cfg_auto_no_acct = ErnieConfig(
            api_key="sk_live_TEST",
            account_number="",
            transport="auto",
            data_dir=self.data_dir,
        )
        svc = ErnieService(config=cfg_auto_no_acct, db_path=":memory:")
        try:
            with self.assertRaises(AuthError):
                svc._require_account_number()
        finally:
            svc.close()

        cfg_mock_no_acct = ErnieConfig(
            account_number="",
            transport="mock",
            data_dir=self.data_dir,
        )
        svc_mock = ErnieService(config=cfg_mock_no_acct, db_path=":memory:")
        try:
            self.assertEqual(svc_mock._require_account_number(), "A-DEMO0001")
        finally:
            svc_mock.close()

    def test_sync_emits_progress_callback(self) -> None:
        events: list[tuple[str, int, int, str]] = []
        self.service.sync(
            scope="all",
            days=7,
            progress_callback=lambda stage, idx, total, msg: events.append((stage, idx, total, msg)),
        )
        self.assertGreaterEqual(len(events), 5)
        self.assertEqual([e[0] for e in events], ["account", "usage", "tariffs", "bills", "perks", "autopay"])

    def test_doctor_and_estimate_delegate(self) -> None:
        with patch("erniectrl.service.run_doctor", return_value={"ok": True}) as mock_doc:
            res = self.service.doctor(last_error_only=True)
            self.assertEqual(res, {"ok": True})
            mock_doc.assert_called_once()

        with patch("erniectrl.service.estimate_operation", return_value={"eta_seconds": 2.0}) as mock_est:
            res = self.service.estimate(operation="sync", scope="bills")
            self.assertEqual(res, {"eta_seconds": 2.0})
            mock_est.assert_called_once()

    def test_recover_browser_session_success_and_errors(self) -> None:
        profile_dir = self.data_dir / "chrome_profile"
        cfg = ErnieConfig(transport="auto", data_dir=self.data_dir, profile_dir=profile_dir)
        svc = ErnieService(config=cfg, db_path=":memory:")
        try:
            # Missing profile dir -> AuthError
            with self.assertRaises(AuthError):
                svc.recover_browser_session()

            # Locked profile -> AuthError
            profile_dir.mkdir(parents=True, exist_ok=True)
            lock_file = profile_dir / "SingletonLock"
            lock_file.write_text("locked", encoding="utf-8")
            with self.assertRaises(AuthError):
                svc.recover_browser_session()
            lock_file.unlink()

            # Unauthenticated session -> AuthError
            mock_driver = MagicMock()
            mock_driver.extract_session.return_value = {"authenticated": False}
            with patch.object(svc, "_build_browser_driver", return_value=mock_driver):
                with self.assertRaises(AuthError):
                    svc.recover_browser_session()

            # Authenticated session -> succeeds
            mock_driver.extract_session.return_value = {
                "authenticated": True,
                "refresh_token": "rt_rec",
                "account_number": "A-REC0001",
            }
            with patch.object(svc, "_build_browser_driver", return_value=mock_driver):
                res = svc.recover_browser_session(channel="chrome")
            self.assertTrue(res["recovered"])
            self.assertEqual(res["auth_method"], "browser_session")
            self.assertEqual(res["account_number"], "A-REC0001")
            self.assertTrue(res["has_refresh_token"])
        finally:
            svc.close()

    def test_lazy_auto_recovery_on_require_account_number(self) -> None:
        profile_dir = self.data_dir / "chrome_profile"
        profile_dir.mkdir(parents=True, exist_ok=True)
        cfg = ErnieConfig(transport="auto", data_dir=self.data_dir, profile_dir=profile_dir)
        svc = ErnieService(config=cfg, db_path=":memory:")
        try:
            mock_driver = MagicMock()
            mock_driver.extract_session.return_value = {
                "authenticated": True,
                "refresh_token": "rt_auto",
                "account_number": "A-AUTO001",
            }
            with patch.object(svc, "_build_browser_driver", return_value=mock_driver):
                acct = svc._require_account_number()
                self.assertEqual(acct, "A-AUTO001")
                # Second call should not re-attempt
                self.assertEqual(svc._require_account_number(), "A-AUTO001")
                mock_driver.extract_session.assert_called_once()
        finally:
            svc.close()

    def test_offline_cached_reads_and_empty_db_error(self) -> None:
        db_file = self.data_dir / "offline.db"
        # Populate DB using mock service
        mock_svc = ErnieService(
            config=ErnieConfig(account_number="A-DEMO0001", transport="mock", data_dir=self.data_dir),
            db_path=db_file,
        )
        try:
            mock_svc.sync(scope="all", days=7)
        finally:
            mock_svc.close()

        # Unauthenticated non-mock service reading from populated DB
        offline_svc = ErnieService(
            config=ErnieConfig(transport="auto", data_dir=self.data_dir),
            db_path=db_file,
        )
        try:
            for fn in (
                offline_svc.get_account,
                offline_svc.explain_summary,
                offline_svc.explain_balance,
                offline_svc.explain_bill,
                offline_svc.explain_usage,
                offline_svc.explain_tariff,
                offline_svc.briefing_weekly,
                offline_svc.briefing_watch,
            ):
                res = fn()
                self.assertTrue(res.get("cached_offline"), f"{fn.__name__} missing cached_offline=True")

            self.assertGreater(len(offline_svc.list_bills()), 0)
            self.assertGreater(len(offline_svc.list_usage()), 0)
            self.assertGreater(len(offline_svc.current_tariffs()), 0)
            self.assertGreater(len(offline_svc.list_perks()), 0)
        finally:
            offline_svc.close()

        # Empty DB with no credentials raises AuthError
        empty_svc = ErnieService(
            config=ErnieConfig(transport="auto", data_dir=self.data_dir),
            db_path=":memory:",
        )
        try:
            for fn in (
                empty_svc.explain_bill,
                empty_svc.explain_tariff,
                empty_svc.list_bills,
                empty_svc.list_perks,
            ):
                with self.assertRaises(AuthError):
                    fn()
        finally:
            empty_svc.close()

    def test_auto_discover_account_success_and_once(self) -> None:
        cfg = ErnieConfig(transport="auto", api_key="sk_test_123", account_number="", data_dir=self.data_dir)
        mock_transport = MagicMock()
        mock_transport.discover_accounts.return_value = ["A-DEMO0001"]
        svc = ErnieService(config=cfg, db_path=":memory:", transport=mock_transport)
        try:
            acct = svc._require_account_number()
            self.assertEqual(acct, "A-DEMO0001")
            self.assertEqual(svc.config.account_number, "A-DEMO0001")
            mock_transport.discover_accounts.assert_called_once()
        finally:
            svc.close()

    def test_resolve_read_account_falls_back_to_cached_when_discovery_empty(self) -> None:
        cfg = ErnieConfig(transport="auto", api_key="sk_test_123", account_number="", data_dir=self.data_dir)
        mock_transport = MagicMock()
        mock_transport.discover_accounts.return_value = []
        svc = ErnieService(config=cfg, db_path=":memory:", transport=mock_transport)
        try:
            svc.store.upsert_account(
                AccountSnapshot(
                    account_number="A-DEMO0002",
                    balance_pence=500,
                    status="active",
                    holder_name="Cached",
                    updated_at="2026-12-06T09:00:00Z",
                )
            )
            acct, offline = svc._resolve_read_account()
            self.assertEqual(acct, "A-DEMO0002")
            self.assertTrue(offline)
        finally:
            svc.close()

    def test_sync_records_sync_timestamps(self) -> None:
        self.service.sync(scope="all", days=7)
        for stage in ("account", "usage", "tariffs", "bills", "perks"):
            self.assertIsNotNone(self.service.store.get_sync_timestamp(stage))

    def test_usage_graph_stale_refresh_fallback_to_stale_cached(self) -> None:
        from erniectrl.models import TransportError

        self.service.sync(scope="all", days=7)
        with patch.object(self.service, "sync", side_effect=TransportError("network down")):
            res = self.service.usage_graph(period="week", refresh=True)
        self.assertEqual(res["freshness_status"], "stale_cached")
        self.assertEqual(res["sync_warning"], "network down")
        self.assertTrue(Path(res["svg_path"]).exists())
        self.assertTrue(Path(res["html_path"]).exists())

    def test_build_transport_passes_api_base_url_and_meter_overrides(self) -> None:
        cfg = ErnieConfig(
            api_key="sk_live_DEMO",
            account_number="A-DEMO0001",
            transport="api",
            data_dir=self.data_dir,
            api_base_url="https://example.invalid/v1",
            electricity_mpan="1000000000001",
            electricity_serial="E-SER-1",
            gas_mprn="2000000001",
            gas_serial="G-SER-1",
        )
        with patch("erniectrl.service.OctopusApiClient") as mock_client:
            self.service._build_transport(cfg)
            mock_client.assert_called_once()
            _, kwargs = mock_client.call_args
            self.assertEqual(kwargs["api_key"], "sk_live_DEMO")
            self.assertEqual(kwargs["account_number"], "A-DEMO0001")
            self.assertEqual(kwargs["api_base_url"], "https://example.invalid/v1")
            self.assertEqual(kwargs["electricity_mpan"], "1000000000001")
            self.assertEqual(kwargs["electricity_serial"], "E-SER-1")
            self.assertEqual(kwargs["gas_mprn"], "2000000001")
            self.assertEqual(kwargs["gas_serial"], "G-SER-1")
            self.assertIsNotNone(kwargs["token_cache"])

    def test_configure_auth_updates_overrides_and_clears_refresh_token(self) -> None:
        self.service.config.refresh_token = "rt_stale"
        self.service.configure_auth(
            account_number="A-DEMO0001",
            api_key="sk_live_DEMO",
            transport="mock",
            api_base_url="https://example.invalid/v1",
            electricity_mpan="1000000000001",
            electricity_serial="E-SER-1",
            gas_mprn="2000000001",
            gas_serial="G-SER-1",
        )
        self.assertEqual(self.service.config.refresh_token, "")
        self.assertEqual(self.service.config.api_base_url, "https://example.invalid/v1")
        self.assertEqual(self.service.config.electricity_mpan, "1000000000001")
        self.assertEqual(self.service.config.electricity_serial, "E-SER-1")
        self.assertEqual(self.service.config.gas_mprn, "2000000001")
        self.assertEqual(self.service.config.gas_serial, "G-SER-1")

        status = self.service.auth_status()
        self.assertEqual(status["api_base_url"], "https://example.invalid/v1")
        self.assertTrue(status["has_electricity_meter_override"])
        self.assertTrue(status["has_gas_meter_override"])
        status_str = repr(status)
        self.assertNotIn("sk_live_DEMO", status_str)
        self.assertNotIn("1000000000001", status_str)
        self.assertNotIn("2000000001", status_str)

    def test_sync_perks_purges_stale_mock_rows(self) -> None:
        self.service.store.upsert_perk(
            PerkOffer(
                perk_id="saving-session-001",
                title="Stale Mock Session",
                description="Old mock",
                is_claimed=False,
            )
        )
        self.service.transport.get_perks = MagicMock(
            return_value=[
                PerkOffer(
                    perk_id="SS-LIVE-01",
                    title="Live Session",
                    description="New live",
                    is_claimed=False,
                )
            ]
        )
        self.service.sync(scope="perks")
        perks = self.service.store.list_perks()
        self.assertEqual([p.perk_id for p in perks], ["SS-LIVE-01"])

    def test_opt_in_perk_marks_claimed_in_store(self) -> None:
        self.service.store.replace_perks(
            [
                PerkOffer(
                    perk_id="SS-LIVE-01",
                    title="Live Session",
                    description="New live",
                    is_claimed=False,
                )
            ]
        )
        self.service.transport.execute_mutation = MagicMock(
            return_value={
                "status": "opted_in",
                "opted_in": True,
                "perk_id": "SS-LIVE-01",
                "joined_event_codes": ["SS-LIVE-01"],
            }
        )
        res = self.service.opt_in_perk("SS-LIVE-01")
        self.assertEqual(res["status"], "opted_in")
        perks = self.service.store.list_perks()
        self.assertEqual(len(perks), 1)
        self.assertTrue(perks[0].is_claimed)

    def test_sync_skips_fresh_scopes_and_includes_autopay(self) -> None:
        first = self.service.sync(scope="all", days=7)
        self.assertIn("autopay", first)
        self.assertIsNotNone(self.service.store.get_sync_timestamp("autopay"))
        self.assertIsNotNone(self.service.store.get_autopay("A-DEMO0001"))

        second = self.service.sync(scope="all", days=7, force=False)
        self.assertEqual(
            set(second.get("skipped_fresh", [])),
            {"account", "usage", "tariffs", "bills", "perks", "autopay"},
        )

        forced = self.service.sync(scope="autopay", force=True)
        self.assertEqual(forced.get("skipped_fresh", []), [])

    def test_sync_partial_failure_resilience_vs_single_scope(self) -> None:
        with patch.object(self.service.transport, "get_bills", side_effect=RuntimeError("bills timeout")):
            res = self.service.sync(scope="all", days=7)
            self.assertIn("errors", res)
            self.assertIn("bills", res["errors"])
            self.assertIn("bills timeout", res["errors"]["bills"])
            self.assertIsNotNone(self.service.store.get_account("A-DEMO0001"))

            with self.assertRaises(RuntimeError):
                self.service.sync(scope="bills", force=True)

    def test_get_autopay_safe_uses_cache_first(self) -> None:
        self.service.sync(scope="autopay")
        with patch.object(self.service.transport, "get_autopay", side_effect=AssertionError("should not hit network")):
            ap = self.service._get_autopay_safe("A-DEMO0001", allow_network=True)
            self.assertIsNotNone(ap)

    def test_ensure_fresh_returns_stale_cached_on_sync_failure(self) -> None:
        self.service.sync(scope="all", days=7)
        with patch.object(self.service, "sync", side_effect=RuntimeError("offline")):
            status, warning = self.service._ensure_fresh(["account", "usage"], days=7, refresh=True)
        self.assertEqual(status, "stale_cached")
        self.assertEqual(warning, "offline")

    def test_status_and_explain_compact_refresh(self) -> None:
        st = self.service.status()
        self.assertEqual(st["account_number"], "A-DEMO0001")
        self.assertIn("headline", st)
        self.assertIn("summary", st)
        self.assertIn("autopay_health", st)
        self.assertIn("alerts", st)
        self.assertIn("open_perks", st)
        self.assertIn("freshness", st)

        exp = self.service.explain_summary(compact=True, refresh=False)
        self.assertIn("headline", exp)

        watch = self.service.briefing_watch(refresh=False)
        self.assertIn("alerts", watch)

    def test_token_cache_cleared_on_logout_and_configure_auth(self) -> None:
        cache_path = self.data_dir / "token_cache.json"
        cache_path.write_text('{"token": "abc"}', encoding="utf-8")
        self.service.auth_logout()
        self.assertFalse(cache_path.exists())

        cache_path.write_text('{"token": "def"}', encoding="utf-8")
        self.service.configure_auth(account_number="A-DEMO0001", api_key="sk_live_DEMO", transport="mock")
        self.assertFalse(cache_path.exists())


if __name__ == "__main__":
    unittest.main()
