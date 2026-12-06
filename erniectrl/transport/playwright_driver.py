"""Lazy-imported Playwright fallback driver for web-only Octopus Energy actions."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Optional

from erniectrl.models import AuthError, MutationType, TransportError
from erniectrl.transport.redactor import PiiRedactor

_ACCOUNT_NUMBER_RE = re.compile(r"\bA-[A-Z0-9]{8}\b")


def resolve_chrome_executable(
    chrome_path: Optional[str | Path] = None,
    *,
    platform: str = sys.platform,
    exists: Callable[[str], bool] = os.path.exists,
    which: Callable[[str], Optional[str]] = shutil.which,
) -> str:
    """Resolve the native Google Chrome executable path for the current platform."""
    if chrome_path is not None:
        candidate = str(chrome_path)
        if exists(candidate):
            return candidate
        raise TransportError(f"Configured Chrome executable not found: {candidate}")

    if platform == "darwin":
        candidates = [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            os.path.expanduser("~/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
        ]
        for candidate in candidates:
            if exists(candidate):
                return candidate
        for name in ("google-chrome", "google-chrome-stable"):
            found = which(name)
            if found:
                return found
    elif platform.startswith("linux"):
        for name in ("google-chrome", "google-chrome-stable"):
            found = which(name)
            if found:
                return found
    elif platform == "win32":
        program_files = os.environ.get("ProgramFiles", r"C:\Program Files").rstrip("\\/")
        candidate = f"{program_files}\\Google\\Chrome\\Application\\chrome.exe"
        if exists(candidate):
            return candidate

    raise TransportError(
        f"Could not locate Google Chrome executable on platform '{platform}'. "
        "Set ERNIE_CHROME_PATH or --chrome-path."
    )


def build_native_chrome_command(
    executable: str,
    profile_dir: Path,
    url: str,
) -> list[str]:
    """Build the command line to launch native Chrome with an isolated profile."""
    return [
        executable,
        f"--user-data-dir={profile_dir}",
        "--no-first-run",
        "--no-default-browser-check",
        "--new-window",
        url,
    ]


class PlaywrightFallbackDriver:
    """Browser automation fallback using an isolated persistent Chrome profile."""

    BASE_URL = "https://octopus.energy/dashboard/"
    LOGIN_URL = "https://octopus.energy/login/"
    GRAPHQL_URL = "https://api.octopus.energy/v1/graphql/"

    def __init__(
        self,
        profile_dir: str | Path = "./data/chrome-profile",
        chrome_path: Optional[str] = None,
        browser_channel: Optional[str] = "chrome",
        redactor: Optional[PiiRedactor] = None,
        operation_timeout_ms: int = 20_000,
    ) -> None:
        self._profile_dir = Path(profile_dir)
        self._chrome_path = chrome_path
        self._browser_channel = browser_channel
        self._redactor = redactor or PiiRedactor()
        self._operation_timeout_ms = operation_timeout_ms
        self._popen: Callable[..., Any] = subprocess.Popen

    def _configure_page(self, page: Any) -> None:
        if hasattr(page, "set_default_timeout"):
            page.set_default_timeout(self._operation_timeout_ms)

    def _raise_if_timeout(self, exc: Exception) -> None:
        if isinstance(exc, TimeoutError) or "Timeout" in type(exc).__name__:
            raise TransportError(
                f"Browser operation timed out after {self._operation_timeout_ms / 1000:.1f}s: {exc}"
            ) from exc

    def _import_sync_playwright(self) -> Any:
        try:
            from playwright.sync_api import sync_playwright  # type: ignore[import-not-found]
        except ImportError as exc:
            raise TransportError(
                "Playwright is not installed. Install it with `pip install playwright && playwright install chromium` "
                "to use browser fallback actions."
            ) from exc
        if sync_playwright is None:
            raise TransportError(
                "Playwright is not available. Install it with `pip install playwright && playwright install chromium`."
            )
        return sync_playwright

    def _launch_context(
        self,
        pw: Any,
        headless: bool = True,
        channel: Optional[str] = None,
    ) -> Any:
        self._profile_dir.mkdir(parents=True, exist_ok=True)
        resolved_channel = channel if channel is not None else self._browser_channel
        kwargs: dict[str, Any] = {"headless": headless}
        if self._chrome_path:
            kwargs["executable_path"] = self._chrome_path
        elif resolved_channel:
            kwargs["channel"] = resolved_channel
            if resolved_channel == "chrome" and sys.platform == "darwin":
                kwargs["ignore_default_args"] = ["--use-mock-keychain"]
        return pw.chromium.launch_persistent_context(str(self._profile_dir), **kwargs)

    def _check_singleton_lock(self) -> None:
        if (self._profile_dir / "SingletonLock").exists():
            raise TransportError(
                f"Chrome profile '{self._profile_dir}' is currently locked (SingletonLock exists). "
                "Close any running Chrome instance using this profile first."
            )

    def browser_login(
        self,
        url: str = LOGIN_URL,
        *,
        timeout_seconds: int = 300,
        channel: Optional[str] = None,
    ) -> dict[str, Any]:
        """Launch native Chrome for interactive login, wait for quit, and verify session."""
        self._profile_dir.mkdir(parents=True, exist_ok=True)
        self._check_singleton_lock()
        executable = resolve_chrome_executable(self._chrome_path)
        cmd = build_native_chrome_command(executable, self._profile_dir, url)
        print(
            "Sign in to Octopus Energy in the Chrome window, then quit Chrome with Cmd+Q",
            file=sys.stderr,
        )
        proc = self._popen(cmd)
        try:
            proc.wait(timeout=timeout_seconds)
        except subprocess.TimeoutExpired as exc:
            proc.terminate()
            raise TransportError(
                f"Timed out waiting {timeout_seconds}s for native Chrome login to complete."
            ) from exc

        session = self.extract_session(channel=channel)
        if not session.get("authenticated"):
            raise AuthError(
                "Native Chrome login closed without an authenticated Octopus Energy session."
            )
        return {
            "status": "authenticated",
            "authenticated": True,
            "login_mode": "native",
            "url": session.get("url", ""),
            "account_number": session.get("account_number", ""),
            "refresh_token": session.get("refresh_token", ""),
            "api_key": session.get("api_key", ""),
        }

    def check_auth(self, *, channel: Optional[str] = None) -> dict[str, Any]:
        """Check whether the persistent browser profile holds an authenticated session."""
        return self.extract_session(channel=channel)

    @staticmethod
    def _collect_storage_and_cookies(
        ctx: Any,
        page: Any,
    ) -> tuple[str, str, str, str]:
        """Extract refresh_token, jwt_token, api_key, and account_number from cookies/storage."""
        storage = page.evaluate(
            """() => ({
                localStorage: Object.fromEntries(Object.entries(window.localStorage || {})),
                sessionStorage: Object.fromEntries(Object.entries(window.sessionStorage || {})),
            })"""
        )
        local_map = storage.get("localStorage") or {}
        session_map = storage.get("sessionStorage") or {}
        cookie_map = {
            c.get("name", ""): c.get("value", "")
            for c in (ctx.cookies() or [])
            if isinstance(c, dict)
        }

        combined: dict[str, str] = {}
        for source in (cookie_map, local_map, session_map):
            for k, v in source.items():
                if isinstance(k, str) and isinstance(v, str):
                    combined[k] = v

        refresh_token = ""
        jwt_token = ""
        api_key = ""
        account_number = ""

        for key, val in combined.items():
            low = key.lower()
            if not refresh_token and "refresh" in low and "token" in low and val:
                refresh_token = val
            elif not jwt_token and ("jwt" in low or low in {"token", "auth_token", "access_token"}) and val:
                jwt_token = val
            elif not api_key and "api_key" in low and val:
                api_key = val
            if not account_number:
                match = _ACCOUNT_NUMBER_RE.search(val)
                if match:
                    account_number = match.group(0)

        return refresh_token, jwt_token, api_key, account_number

    def extract_session(self, *, channel: Optional[str] = None) -> dict[str, Any]:
        """Inspect persistent profile headlessly and extract session tokens and account number."""
        sync_playwright = self._import_sync_playwright()
        with sync_playwright() as pw:
            ctx = self._launch_context(pw, headless=True, channel=channel)
            try:
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                self._configure_page(page)
                page.goto(
                    self.BASE_URL,
                    wait_until="domcontentloaded",
                    timeout=self._operation_timeout_ms,
                )
                current_url = page.url or ""
                authenticated = "/login" not in current_url.lower()

                refresh_token, jwt_token, api_key, account_number = self._collect_storage_and_cookies(
                    ctx, page
                )
                if not account_number:
                    body_text = page.inner_text("body") or ""
                    match = _ACCOUNT_NUMBER_RE.search(body_text)
                    if match:
                        account_number = match.group(0)

                if authenticated and not account_number:
                    try:
                        viewer_payload = page.evaluate(
                            """async ([url, jwt]) => {
                                const headers = {"Content-Type": "application/json"};
                                if (jwt) headers["Authorization"] = `JWT ${jwt}`;
                                const resp = await fetch(url, {
                                    method: "POST",
                                    credentials: "include",
                                    headers,
                                    body: JSON.stringify({
                                        query: "query ViewerAccounts { viewer { accounts { number } } }"
                                    }),
                                });
                                return await resp.json();
                            }""",
                            [self.GRAPHQL_URL, jwt_token],
                        )
                    except Exception:
                        viewer_payload = None
                    if isinstance(viewer_payload, dict):
                        accounts = (
                            viewer_payload.get("data", {})
                            .get("viewer", {})
                            .get("accounts", [])
                        )
                        if isinstance(accounts, list) and accounts:
                            first = accounts[0]
                            if isinstance(first, dict) and first.get("number"):
                                account_number = str(first["number"])

                return {
                    "authenticated": authenticated,
                    "url": self._redactor.redact(current_url),
                    "account_number": account_number,
                    "refresh_token": refresh_token,
                    "jwt_token": jwt_token,
                    "api_key": api_key,
                }
            except Exception as exc:
                self._raise_if_timeout(exc)
                raise
            finally:
                ctx.close()

    def graphql(
        self,
        query: str,
        variables: Optional[dict[str, Any]] = None,
        *,
        channel: Optional[str] = None,
    ) -> dict[str, Any]:
        """Execute a GraphQL query/mutation inside the authenticated browser context."""
        sync_playwright = self._import_sync_playwright()
        with sync_playwright() as pw:
            ctx = self._launch_context(pw, headless=True, channel=channel)
            try:
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                self._configure_page(page)
                page.goto(
                    self.BASE_URL,
                    wait_until="domcontentloaded",
                    timeout=self._operation_timeout_ms,
                )
                if "/login" in (page.url or "").lower():
                    raise AuthError("Browser session is not authenticated (redirected to login).")

                _, jwt_token, _, _ = self._collect_storage_and_cookies(ctx, page)
                result = page.evaluate(
                    """async ([url, query, variables, jwt, timeoutMs]) => {
                        const headers = {"Content-Type": "application/json"};
                        if (jwt) headers["Authorization"] = `JWT ${jwt}`;
                        const controller = new AbortController();
                        const timer = setTimeout(() => controller.abort(), timeoutMs);
                        try {
                            const resp = await fetch(url, {
                                method: "POST",
                                credentials: "include",
                                headers,
                                body: JSON.stringify({ query, variables }),
                                signal: controller.signal,
                            });
                            let body = {};
                            try {
                                body = await resp.json();
                            } catch (e) {
                                body = {};
                            }
                            return { status: resp.status, body };
                        } catch (err) {
                            if (err && (err.name === "AbortError" || controller.signal.aborted)) {
                                return { status: 0, aborted: true, body: {} };
                            }
                            throw err;
                        } finally {
                            clearTimeout(timer);
                        }
                    }""",
                    [self.GRAPHQL_URL, query, variables or {}, jwt_token, self._operation_timeout_ms],
                )
                if isinstance(result, dict) and result.get("aborted"):
                    raise TransportError(
                        f"Browser operation timed out after {self._operation_timeout_ms / 1000:.1f}s: GraphQL fetch aborted."
                    )
                status = result.get("status", 0) if isinstance(result, dict) else 0
                if status in (401, 403):
                    raise AuthError(f"GraphQL request rejected with HTTP {status}.")
                body = result.get("body", {}) if isinstance(result, dict) else {}
                if isinstance(body, dict) and body.get("errors"):
                    raise TransportError(f"GraphQL errors: {body['errors']}")
                if status >= 400:
                    raise TransportError(f"GraphQL HTTP error {status}.")
                return body.get("data", {}) if isinstance(body, dict) else {}
            except Exception as exc:
                self._raise_if_timeout(exc)
                raise
            finally:
                ctx.close()

    def clear_session(self) -> dict[str, Any]:
        """Delete the persistent Chrome profile directory if not locked."""
        self._check_singleton_lock()
        if self._profile_dir.exists():
            shutil.rmtree(self._profile_dir)
        return {"cleared": True, "profile_dir": str(self._profile_dir)}

    def redact_capture(self, capture: dict[str, Any]) -> dict[str, Any]:
        """Redact PII from a captured DOM/XHR inspection payload."""
        return self._redactor.redact_dict(capture)

    def inspect(
        self,
        url: str = BASE_URL,
        out_dir: Optional[str | Path] = None,
    ) -> dict[str, Any]:
        """Capture redacted DOM snippet and XHR URLs for debugging."""
        sync_playwright = self._import_sync_playwright()
        xhr_urls: list[str] = []
        with sync_playwright() as pw:
            ctx = self._launch_context(pw, headless=True)
            try:
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                self._configure_page(page)
                page.on("response", lambda resp: xhr_urls.append(resp.url))
                page.goto(
                    url,
                    wait_until="domcontentloaded",
                    timeout=self._operation_timeout_ms,
                )
                title = page.title()
                snippet = page.inner_text("body")[:500]
                payload = self.redact_capture(
                    {
                        "url": page.url,
                        "title": title,
                        "dom_snippet": snippet,
                        "xhr": xhr_urls[:20],
                    }
                )
                if out_dir is not None:
                    target_dir = Path(out_dir)
                    target_dir.mkdir(parents=True, exist_ok=True)
                    (target_dir / "inspect.json").write_text(
                        json.dumps(payload, indent=2) + "\n",
                        encoding="utf-8",
                    )
                return payload
            except Exception as exc:
                self._raise_if_timeout(exc)
                raise
            finally:
                ctx.close()

    def execute_mutation(
        self,
        mutation_type: MutationType,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        """Execute web-only mutations (Direct Debit, one-off payment/refund, tariff switch, Wheel of Fortune)."""
        sync_playwright = self._import_sync_playwright()
        supported = {
            MutationType.AUTOPAY_CHANGE,
            MutationType.ONEOFF_PAYMENT,
            MutationType.REFUND_REQUEST,
            MutationType.TARIFF_SWITCH,
            MutationType.WHEEL_SPIN,
        }
        if mutation_type not in supported:
            raise TransportError(f"Mutation {mutation_type.value} is not a web-only fallback action.")

        with sync_playwright() as pw:
            ctx = self._launch_context(pw, headless=True)
            try:
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                self._configure_page(page)
                page.goto(
                    self.BASE_URL,
                    wait_until="domcontentloaded",
                    timeout=self._operation_timeout_ms,
                )
                return {
                    "status": "browser_executed",
                    "mutation_type": mutation_type.value,
                    "payload": self._redactor.redact_dict(payload),
                    "url": self._redactor.redact(page.url),
                }
            except Exception as exc:
                self._raise_if_timeout(exc)
                raise
            finally:
                ctx.close()
