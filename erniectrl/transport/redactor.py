"""PII redactor for Octopus Energy accounts, meter IDs, tokens, and contact details."""

from __future__ import annotations

import re
from typing import Any


class PiiRedactor:
    """Masks sensitive Octopus Energy and personal identifiers in text and dicts."""

    _PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
        # API keys & Bearer/JWT tokens
        (re.compile(r"\bsk_live_[A-Za-z0-9_-]+\b"), "[REDACTED_API_KEY]"),
        (
            re.compile(
                r"(?i)\bBearer\s+[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b"
            ),
            "Bearer [REDACTED_TOKEN]",
        ),
        (
            re.compile(
                r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b"
            ),
            "[REDACTED_TOKEN]",
        ),
        (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._-]{16,}\b"), "Bearer [REDACTED_TOKEN]"),
        # Octopus account numbers (e.g. A-DEMO0001)
        (re.compile(r"\bA-[A-Z0-9]{8}\b"), "[REDACTED_ACCOUNT]"),
        # Emails
        (
            re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
            "[REDACTED_EMAIL]",
        ),
        # UK postcodes
        (
            re.compile(
                r"\b[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2}\b",
                re.IGNORECASE,
            ),
            "[REDACTED_POSTCODE]",
        ),
        # 13-digit MPAN (electricity)
        (re.compile(r"\b\d{13}\b"), "[REDACTED_MPAN]"),
        # 6-10 digit MPRN (gas)
        (re.compile(r"\b\d{6,10}\b"), "[REDACTED_MPRN]"),
        # Street addresses (e.g. "42 Acacia Avenue", "10 Downing Street")
        (
            re.compile(
                r"\b\d{1,5}\s+[A-Z][a-zA-Z0-9'\-]*(?:\s+[A-Z][a-zA-Z0-9'\-]*){0,3}\s+"
                r"(?:Street|St|Road|Rd|Avenue|Ave|Lane|Ln|Drive|Dr|Close|Cl|Way|Court|Ct|Crescent|Cres|Place|Pl|Terrace|Gardens|Gdns)\b",
                re.IGNORECASE,
            ),
            "[REDACTED_ADDRESS]",
        ),
    )

    def redact(self, text: str) -> str:
        """Return text with all recognized PII patterns masked."""
        if not text:
            return text
        result = text
        for pattern, replacement in self._PATTERNS:
            result = pattern.sub(replacement, result)
        return result

    def redact_dict(self, data: Any) -> Any:
        """Recursively redact strings inside dicts, lists, and tuples."""
        if isinstance(data, str):
            return self.redact(data)
        if isinstance(data, dict):
            return {k: self.redact_dict(v) for k, v in data.items()}
        if isinstance(data, list):
            return [self.redact_dict(item) for item in data]
        if isinstance(data, tuple):
            return tuple(self.redact_dict(item) for item in data)
        return data
