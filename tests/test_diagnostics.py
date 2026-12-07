"""Tests for erniectrl.diagnostics."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import stat
import tempfile
import time
import unittest
from pathlib import Path

from erniectrl.config import ErnieConfig
from erniectrl.diagnostics import (
    DiagnosticReport,
    DiagnosticStore,
    build_diagnostic_report,
    redact_argv,
    run_doctor,
)
from erniectrl.models import (
    AuthError,
    GuardrailError,
    NotFoundError,
    TransportError,
    ValidationError,
)


class TestRedactArgv(unittest.TestCase):
    def test_redacts_secret_flags_space_and_equals(self) -> None:
        argv = [
            "erniectrl",
            "auth",
            "--api-key",
            "sk_live_" + "secret123",
            "--password=my-super-secret",
            "--token",
            "tok_abc",
            "--refresh-token=ref_xyz",
            "--account",
            "A-DEMO0001",
            "--email",
            "user@example.com",
        ]
        redacted = redact_argv(argv)
        self.assertNotIn("sk_live_" + "secret123", redacted)
        self.assertNotIn("my-super-secret", redacted)
        self.assertNotIn("tok_abc", redacted)
        self.assertNotIn("ref_xyz", redacted)
        self.assertNotIn("A-DEMO0001", redacted)
        self.assertNotIn("user@example.com", redacted)
        self.assertIn("--api-key [REDACTED]", redacted)
        self.assertIn("--password=[REDACTED]", redacted)
        self.assertIn("--token [REDACTED]", redacted)
        self.assertIn("--refresh-token=[REDACTED]", redacted)
        self.assertIn("[REDACTED_ACCOUNT]", redacted)
        self.assertIn("[REDACTED_EMAIL]", redacted)


class TestBuildDiagnosticReport(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tmpdir.name)
        self.config = ErnieConfig(
            api_key="sk_live_" + "1234567890",
            account_number="A-DEMO0001",
            transport="api",
            data_dir=self.data_dir,
        )

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_report_fields_and_redaction(self) -> None:
        cause = ValueError("bad token Bearer eyJhbGciOiJIUzI1NiJ9.abc.def for user@example.com")
        exc = AuthError(f"Failed for A-DEMO0001 with {'sk_live_' + '1234567890'}")
        exc.__cause__ = cause

        report = build_diagnostic_report(
            exc,
            config=self.config,
            argv=["erniectrl", "balance", "--api-key", "sk_live_" + "1234567890"],
            elapsed_ms=42,
        )

        self.assertIsInstance(report, DiagnosticReport)
        self.assertRegex(report.error_id, r"^ERR-\d{8}-\d{6}-[0-9a-f]{4}$")
        self.assertRegex(report.timestamp, r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")
        self.assertEqual(report.error_code, "AuthError")
        self.assertEqual(report.category, "auth")
        self.assertEqual(report.elapsed_ms, 42)

        # Redaction checks
        self.assertNotIn("sk_live_" + "1234567890", report.message)
        self.assertNotIn("A-DEMO0001", report.message)
        self.assertNotIn("user@example.com", report.root_cause)
        self.assertNotIn("eyJhbGciOiJIUzI1NiJ9", report.root_cause)
        self.assertIn("ValueError:", report.root_cause)
        self.assertTrue(report.hint)

        # Context checks
        self.assertEqual(report.context["auth_method"], "api_key")
        self.assertEqual(report.context["transport"], "api")
        self.assertTrue(report.context["account_configured"])
        self.assertTrue(report.context["has_api_key"])
        self.assertFalse(report.context["has_refresh_token"])
        self.assertFalse(report.context["has_browser_session"])
        self.assertFalse(report.context["config_exists"])
        self.assertFalse(report.context["profile_exists"])
        self.assertFalse(report.context["profile_locked"])
        self.assertFalse(report.context["db_exists"])

        # Copy-paste report format
        self.assertTrue(report.copy_paste_report.startswith("```text\n"))
        self.assertTrue(report.copy_paste_report.rstrip().endswith("```"))
        self.assertIn("=== ERNIE DIAGNOSTIC REPORT ===", report.copy_paste_report)
        self.assertIn(report.error_id, report.copy_paste_report)
        self.assertIn("Error Code:", report.copy_paste_report)
        self.assertIn("Next Step:", report.copy_paste_report)
        self.assertNotIn("sk_live_" + "1234567890", report.copy_paste_report)
        self.assertNotIn("A-DEMO0001", report.copy_paste_report)

    def test_error_categories(self) -> None:
        cases = [
            (AuthError("bad auth"), "AuthError", "auth"),
            (TimeoutError("timed out"), "TimeoutError", "timeout"),
            (TransportError("request timed out after 10s"), "TransportError", "timeout"),
            (TransportError("Timeout waiting for selector"), "TransportError", "timeout"),
            (TransportError("HTTP 502"), "TransportError", "transport"),
            (ValidationError("bad input"), "ValidationError", "validation"),
            (GuardrailError("draft required"), "GuardrailError", "guardrail"),
            (NotFoundError("missing"), "NotFoundError", "not_found"),
            (RuntimeError("boom"), "UnexpectedError", "internal"),
        ]
        for exc, expected_code, expected_cat in cases:
            rep = build_diagnostic_report(exc, config=self.config, argv=["erniectrl"], elapsed_ms=1)
            self.assertEqual(rep.error_code, expected_code)
            self.assertEqual(rep.category, expected_cat)

    def test_auth_hint_when_session_without_account(self) -> None:
        cfg = ErnieConfig(data_dir=self.data_dir, refresh_token="rt_secret_123")
        rep = build_diagnostic_report(
            AuthError("account missing"),
            config=cfg,
            argv=["erniectrl", "sync"],
            elapsed_ms=1,
        )
        self.assertEqual(
            rep.hint,
            "Session credentials exist without an account number. Run `erniectrl auth recover --account <[REDACTED_ACCOUNT]>` (or `erniectrl auth login`) and verify with `erniectrl doctor`.",
        )


class TestDiagnosticStore(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tmpdir.name)
        self.config = ErnieConfig(data_dir=self.data_dir)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_append_permissions_cap_and_read(self) -> None:
        store = DiagnosticStore(self.data_dir, max_entries=3)
        self.assertIsNone(store.last_error())
        self.assertEqual(store.read_recent(), [])

        for i in range(5):
            rep = build_diagnostic_report(
                RuntimeError(f"err-{i}"),
                config=self.config,
                argv=["erniectrl", "test"],
                elapsed_ms=i,
            )
            store.append(rep)

        log_path = self.data_dir / "diagnostics.jsonl"
        self.assertTrue(log_path.exists())
        mode = stat.S_IMODE(os.stat(log_path).st_mode)
        self.assertEqual(mode, 0o600)

        lines = log_path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 3)
        recent = store.read_recent(limit=2)
        self.assertEqual(len(recent), 2)
        self.assertEqual(recent[-1]["message"], "err-4")
        last = store.last_error()
        self.assertIsNotNone(last)
        assert last is not None
        self.assertEqual(last["message"], "err-4")


class TestRunDoctor(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tmpdir.name)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_doctor_local_checks(self) -> None:
        (self.data_dir / "config.json").write_text("{}", encoding="utf-8")
        profile_dir = self.data_dir / "chrome-profile"
        profile_dir.mkdir(parents=True)
        (profile_dir / "SingletonLock").write_text("1234", encoding="utf-8")

        db_path = self.data_dir / "ernie.db"
        conn = sqlite3.connect(db_path)
        conn.execute("CREATE TABLE drafts (id TEXT PRIMARY KEY)")
        conn.execute("INSERT INTO drafts (id) VALUES ('d1'), ('d2')")
        conn.commit()
        conn.close()

        config = ErnieConfig(
            api_key="sk_live_" + "abc",
            account_number="A-DEMO0001",
            transport="api",
            data_dir=self.data_dir,
        )

        store = DiagnosticStore(self.data_dir)
        store.append(
            build_diagnostic_report(
                TransportError("502"),
                config=config,
                argv=["erniectrl", "balance"],
                elapsed_ms=10,
            )
        )

        t0 = time.monotonic()
        res = run_doctor(config, db_path=db_path)
        elapsed_ms = (time.monotonic() - t0) * 1000
        self.assertLess(elapsed_ms, 100.0)

        self.assertTrue(res["healthy"])
        self.assertTrue(res["config_exists"])
        self.assertEqual(res["auth_method"], "api_key")
        self.assertEqual(res["transport"], "api")
        self.assertTrue(res["account_configured"])
        self.assertTrue(res["profile_exists"])
        self.assertTrue(res["profile_locked"])
        self.assertTrue(res["db_exists"])
        self.assertEqual(res["db_tables"], {"drafts": 2})
        self.assertEqual(res["recent_error_count"], 1)
        self.assertIsNotNone(res["last_error"])

    def test_doctor_last_error_only(self) -> None:
        config = ErnieConfig(data_dir=self.data_dir)
        res = run_doctor(config, last_error_only=True)
        self.assertIn("last_error", res)
        self.assertIsNone(res["last_error"])

    def test_auth_hints_context_aware(self) -> None:
        # 1) Default auth hint (no profile)
        cfg_default = ErnieConfig(data_dir=self.data_dir)
        rep_default = build_diagnostic_report(
            AuthError("auth failed"),
            config=cfg_default,
            argv=["erniectrl", "balance"],
            elapsed_ms=5,
        )
        self.assertIn("erniectrl auth login", rep_default.hint)
        self.assertIn("erniectrl auth configure --account <num> --api-key <key>", rep_default.hint)
        self.assertIn("erniectrl doctor", rep_default.hint)
        self.assertNotIn("erniectrl auth.", rep_default.hint)

        # 2) Profile exists without config.json and not locked
        profile_dir = self.data_dir / "chrome-profile"
        profile_dir.mkdir(parents=True)
        rep_recover = build_diagnostic_report(
            AuthError("auth failed"),
            config=cfg_default,
            argv=["erniectrl", "balance"],
            elapsed_ms=5,
        )
        self.assertIn("erniectrl auth recover", rep_recover.hint)
        self.assertIn("erniectrl auth login", rep_recover.hint)
        self.assertIn("erniectrl doctor", rep_recover.hint)
        self.assertNotIn("erniectrl auth.", rep_recover.hint)

        # 3) Profile exists and is locked
        (profile_dir / "SingletonLock").write_text("", encoding="utf-8")
        rep_locked = build_diagnostic_report(
            AuthError("auth failed"),
            config=cfg_default,
            argv=["erniectrl", "balance"],
            elapsed_ms=5,
        )
        self.assertIn("Close running Chrome instances locking the profile", rep_locked.hint)
        self.assertIn("erniectrl auth recover", rep_locked.hint)
        self.assertIn("erniectrl auth login", rep_locked.hint)
        self.assertIn("erniectrl doctor", rep_locked.hint)
        self.assertNotIn("erniectrl auth.", rep_locked.hint)


if __name__ == "__main__":
    unittest.main()
