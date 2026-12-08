import base64
import json
import os
import stat
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from erniectrl.transport.token_cache import TokenCache, make_credential_hash


def _make_jwt(payload: dict) -> str:
    header = base64.urlsafe_b64encode(json.dumps({"alg": "HS256", "typ": "JWT"}).encode()).rstrip(b"=").decode()
    body = base64.urlsafe_b64encode(json.dumps(payload).encode()).rstrip(b"=").decode()
    return f"{header}.{body}.signature"


class TestTokenCache(unittest.TestCase):
    def test_make_credential_hash_deterministic_and_no_raw_secrets(self) -> None:
        h1 = make_credential_hash(api_key="sk_live_DEMO_KEY", email="user@example.com", api_base_url="https://api.example.com")
        h2 = make_credential_hash(api_key="sk_live_DEMO_KEY", email="user@example.com", api_base_url="https://api.example.com")
        h3 = make_credential_hash(api_key="sk_live_DEMO_OTHER", email="user@example.com", api_base_url="https://api.example.com")
        self.assertEqual(len(h1), 16)
        self.assertEqual(h1, h2)
        self.assertNotEqual(h1, h3)
        self.assertNotIn("sk_live_DEMO_KEY", h1)

    def test_set_get_and_file_permissions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "sub" / "token_cache.json"
            cache = TokenCache(cache_path)
            cred_hash = make_credential_hash(api_key="key1")
            future_exp = time.time() + 3600
            token = _make_jwt({"exp": future_exp})

            cache.set(cred_hash, token)
            self.assertEqual(cache.get(cred_hash), token)

            mode = stat.S_IMODE(os.stat(cache_path).st_mode)
            self.assertEqual(mode, 0o600)

            data = json.loads(cache_path.read_text(encoding="utf-8"))
            self.assertEqual(data["credential_hash"], cred_hash)
            self.assertEqual(data["token"], token)
            self.assertAlmostEqual(data["expires_at_epoch"], future_exp - 60, delta=2.0)

    def test_get_returns_none_for_mismatched_hash_or_expired_token(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "token_cache.json"
            cache = TokenCache(cache_path)
            h1 = make_credential_hash(api_key="key1")
            h2 = make_credential_hash(api_key="key2")

            cache.set(h1, "tok1", expires_at=time.time() + 1000)
            self.assertIsNone(cache.get(h2))

            # Expired token
            cache.set(h1, "tok_expired", expires_at=time.time() - 10)
            self.assertIsNone(cache.get(h1))

    def test_jwt_exp_fallback_when_unparseable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "token_cache.json"
            cache = TokenCache(cache_path)
            h1 = make_credential_hash(api_key="key1")
            now = 1_700_000_000.0
            with patch("erniectrl.transport.token_cache.time.time", return_value=now):
                cache.set(h1, "not-a-jwt-token")
            data = json.loads(cache_path.read_text(encoding="utf-8"))
            # fallback now + 3000 - 60 = now + 2940
            self.assertAlmostEqual(data["expires_at_epoch"], now + 2940.0, delta=1.0)

    def test_clear_and_corrupt_or_missing_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "token_cache.json"
            cache = TokenCache(cache_path)
            h1 = make_credential_hash(api_key="key1")

            # Missing file
            self.assertIsNone(cache.get(h1))
            cache.clear()  # should not raise

            # Corrupt JSON
            cache_path.write_text("{corrupt json", encoding="utf-8")
            self.assertIsNone(cache.get(h1))

            # Clear removes file
            cache.set(h1, "tok1", expires_at=time.time() + 1000)
            self.assertTrue(cache_path.exists())
            cache.clear()
            self.assertFalse(cache_path.exists())
            self.assertIsNone(cache.get(h1))


if __name__ == "__main__":
    unittest.main()
