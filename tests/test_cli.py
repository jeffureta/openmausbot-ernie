from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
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
        self.assertIn("erniectrl auth login --email <email>", res["hint"])


if __name__ == "__main__":
    unittest.main()
