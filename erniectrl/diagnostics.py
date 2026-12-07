"""Structured diagnostics, PII-redacted error reporting, and local doctor checks."""

from __future__ import annotations

import json
import os
import secrets
import sqlite3
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

from erniectrl.config import ErnieConfig
from erniectrl.models import (
    AuthError,
    GuardrailError,
    NotFoundError,
    TransportError,
    ValidationError,
)
from erniectrl.transport.redactor import PiiRedactor

_REDACTOR = PiiRedactor()
_SECRET_FLAGS = {"--api-key", "--password", "--token", "--refresh-token"}

_CATEGORY_HINTS: dict[str, str] = {
    "auth": "Run `erniectrl auth login` (or `erniectrl auth configure --account <num> --api-key <key>`) and verify with `erniectrl doctor`.",
    "timeout": "The request timed out. Retry shortly or check network/browser responsiveness.",
    "transport": "Check network connectivity or switch transport mode (`--transport api|browser`).",
    "validation": "Check the command arguments and input values, then retry.",
    "guardrail": "Review and approve the pending draft before executing this mutation.",
    "not_found": "Verify the requested resource ID or account number exists.",
    "internal": "Re-run with `--debug` or share the copy-paste diagnostic report.",
}


@dataclass
class DiagnosticReport:
    """Structured, PII-redacted diagnostic report for a failed command."""

    error_id: str
    timestamp: str
    error_code: str
    category: str
    command: str
    elapsed_ms: int
    message: str
    root_cause: str
    hint: str
    context: dict[str, Any]
    copy_paste_report: str


def redact_argv(argv: Sequence[str]) -> str:
    """Redact secret flag values and PII from a CLI argument sequence."""
    out: list[str] = []
    skip_next = False
    for arg in argv:
        if skip_next:
            out.append("[REDACTED]")
            skip_next = False
            continue
        if arg in _SECRET_FLAGS:
            out.append(arg)
            skip_next = True
            continue
        matched_eq = False
        for flag in _SECRET_FLAGS:
            prefix = f"{flag}="
            if arg.startswith(prefix):
                out.append(f"{prefix}[REDACTED]")
                matched_eq = True
                break
        if not matched_eq:
            out.append(arg)
    return _REDACTOR.redact(" ".join(out))


def _auth_method(config: ErnieConfig) -> str:
    if config.api_key:
        return "api_key"
    if config.refresh_token:
        return "refresh_token"
    if config.email and config.password:
        return "password"
    if config.browser_session:
        return "browser_session"
    return "none"


def _classify_exception(exc: Exception) -> tuple[str, str]:
    if isinstance(exc, AuthError):
        return "AuthError", "auth"
    if isinstance(exc, TimeoutError):
        return "TimeoutError", "timeout"
    if isinstance(exc, TransportError):
        msg_lower = str(exc).lower()
        if "timed out" in msg_lower or "timeout" in msg_lower:
            return "TransportError", "timeout"
        return "TransportError", "transport"
    if isinstance(exc, ValidationError):
        return "ValidationError", "validation"
    if isinstance(exc, GuardrailError):
        return "GuardrailError", "guardrail"
    if isinstance(exc, NotFoundError):
        return "NotFoundError", "not_found"
    return "UnexpectedError", "internal"


def _build_context(config: ErnieConfig, db_path: Optional[Path] = None) -> dict[str, Any]:
    data_dir = config.data_dir
    profile_dir = config.resolved_profile_dir
    resolved_db = db_path if db_path is not None else data_dir / "ernie.db"
    return {
        "auth_method": _auth_method(config),
        "transport": config.transport,
        "account_configured": bool(config.account_number),
        "has_api_key": bool(config.api_key),
        "has_refresh_token": bool(config.refresh_token),
        "has_browser_session": bool(config.browser_session),
        "config_exists": (data_dir / "config.json").exists(),
        "profile_exists": profile_dir.exists(),
        "profile_locked": (profile_dir / "SingletonLock").exists(),
        "db_exists": resolved_db.exists(),
    }


def _render_copy_paste_report(
    *,
    error_id: str,
    timestamp: str,
    command: str,
    error_code: str,
    elapsed_ms: int,
    auth_method: str,
    message: str,
    root_cause: str,
    hint: str,
) -> str:
    lines = [
        "```text",
        "=== ERNIE DIAGNOSTIC REPORT ===",
        f"Error ID:   {error_id}",
        f"Timestamp:  {timestamp}",
        f"Command:    {command}",
        f"Error Code: {error_code}",
        f"Elapsed:    {elapsed_ms}ms",
        f"Auth State: {auth_method}",
        f"Message:    {message}",
        f"Root Cause: {root_cause}",
        f"Next Step:  {hint}",
        "=== ERNIE DIAGNOSTIC REPORT ===",
        "```",
    ]
    return "\n".join(lines)


