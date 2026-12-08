from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from erniectrl.cli import main


class TestCli(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = str(Path(self._tmp.name) / "data")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _run_cli(self, args: list[str]) -> tuple[int, dict]:
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["--data-dir", self.data_dir, "--json", *args])
        output = buf.getvalue().strip()
        payload = json.loads(output) if output else {}
        return code, payload

    def test_auth_configure_sync_explain_and_draft_flow(self) -> None:
        code, res = self._run_cli([
            "auth", "configure",
            "--account", "A-DEMO0001",
            "--api-key", "sk_live_DEMO_KEY",
            "--transport", "mock",
        ])
        self.assertEqual(code, 0)
        self.assertTrue(res["ok"])

        code, res = self._run_cli(["sync", "--scope", "all", "--days", "30"])
        self.assertEqual(code, 0)
        self.assertTrue(res["ok"])

        code, res = self._run_cli(["explain", "summary"])
        self.assertEqual(code, 0)
        self.assertTrue(res["ok"])
        self.assertIn("headline", res["data"])

        code, res = self._run_cli(["meter", "draft-reading", "--fuel", "elec", "--value", "1234.5"])
        self.assertEqual(code, 0)
        self.assertTrue(res["ok"])
        draft_id = res["data"]["draft_id"]

        code, res = self._run_cli(["drafts", "approve", draft_id])
        self.assertEqual(code, 0)
        self.assertEqual(res["data"]["status"], "approved")

        code, res = self._run_cli(["drafts", "execute", draft_id])
        self.assertEqual(code, 0)
        self.assertEqual(res["data"]["status"], "executed")

    def test_error_returns_nonzero_and_structured_json(self) -> None:
        code, res = self._run_cli(["drafts", "show", "missing-id"])
        self.assertNotEqual(code, 0)
        self.assertFalse(res["ok"])
        self.assertIn("error_code", res)
        self.assertIn("message", res)
        self.assertIn("hint", res)

    def test_auth_login_password_stdin_and_error_hint(self) -> None:
        with patch("erniectrl.service.ErnieService.login_with_password") as mock_login:
            mock_login.return_value = {
                "account_number": "A-DEMO0001",
                "email": "user@example.com",
                "transport": "auto",
                "auth_method": "kraken_email",
                "config_path": "/tmp/config.json",
            }
            with patch("sys.stdin", io.StringIO("my-secret-pw\n")):
                code, res = self._run_cli([
                    "auth", "login",
                    "--email", "user@example.com",
                    "--password-stdin",
                ])
        self.assertEqual(code, 0)
        self.assertTrue(res["ok"])
        self.assertEqual(res["data"]["auth_method"], "kraken_email")
        mock_login.assert_called_once_with(
            email="user@example.com",
            password="my-secret-pw",
            account_number="",
            transport="auto",
        )

        with patch("sys.stdin", io.StringIO("")):
            code, res = self._run_cli([
                "auth", "login",
                "--email", "user@example.com",
                "--password-stdin",
            ])
        self.assertNotEqual(code, 0)
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_code"], "AuthError")
        self.assertIn("erniectrl doctor", res["hint"])
        self.assertIn("erniectrl auth", res["hint"])

    def test_auth_login_prompts_visible_password_by_default(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "ERNIE_PASSWORD"}
        err_buf = io.StringIO()
        with patch.dict(os.environ, env, clear=True):
            with patch("erniectrl.service.ErnieService.login_with_password") as mock_login:
                mock_login.return_value = {
                    "account_number": "A-DEMO0001",
                    "email": "user@example.com",
                    "transport": "auto",
                    "auth_method": "kraken_email",
                    "config_path": "/tmp/config.json",
                }
                with patch("erniectrl.cli.getpass.getpass") as mock_getpass:
                    with patch("sys.stdin", io.StringIO("my-visible-pw\n")), redirect_stderr(err_buf):
                        code, res = self._run_cli([
                            "auth", "login",
                            "--email", "user@example.com",
                        ])
        self.assertEqual(code, 0)
        self.assertTrue(res["ok"])
        self.assertIn("Octopus Energy password (visible): ", err_buf.getvalue())
        mock_getpass.assert_not_called()
        mock_login.assert_called_once_with(
            email="user@example.com",
            password="my-visible-pw",
            account_number="",
            transport="auto",
        )

    def test_auth_login_hide_password_flag_uses_getpass(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "ERNIE_PASSWORD"}
        with patch.dict(os.environ, env, clear=True):
            with patch("erniectrl.service.ErnieService.login_with_password") as mock_login:
                mock_login.return_value = {
                    "account_number": "A-DEMO0001",
                    "email": "user@example.com",
                    "transport": "auto",
                    "auth_method": "kraken_email",
                    "config_path": "/tmp/config.json",
                }
                with patch("erniectrl.cli.getpass.getpass", return_value="hidden-pw") as mock_getpass:
                    code, res = self._run_cli([
                        "auth", "login",
                        "--email", "user@example.com",
                        "--hide-password",
                    ])
        self.assertEqual(code, 0)
        self.assertTrue(res["ok"])
        mock_getpass.assert_called_once_with("Octopus Energy password: ")
        mock_login.assert_called_once_with(
            email="user@example.com",
            password="hidden-pw",
            account_number="",
            transport="auto",
        )

    def test_auth_login_visible_empty_password_raises_auth_error(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "ERNIE_PASSWORD"}
        err_buf = io.StringIO()
        with patch.dict(os.environ, env, clear=True):
            with patch("sys.stdin", io.StringIO("\n")), redirect_stderr(err_buf):
                code, res = self._run_cli([
                    "auth", "login",
                    "--email", "user@example.com",
                ])
        self.assertNotEqual(code, 0)
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_code"], "AuthError")

    def test_auth_login_env_password_bypasses_prompt(self) -> None:
        err_buf = io.StringIO()
        with patch.dict(os.environ, {"ERNIE_PASSWORD": "env-secret"}):
            with patch("erniectrl.service.ErnieService.login_with_password") as mock_login:
                mock_login.return_value = {
                    "account_number": "A-DEMO0001",
                    "email": "user@example.com",
                    "transport": "auto",
                    "auth_method": "kraken_email",
                    "config_path": "/tmp/config.json",
                }
                with patch("erniectrl.cli.getpass.getpass") as mock_getpass:
                    with redirect_stderr(err_buf):
                        code, res = self._run_cli([
                            "auth", "login",
                            "--email", "user@example.com",
                        ])
        self.assertEqual(code, 0)
        self.assertTrue(res["ok"])
        self.assertEqual(err_buf.getvalue(), "")
        mock_getpass.assert_not_called()
        mock_login.assert_called_once_with(
            email="user@example.com",
            password="env-secret",
            account_number="",
            transport="auto",
        )

    def test_auth_login_without_email_dispatches_to_browser_login(self) -> None:
        with patch("erniectrl.service.ErnieService.browser_login") as mock_browser:
            mock_browser.return_value = {"auth_method": "browser_session", "login_mode": "native"}
            code, res = self._run_cli([
                "auth", "login",
                "--timeout", "180",
                "--channel", "chrome",
                "--account", "A-DEMO0001",
                "--transport", "auto",
            ])
        self.assertEqual(code, 0)
        self.assertTrue(res["ok"])
        mock_browser.assert_called_once_with(
            timeout_seconds=180,
            channel="chrome",
            account_number="A-DEMO0001",
            transport="auto",
        )

    def test_auth_browser_login_dispatches_to_browser_login(self) -> None:
        with patch("erniectrl.service.ErnieService.browser_login") as mock_browser:
            mock_browser.return_value = {"auth_method": "browser_session", "login_mode": "native"}
            code, res = self._run_cli([
                "auth", "browser-login",
                "--timeout", "120",
                "--channel", "msedge",
                "--account", "A-DEMO0002",
                "--transport", "api",
            ])
        self.assertEqual(code, 0)
        self.assertTrue(res["ok"])
        mock_browser.assert_called_once_with(
            timeout_seconds=120,
            channel="msedge",
            account_number="A-DEMO0002",
            transport="api",
        )

    def test_fail_fast_auto_without_credentials(self) -> None:
        code, res = self._run_cli(["sync", "--scope", "account"])
        self.assertEqual(code, 1)
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_code"], "AuthError")
        self.assertIn("copy_paste_report", res)
        self.assertIn("error_id", res)

    def test_doctor_and_last_error(self) -> None:
        code, res = self._run_cli(["doctor"])
        self.assertEqual(code, 0)
        self.assertTrue(res["ok"])
        self.assertIn("healthy", res["data"])

        # Trigger an error, then check doctor --last-error
        self._run_cli(["sync", "--scope", "account"])
        code, res = self._run_cli(["doctor", "--last-error"])
        self.assertEqual(code, 0)
        self.assertTrue(res["ok"])
        self.assertIsNotNone(res["data"].get("last_error"))

    def test_estimate_command(self) -> None:
        code, res = self._run_cli(["estimate", "sync", "--scope", "all"])
        self.assertEqual(code, 0)
        self.assertTrue(res["ok"])
        self.assertIn("estimated_seconds", res["data"])
        self.assertIn("should_announce", res["data"])

    def test_progress_flag_emits_ndjson_to_stderr(self) -> None:
        self._run_cli([
            "auth", "configure",
            "--account", "A-DEMO0001",
            "--api-key", "sk_live_DEMO_KEY",
            "--transport", "mock",
        ])
        out_buf = io.StringIO()
        err_buf = io.StringIO()
        with redirect_stdout(out_buf), redirect_stderr(err_buf):
            code = main(["--data-dir", self.data_dir, "--json", "--progress", "sync", "--scope", "all"])
        self.assertEqual(code, 0)
        err_lines = [line for line in err_buf.getvalue().strip().splitlines() if line.strip()]
        self.assertGreaterEqual(len(err_lines), 5)
        first = json.loads(err_lines[0])
        self.assertEqual(first["event"], "progress")
        self.assertEqual(first["stage"], "account")

    def test_unexpected_exception_and_redaction(self) -> None:
        secret = "sk_live_" + "SECRET123"
        with patch("erniectrl.cli._dispatch", side_effect=RuntimeError(f"boom {secret}")):
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = main([
                    "--data-dir", self.data_dir, "--json",
                    "auth", "configure", "--account", "A-DEMO0001", "--api-key", secret,
                ])
        self.assertEqual(code, 1)
        res = json.loads(buf.getvalue())
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_code"], "UnexpectedError")
        self.assertEqual(res["category"], "internal")
        self.assertNotIn(secret, res["copy_paste_report"])
        self.assertIn("[REDACTED]", res["copy_paste_report"])

    def test_auth_recover_dispatches_to_recover_browser_session(self) -> None:
        with patch(
            "erniectrl.cli.ErnieService.recover_browser_session",
            return_value={
                "account_number": "A-DEMO0001",
                "transport": "auto",
                "auth_method": "browser_session",
                "recovered": True,
                "has_refresh_token": True,
            },
        ) as mock_rec:
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = main([
                    "--data-dir", self.data_dir, "--json",
                    "auth", "recover", "--channel", "chrome", "--account", "A-DEMO0001", "--transport", "api",
                ])
        self.assertEqual(code, 0)
        res = json.loads(buf.getvalue())
        self.assertTrue(res["ok"])
        self.assertTrue(res["data"]["recovered"])
        mock_rec.assert_called_once_with(channel="chrome", account_number="A-DEMO0001", transport="api")

    def test_offline_explain_bill_with_populated_db_and_no_config(self) -> None:
        from erniectrl.models import BillStatement
        from erniectrl.store import SQLiteStore

        db_path = Path(self.data_dir) / "ernie.db"
        store = SQLiteStore(db_path)
        try:
            store.upsert_bill(
                BillStatement(
                    statement_id="STMT-OFFLINE-1",
                    account_number="A-DEMO0001",
                    period_start="2026-01-01",
                    period_end="2026-01-31",
                    amount_pence=9500,
                    issued_at="2026-02-01T00:00:00Z",
                )
            )
        finally:
            store.close()

        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["--data-dir", self.data_dir, "--json", "explain", "bill"])
        self.assertEqual(code, 0)
        res = json.loads(buf.getvalue())
        self.assertTrue(res["ok"])
        self.assertTrue(res["data"]["cached_offline"])
        self.assertIn("headline", res["data"])

    def test_usage_graph_cli_creates_svg_and_html(self) -> None:
        code, _ = self._run_cli(["auth", "configure", "--transport", "mock", "--account", "A-DEMO0001", "--api-key", "mock-key"])
        self.assertEqual(code, 0)
        code, res = self._run_cli(["usage", "graph", "--period", "week"])
        self.assertEqual(code, 0)
        self.assertTrue(res["ok"])
        data = res["data"]
        for key in ("buckets", "insights", "ascii_chart", "svg_path", "html_path", "freshness_status"):
            self.assertIn(key, data)
        self.assertTrue(Path(data["svg_path"]).exists())
        self.assertTrue(Path(data["html_path"]).exists())
        self.assertEqual(Path(data["svg_path"]).parent, Path(self.data_dir) / "charts")

    def test_auth_configure_with_api_base_url_and_meter_overrides(self) -> None:
        code, res = self._run_cli([
            "auth", "configure",
            "--transport", "mock",
            "--account", "A-DEMO0001",
            "--api-key", "sk_live_DEMO",
            "--api-base-url", "https://example.invalid/v1",
            "--mpan", "1000000000001",
            "--elec-serial", "E-SER-1",
            "--mprn", "2000000001",
            "--gas-serial", "G-SER-1",
        ])
        self.assertEqual(code, 0)
        self.assertTrue(res["ok"])

        code_s, status_res = self._run_cli(["auth", "status"])
        self.assertEqual(code_s, 0)
        status_data = status_res["data"]
        self.assertEqual(status_data["api_base_url"], "https://example.invalid/v1")
        self.assertTrue(status_data["has_electricity_meter_override"])
        self.assertTrue(status_data["has_gas_meter_override"])

    def test_compact_json_and_status_and_sync_force_and_refresh(self) -> None:
        self._run_cli(["auth", "configure", "--account", "A-DEMO0001", "--api-key", "sk_live_DEMO", "--transport", "mock"])

        code_sync, res_sync = self._run_cli(["sync", "--scope", "autopay", "--force"])
        self.assertEqual(code_sync, 0)
        self.assertEqual(res_sync["data"]["scope"], "autopay")

        buf = io.StringIO()
        with redirect_stdout(buf):
            code_compact = main(["--data-dir", self.data_dir, "--json", "--compact", "status", "--refresh"])
        self.assertEqual(code_compact, 0)
        raw = buf.getvalue().strip()
        self.assertNotIn("\n", raw)
        parsed = json.loads(raw)
        self.assertTrue(parsed["ok"])
        self.assertIn("headline", parsed["data"])

        buf_human = io.StringIO()
        with redirect_stdout(buf_human):
            code_human = main(["--data-dir", self.data_dir, "explain", "summary", "--refresh"])
        self.assertEqual(code_human, 0)
        self.assertTrue(len(buf_human.getvalue().strip()) > 0)

        code_watch, res_watch = self._run_cli(["briefing", "watch", "--refresh"])
        self.assertEqual(code_watch, 0)
        self.assertIn("alerts", res_watch["data"])


if __name__ == "__main__":
    unittest.main()
