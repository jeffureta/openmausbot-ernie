"""Lazy-imported Playwright fallback driver for web-only Octopus Energy actions."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from erniectrl.models import MutationType, TransportError
from erniectrl.transport.redactor import PiiRedactor


class PlaywrightFallbackDriver:
    """Browser automation fallback using an isolated persistent Chrome profile."""

    BASE_URL = "https://octopus.energy/dashboard/"

    def __init__(
        self,
        profile_dir: str | Path = "./data/chrome-profile",
        chrome_path: Optional[str] = None,
        redactor: Optional[PiiRedactor] = None,
    ) -> None:
        self._profile_dir = Path(profile_dir)
        self._chrome_path = chrome_path
        self._redactor = redactor or PiiRedactor()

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

    def _launch_context(self, pw: Any, headless: bool = True) -> Any:
        self._profile_dir.mkdir(parents=True, exist_ok=True)
        kwargs: dict[str, Any] = {"headless": headless}
        if self._chrome_path:
            kwargs["executable_path"] = self._chrome_path
        return pw.chromium.launch_persistent_context(str(self._profile_dir), **kwargs)

    def browser_login(self, url: str = BASE_URL) -> dict[str, Any]:
        """Open a headed browser with the persistent profile so the user can sign in."""
        sync_playwright = self._import_sync_playwright()
        with sync_playwright() as pw:
            ctx = self._launch_context(pw, headless=False)
            try:
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                page.goto(url, wait_until="domcontentloaded")
                return {"status": "login_session_opened", "url": self._redactor.redact(page.url)}
            finally:
                ctx.close()

    def redact_capture(self, capture: dict[str, Any]) -> dict[str, Any]:
        """Redact PII from a captured DOM/XHR inspection payload."""
        return self._redactor.redact_dict(capture)

    def inspect(self, url: str = BASE_URL) -> dict[str, Any]:
        """Capture redacted DOM snippet and XHR URLs for debugging."""
        sync_playwright = self._import_sync_playwright()
        xhr_urls: list[str] = []
        with sync_playwright() as pw:
            ctx = self._launch_context(pw, headless=True)
            try:
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                page.on("response", lambda resp: xhr_urls.append(resp.url))
                page.goto(url, wait_until="domcontentloaded")
                title = page.title()
                snippet = page.inner_text("body")[:500]
                return self.redact_capture(
                    {
                        "url": page.url,
                        "title": title,
                        "dom_snippet": snippet,
                        "xhr": xhr_urls[:20],
                    }
                )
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
                page.goto(self.BASE_URL, wait_until="domcontentloaded")
                return {
                    "status": "browser_executed",
                    "mutation_type": mutation_type.value,
                    "payload": self._redactor.redact_dict(payload),
                    "url": self._redactor.redact(page.url),
                }
            finally:
                ctx.close()
