import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from erniectrl.models import AuthError, TransportError
from erniectrl.transport.playwright_driver import (
    PlaywrightFallbackDriver,
    build_native_chrome_command,
    resolve_chrome_executable,
)


class _FakeSyncPlaywrightCM:
    def __init__(self, pw):
        self._pw = pw

    def __enter__(self):
        return self._pw

    def __exit__(self, exc_type, exc, tb):
        return False


class TestResolveChromeExecutable(unittest.TestCase):
    def test_explicit_chrome_path_exists(self):
        exe = resolve_chrome_executable(
            "/opt/custom/chrome",
            exists=lambda p: p == "/opt/custom/chrome",
            which=lambda _: None,
        )
        self.assertEqual(exe, "/opt/custom/chrome")

    def test_explicit_chrome_path_missing_raises(self):
        with self.assertRaises(TransportError):
            resolve_chrome_executable(
                "/opt/custom/missing-chrome",
                exists=lambda _: False,
                which=lambda _: None,
            )

    def test_darwin_finds_system_chrome(self):
        system_chrome = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
        exe = resolve_chrome_executable(
            platform="darwin",
            exists=lambda p: p == system_chrome,
            which=lambda _: None,
        )
        self.assertEqual(exe, system_chrome)

    def test_linux_finds_via_which(self):
        exe = resolve_chrome_executable(
            platform="linux",
            exists=lambda _: False,
            which=lambda name: "/usr/bin/google-chrome-stable" if name == "google-chrome-stable" else None,
        )
        self.assertEqual(exe, "/usr/bin/google-chrome-stable")

    def test_win32_finds_program_files_chrome(self):
        with patch.dict(os.environ, {"ProgramFiles": "C:\\Program Files"}, clear=False):
            expected = "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe"
            exe = resolve_chrome_executable(
                platform="win32",
                exists=lambda p: p == expected,
                which=lambda _: None,
            )
            self.assertEqual(exe, expected)

    def test_not_found_raises_transport_error(self):
        with self.assertRaises(TransportError):
            resolve_chrome_executable(
                platform="linux",
                exists=lambda _: False,
                which=lambda _: None,
            )


class TestBuildNativeChromeCommand(unittest.TestCase):
    def test_command_shape(self):
        cmd = build_native_chrome_command(
            "/usr/bin/google-chrome",
            Path("/tmp/ernie-profile"),
            "https://octopus.energy/login/",
        )
        self.assertEqual(
            cmd,
            [
                "/usr/bin/google-chrome",
                "--user-data-dir=/tmp/ernie-profile",
                "--no-first-run",
                "--no-default-browser-check",
                "--new-window",
                "https://octopus.energy/login/",
            ],
        )