def build_diagnostic_report(
    exc: Exception,
    *,
    config: ErnieConfig,
    argv: Sequence[str],
    elapsed_ms: int,
) -> DiagnosticReport:
    """Build a PII-redacted DiagnosticReport from an exception and runtime context."""
    now = datetime.now(timezone.utc)
    error_id = f"ERR-{now.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}"
    timestamp = now.isoformat()
    error_code, category = _classify_exception(exc)
    command = redact_argv(argv)
    message = _REDACTOR.redact(str(exc) or type(exc).__name__)

    if exc.__cause__ is not None:
        cause_raw = f"{type(exc.__cause__).__name__}: {exc.__cause__}"
    else:
        cause_raw = f"{type(exc).__name__}: {exc}"
    root_cause = _REDACTOR.redact(cause_raw)

    context = _build_context(config)
    raw_hint = _CATEGORY_HINTS.get(category, _CATEGORY_HINTS["internal"])
    if category == "auth":
        if context["profile_exists"] and not context["config_exists"] and not context["profile_locked"]:
            raw_hint = (
                "An existing Chrome profile was found without config.json. "
                "Run `erniectrl auth recover` or `erniectrl auth login`, or inspect with `erniectrl doctor`."
            )
        elif context["profile_exists"] and context["profile_locked"]:
            raw_hint = (
                "Close running Chrome instances locking the profile, then run `erniectrl auth recover` "
                "or `erniectrl auth login`, and verify with `erniectrl doctor`."
            )
        elif (context["has_refresh_token"] or context["has_browser_session"]) and not context["account_configured"]:
            raw_hint = (
                "Session credentials exist without an account number. "
                "Run `erniectrl auth recover --account <A-XXXXXXXX>` (or `erniectrl auth login`) "
                "and verify with `erniectrl doctor`."
            )
    hint = _REDACTOR.redact(raw_hint)
    copy_paste_report = _render_copy_paste_report(
        error_id=error_id,
        timestamp=timestamp,
        command=command,
        error_code=error_code,
        elapsed_ms=elapsed_ms,
        auth_method=context["auth_method"],
        message=message,
        root_cause=root_cause,
        hint=hint,
    )

    return DiagnosticReport(
        error_id=error_id,
        timestamp=timestamp,
        error_code=error_code,
        category=category,
        command=command,
        elapsed_ms=elapsed_ms,
        message=message,
        root_cause=root_cause,
        hint=hint,
        context=context,
        copy_paste_report=copy_paste_report,
    )


class DiagnosticStore:
    """Bounded JSONL store for redacted diagnostic reports."""

    def __init__(self, data_dir: Path, max_entries: int = 50) -> None:
        self.data_dir = Path(data_dir)
        self.max_entries = max_entries
        self.path = self.data_dir / "diagnostics.jsonl"

    def append(self, report: DiagnosticReport) -> None:
        """Append a redacted report to diagnostics.jsonl, enforcing 0o600 and max_entries."""
        self.data_dir.mkdir(parents=True, exist_ok=True)
        entries = self._load_all()
        entry_dict = asdict(report)
        redacted_entry = _REDACTOR.redact_dict(entry_dict)
        redacted_entry["error_id"] = entry_dict["error_id"]
        redacted_entry["timestamp"] = entry_dict["timestamp"]
        redacted_entry["copy_paste_report"] = entry_dict["copy_paste_report"]
        entries.append(redacted_entry)
        if len(entries) > self.max_entries:
            entries = entries[-self.max_entries :]

        content = "".join(json.dumps(item, ensure_ascii=True) + "\n" for item in entries)
        self.path.write_text(content, encoding="utf-8")
        os.chmod(self.path, 0o600)

    def read_recent(self, limit: int = 5) -> list[dict[str, Any]]:
        """Return up to `limit` most recent diagnostic entries."""
        entries = self._load_all()
        if limit <= 0:
            return []
        return entries[-limit:]

    def last_error(self) -> Optional[dict[str, Any]]:
        """Return the most recent diagnostic entry, or None if none exist."""
        entries = self._load_all()
        return entries[-1] if entries else None

    def _load_all(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        entries: list[dict[str, Any]] = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return entries


def _inspect_db_tables(db_path: Path) -> dict[str, int]:
    if not db_path.exists():
        return {}
    tables: dict[str, int] = {}
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        for (table_name,) in rows:
            count_row = conn.execute(f'SELECT COUNT(*) FROM "{table_name}"').fetchone()
            tables[table_name] = int(count_row[0]) if count_row else 0
    finally:
        conn.close()
    return tables


def run_doctor(
    config: ErnieConfig,
    db_path: Optional[Path] = None,
    last_error_only: bool = False,
) -> dict[str, Any]:
    """Run strictly local health and diagnostic checks (<100ms, no network/Chrome)."""
    store = DiagnosticStore(config.data_dir)
    last_err = store.last_error()
    if last_error_only:
        return {"last_error": last_err}

    resolved_db = db_path if db_path is not None else config.data_dir / "ernie.db"
    ctx = _build_context(config, db_path=resolved_db)
    recent_entries = store.read_recent(limit=50)
    db_tables = _inspect_db_tables(resolved_db)
    healthy = bool(ctx["config_exists"] and config.has_credentials)

    return {
        "healthy": healthy,
        "config_exists": ctx["config_exists"],
        "auth_method": ctx["auth_method"],
        "transport": ctx["transport"],
        "account_configured": ctx["account_configured"],
        "profile_exists": ctx["profile_exists"],
        "profile_locked": ctx["profile_locked"],
        "db_exists": ctx["db_exists"],
        "db_tables": db_tables,
        "recent_error_count": len(recent_entries),
        "last_error": last_err,
    }
