from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

ALLOWED_EXTENSIONS = {".py", ".md", ".yml", ".yaml", ".json", ".toml", ".txt"}
SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", "data", ".venv", "venv"}

ACCOUNT_RE = re.compile(r"\bA-[A-Z0-9]{8}\b")
API_KEY_RE = re.compile(r"\bsk_live_[A-Za-z0-9_]+\b")
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
HOME_PATH_RE = re.compile(r"/Users/[A-Za-z0-9._-]+")


class TestPrivacyHygiene(unittest.TestCase):
    def test_no_pii_or_secrets_in_repo_files(self) -> None:
        violations: list[str] = []
        for path in REPO_ROOT.rglob("*"):
            if not path.is_file():
                continue
            if any(part in SKIP_DIRS for part in path.parts):
                continue
            if path.suffix not in ALLOWED_EXTENSIONS:
                continue
            rel = path.relative_to(REPO_ROOT)
            if rel.as_posix() == "tests/test_privacy_hygiene.py":
                continue

            text = path.read_text(encoding="utf-8", errors="ignore")

            for match in ACCOUNT_RE.findall(text):
                if not (
                    match.startswith("A-DEMO")
                    or match.startswith("A-FILE")
                    or match in {"A-XXXXXXXX", "A-9F2K8M1P"}
                ):
                    violations.append(f"{rel}: real-looking account ID {match}")

            for match in API_KEY_RE.findall(text):
                if not (
                    match.startswith("sk_live_DEMO")
                    or match.startswith("sk_live_TEST")
                    or match.startswith("sk_live_FILE")
                ):
                    violations.append(f"{rel}: real-looking API key {match}")

            for match in EMAIL_RE.findall(text):
                if not (match.endswith("@example.com") or match.endswith("@example.co.uk")):
                    violations.append(f"{rel}: non-example email {match}")

            for match in HOME_PATH_RE.findall(text):
                violations.append(f"{rel}: local home path {match}")

        self.assertEqual(violations, [], f"Privacy hygiene violations found:\n" + "\n".join(violations))


if __name__ == "__main__":
    unittest.main()