class TestPlaywrightFallbackDriver(unittest.TestCase):
    def test_constants(self):
        self.assertEqual(PlaywrightFallbackDriver.BASE_URL, "https://octopus.energy/dashboard/")
        self.assertEqual(PlaywrightFallbackDriver.LOGIN_URL, "https://octopus.energy/login/")
        self.assertEqual(PlaywrightFallbackDriver.GRAPHQL_URL, "https://api.octopus.energy/v1/graphql/")

    def test_launch_context_darwin_chrome_ignores_mock_keychain(self):
        with tempfile.TemporaryDirectory() as tmp:
            driver = PlaywrightFallbackDriver(profile_dir=Path(tmp) / "profile", browser_channel="chrome")
            pw = MagicMock()
            with patch("erniectrl.transport.playwright_driver.sys.platform", "darwin"):
                driver._launch_context(pw, headless=True)
            pw.chromium.launch_persistent_context.assert_called_once()
            _, kwargs = pw.chromium.launch_persistent_context.call_args
            self.assertEqual(kwargs["headless"], True)
            self.assertEqual(kwargs["channel"], "chrome")
            self.assertEqual(kwargs["ignore_default_args"], ["--use-mock-keychain"])

    def test_launch_context_explicit_chrome_path_overrides_channel(self):
        with tempfile.TemporaryDirectory() as tmp:
            driver = PlaywrightFallbackDriver(
                profile_dir=Path(tmp) / "profile",
                chrome_path="/opt/chrome/chrome",
                browser_channel="chrome",
            )
            pw = MagicMock()
            driver._launch_context(pw, headless=False)
            _, kwargs = pw.chromium.launch_persistent_context.call_args
            self.assertEqual(kwargs["executable_path"], "/opt/chrome/chrome")
            self.assertNotIn("channel", kwargs)

    def test_browser_login_rejects_singleton_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            profile_dir = Path(tmp) / "profile"
            profile_dir.mkdir(parents=True)
            (profile_dir / "SingletonLock").write_text("locked", encoding="utf-8")
            driver = PlaywrightFallbackDriver(profile_dir=profile_dir)
            with self.assertRaises(TransportError):
                driver.browser_login()

    def test_browser_login_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            profile_dir = Path(tmp) / "profile"
            driver = PlaywrightFallbackDriver(profile_dir=profile_dir, chrome_path="/opt/chrome/chrome")
            proc = MagicMock()
            proc.wait.return_value = 0
            driver._popen = MagicMock(return_value=proc)

            stderr_buf = io.StringIO()
            with (
                patch("erniectrl.transport.playwright_driver.resolve_chrome_executable", return_value="/opt/chrome/chrome"),
                patch("erniectrl.transport.playwright_driver.sys.stderr", stderr_buf),
                patch.object(
                    driver,
                    "extract_session",
                    return_value={
                        "authenticated": True,
                        "url": "https://octopus.energy/dashboard/",
                        "account_number": "A-DEMO0001",
                        "refresh_token": "rt_demo",
                        "api_key": "sk_live_DEMO123",
                    },
                ),
            ):
                result = driver.browser_login(timeout_seconds=120)

            self.assertIn("Sign in to Octopus Energy in the Chrome window, then quit Chrome with Cmd+Q", stderr_buf.getvalue())
            proc.wait.assert_called_once_with(timeout=120)
            self.assertEqual(result["status"], "authenticated")
            self.assertTrue(result["authenticated"])
            self.assertEqual(result["login_mode"], "native")
            self.assertEqual(result["account_number"], "A-DEMO0001")
            self.assertEqual(result["refresh_token"], "rt_demo")
            self.assertEqual(result["api_key"], "sk_live_DEMO123")

    def test_browser_login_timeout_terminates_process(self):
        with tempfile.TemporaryDirectory() as tmp:
            driver = PlaywrightFallbackDriver(profile_dir=Path(tmp) / "profile", chrome_path="/opt/chrome/chrome")
            proc = MagicMock()
            proc.wait.side_effect = subprocess.TimeoutExpired(cmd=["chrome"], timeout=5)
            driver._popen = MagicMock(return_value=proc)

            with (
                patch("erniectrl.transport.playwright_driver.resolve_chrome_executable", return_value="/opt/chrome/chrome"),
                patch("erniectrl.transport.playwright_driver.sys.stderr", io.StringIO()),
            ):
                with self.assertRaises(TransportError):
                    driver.browser_login(timeout_seconds=5)
            proc.terminate.assert_called_once()

    def test_browser_login_unauthenticated_raises_auth_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            driver = PlaywrightFallbackDriver(profile_dir=Path(tmp) / "profile", chrome_path="/opt/chrome/chrome")
            proc = MagicMock()
            proc.wait.return_value = 0
            driver._popen = MagicMock(return_value=proc)

            with (
                patch("erniectrl.transport.playwright_driver.resolve_chrome_executable", return_value="/opt/chrome/chrome"),
                patch("erniectrl.transport.playwright_driver.sys.stderr", io.StringIO()),
                patch.object(
                    driver,
                    "extract_session",
                    return_value={"authenticated": False, "url": "https://octopus.energy/login/"},
                ),
            ):
                with self.assertRaises(AuthError):
                    driver.browser_login()

    def test_extract_session_and_viewer_accounts_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            driver = PlaywrightFallbackDriver(profile_dir=Path(tmp) / "profile")
            page = MagicMock()
            page.url = "https://octopus.energy/dashboard/"
            page.inner_text.return_value = "Welcome back"
            # First evaluate: storage dump; Second evaluate: ViewerAccounts GraphQL fetch
            page.evaluate.side_effect = [
                {
                    "localStorage": {"refresh_token": "rt_demo_123"},
                    "sessionStorage": {"jwt_token": "jwt_demo_456"},
                },
                {"data": {"viewer": {"accounts": [{"number": "A-DEMO0002"}]}}},
            ]
            ctx = MagicMock()
            ctx.pages = [page]
            ctx.cookies.return_value = [{"name": "api_key", "value": "sk_live_DEMO999"}]

            pw = MagicMock()
            pw.chromium.launch_persistent_context.return_value = ctx

            with patch.object(driver, "_import_sync_playwright", return_value=lambda: _FakeSyncPlaywrightCM(pw)):
                session = driver.extract_session()

            self.assertTrue(session["authenticated"])
            self.assertEqual(session["refresh_token"], "rt_demo_123")
            self.assertEqual(session["jwt_token"], "jwt_demo_456")
            self.assertEqual(session["api_key"], "sk_live_DEMO999")
            self.assertEqual(session["account_number"], "A-DEMO0002")

    def test_graphql_success_and_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            driver = PlaywrightFallbackDriver(profile_dir=Path(tmp) / "profile")
            page = MagicMock()
            page.url = "https://octopus.energy/dashboard/"
            page.evaluate.side_effect = [
                {"localStorage": {}, "sessionStorage": {}},
                {"status": 200, "body": {"data": {"viewer": {"accounts": []}}}},
            ]
            ctx = MagicMock()
            ctx.pages = [page]
            ctx.cookies.return_value = []
            pw = MagicMock()
            pw.chromium.launch_persistent_context.return_value = ctx

            with patch.object(driver, "_import_sync_playwright", return_value=lambda: _FakeSyncPlaywrightCM(pw)):
                res = driver.graphql("query { viewer { accounts { number } } }")
            self.assertEqual(res, {"viewer": {"accounts": []}})

            # 401 -> AuthError
            page.evaluate.side_effect = [
                {"localStorage": {}, "sessionStorage": {}},
                {"status": 401, "body": {}},
            ]
            with patch.object(driver, "_import_sync_playwright", return_value=lambda: _FakeSyncPlaywrightCM(pw)):
                with self.assertRaises(AuthError):
                    driver.graphql("query { viewer { id } }")

            # GraphQL errors -> TransportError
            page.evaluate.side_effect = [
                {"localStorage": {}, "sessionStorage": {}},
                {"status": 200, "body": {"errors": [{"message": "bad query"}]}},
            ]
            with patch.object(driver, "_import_sync_playwright", return_value=lambda: _FakeSyncPlaywrightCM(pw)):
                with self.assertRaises(TransportError):
                    driver.graphql("query { bad }")

    def test_clear_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            profile_dir = Path(tmp) / "profile"
            profile_dir.mkdir(parents=True)
            (profile_dir / "Cookies").write_text("data", encoding="utf-8")
            driver = PlaywrightFallbackDriver(profile_dir=profile_dir)
            res = driver.clear_session()
            self.assertEqual(res, {"cleared": True, "profile_dir": str(profile_dir)})
            self.assertFalse(profile_dir.exists())

    def test_clear_session_rejects_singleton_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            profile_dir = Path(tmp) / "profile"
            profile_dir.mkdir(parents=True)
            (profile_dir / "SingletonLock").write_text("locked", encoding="utf-8")
            driver = PlaywrightFallbackDriver(profile_dir=profile_dir)
            with self.assertRaises(TransportError):
                driver.clear_session()

    def test_inspect_with_out_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "inspect-out"
            driver = PlaywrightFallbackDriver(profile_dir=Path(tmp) / "profile")
            page = MagicMock()
            page.url = "https://octopus.energy/dashboard/"
            page.title.return_value = "Octopus Dashboard"
            page.inner_text.return_value = "Hello dashboard"
            ctx = MagicMock()
            ctx.pages = [page]
            pw = MagicMock()
            pw.chromium.launch_persistent_context.return_value = ctx

            with patch.object(driver, "_import_sync_playwright", return_value=lambda: _FakeSyncPlaywrightCM(pw)):
                res = driver.inspect(out_dir=out_dir)

            self.assertEqual(res["title"], "Octopus Dashboard")
            self.assertTrue(out_dir.exists())

    def test_operation_timeout_configured_on_page_and_goto(self):
        with tempfile.TemporaryDirectory() as tmp:
            driver = PlaywrightFallbackDriver(
                profile_dir=Path(tmp) / "profile",
                operation_timeout_ms=5_000,
            )
            page = MagicMock()
            page.url = "https://octopus.energy/dashboard/"
            page.inner_text.return_value = "Welcome back"
            page.evaluate.side_effect = [
                {"localStorage": {}, "sessionStorage": {}},
                {"data": {"viewer": {"accounts": [{"number": "A-DEMO0002"}]}}},
                {"localStorage": {}, "sessionStorage": {}},
                {"status": 200, "body": {"data": {"ok": True}}},
            ]
            ctx = MagicMock()
            ctx.pages = [page]
            ctx.cookies.return_value = []
            pw = MagicMock()
            pw.chromium.launch_persistent_context.return_value = ctx

            with patch.object(driver, "_import_sync_playwright", return_value=lambda: _FakeSyncPlaywrightCM(pw)):
                driver.extract_session()
                driver.graphql("query { ok }")
                driver.inspect()
                from erniectrl.models import MutationType
                driver.execute_mutation(MutationType.WHEEL_SPIN, {"spin": True})

            self.assertEqual(page.set_default_timeout.call_count, 4)
            page.set_default_timeout.assert_called_with(5_000)
            for call in page.goto.call_args_list:
                self.assertEqual(call.kwargs.get("timeout"), 5_000)

            # Verify graphql passes timeoutMs to page.evaluate
            gql_eval_call = page.evaluate.call_args_list[3]
            self.assertEqual(gql_eval_call.args[1][4], 5_000)

    def test_graphql_aborted_fetch_raises_clean_transport_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            driver = PlaywrightFallbackDriver(
                profile_dir=Path(tmp) / "profile",
                operation_timeout_ms=3_000,
            )
            page = MagicMock()
            page.url = "https://octopus.energy/dashboard/"
            page.evaluate.side_effect = [
                {"localStorage": {}, "sessionStorage": {}},
                {"status": 0, "aborted": True, "body": {}},
            ]
            ctx = MagicMock()
            ctx.pages = [page]
            ctx.cookies.return_value = []
            pw = MagicMock()
            pw.chromium.launch_persistent_context.return_value = ctx

            with patch.object(driver, "_import_sync_playwright", return_value=lambda: _FakeSyncPlaywrightCM(pw)):
                with self.assertRaises(TransportError) as cm:
                    driver.graphql("query { viewer { id } }")
            self.assertIn("timed out after 3.0s", str(cm.exception))

    def test_playwright_timeout_error_reraised_as_transport_error(self):
        class PlaywrightTimeoutError(Exception):
            pass

        with tempfile.TemporaryDirectory() as tmp:
            driver = PlaywrightFallbackDriver(
                profile_dir=Path(tmp) / "profile",
                operation_timeout_ms=4_500,
            )
            page = MagicMock()
            page.goto.side_effect = PlaywrightTimeoutError("Navigation timeout")
            ctx = MagicMock()
            ctx.pages = [page]
            pw = MagicMock()
            pw.chromium.launch_persistent_context.return_value = ctx

            with patch.object(driver, "_import_sync_playwright", return_value=lambda: _FakeSyncPlaywrightCM(pw)):
                with self.assertRaises(TransportError) as cm:
                    driver.inspect()
            self.assertIn("Browser operation timed out after 4.5s", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
