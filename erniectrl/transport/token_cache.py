from __future__ import annotations

import base64
import hashlib
import json
import os
import tempfile
import time
from pathlib import Path
from typing import Optional

_CLOCK_SKEW_SECONDS = 60.0
_DEFAULT_TTL_SECONDS = 3000.0


def make_credential_hash(
    api_key: str = "",
    refresh_token: str = "",
    email: str = "",
    api_base_url: str = "",
) -> str:
    """Return a non-reversible 16-char SHA-256 prefix identifying a credential set."""
    payload = "\x00".join([api_key, refresh_token, email, api_base_url])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _extract_jwt_exp(token: str) -> Optional[float]:
    """Extract numeric `exp` claim from a JWT's base64url middle segment, if valid."""
    parts = token.split(".")
    if len(parts) != 3 or not parts[1]:
        return None
    segment = parts[1]
    padding = "=" * (-len(segment) % 4)
    try:
        decoded = base64.urlsafe_b64decode(segment + padding)
        claims = json.loads(decoded.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(claims, dict):
        return None
    exp = claims.get("exp")
    if isinstance(exp, (int, float)) and not isinstance(exp, bool):
        return float(exp)
    return None


class TokenCache:
    """Atomic, 0600-permissioned file cache for short-lived JWT tokens."""

    def __init__(self, cache_path: Path) -> None:
        self.cache_path = Path(cache_path)

    def get(self, credential_hash: str) -> Optional[str]:
        """Return cached token if it matches `credential_hash` and is not expired."""
        try:
            raw = self.cache_path.read_text(encoding="utf-8")
            data = json.loads(raw)
        except (OSError, ValueError, json.JSONDecodeError):
            return None

        if not isinstance(data, dict):
            return None
        if data.get("credential_hash") != credential_hash:
            return None

        token = data.get("token")
        expires_at = data.get("expires_at_epoch")
        if not isinstance(token, str) or not token:
            return None
        if not isinstance(expires_at, (int, float)) or isinstance(expires_at, bool):
            return None
        if time.time() >= float(expires_at):
            return None
        return token

    def set(
        self,
        credential_hash: str,
        token: str,
        expires_at: Optional[float] = None,
    ) -> None:
        """Atomically persist `token` with `0600` permissions."""
        if expires_at is None:
            parsed_exp = _extract_jwt_exp(token)
            raw_exp = parsed_exp if parsed_exp is not None else (time.time() + _DEFAULT_TTL_SECONDS)
            effective_exp = raw_exp - _CLOCK_SKEW_SECONDS
        else:
            effective_exp = float(expires_at)

        payload = {
            "credential_hash": credential_hash,
            "token": token,
            "expires_at_epoch": effective_exp,
        }
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=".token_cache_",
            suffix=".tmp",
            dir=str(self.cache_path.parent),
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle)
            os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, self.cache_path)
        except Exception:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    def clear(self) -> None:
        """Remove the cached token file if present."""
        try:
            self.cache_path.unlink(missing_ok=True)
        except OSError:
            pass
