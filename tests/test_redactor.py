"""Unit tests for PiiRedactor."""

from __future__ import annotations

import unittest

from erniectrl.transport.redactor import PiiRedactor


class TestPiiRedactor(unittest.TestCase):
    def setUp(self) -> None:
        self.redactor = PiiRedactor()

    def test_masks_octopus_account_number(self) -> None:
        text = "Account A-DEMO0001 and A-9F2K8M1P are active."
        redacted = self.redactor.redact(text)
        self.assertNotIn("A-DEMO0001", redacted)
        self.assertNotIn("A-9F2K8M1P", redacted)
        self.assertIn("[REDACTED_ACCOUNT]", redacted)

    def test_masks_api_key_and_bearer_jwt(self) -> None:
        text = (
            "Key sk_live_DEMO_KEY_12345 and "
            "Authorization: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U"
        )
        redacted = self.redactor.redact(text)
        self.assertNotIn("sk_live_DEMO_KEY_12345", redacted)
        self.assertNotIn("eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9", redacted)
        self.assertIn("[REDACTED_API_KEY]", redacted)
        self.assertIn("[REDACTED_TOKEN]", redacted)

    def test_masks_mpan_and_mprn(self) -> None:
        text = "MPAN: 1200012345678, MPRN: 9876543210, short MPRN 123456."
        redacted = self.redactor.redact(text)
        self.assertNotIn("1200012345678", redacted)
        self.assertNotIn("9876543210", redacted)
        self.assertNotIn("123456", redacted)
        self.assertIn("[REDACTED_MPAN]", redacted)
        self.assertIn("[REDACTED_MPRN]", redacted)

    def test_masks_uk_postcode_email_and_street_address(self) -> None:
        text = "Send bill to demo.user@example.co.uk at 42 Acacia Avenue, SW1A 1AA."
        redacted = self.redactor.redact(text)
        self.assertNotIn("demo.user@example.co.uk", redacted)
        self.assertNotIn("SW1A 1AA", redacted)
        self.assertNotIn("42 Acacia Avenue", redacted)
        self.assertIn("[REDACTED_EMAIL]", redacted)
        self.assertIn("[REDACTED_POSTCODE]", redacted)
        self.assertIn("[REDACTED_ADDRESS]", redacted)

    def test_redact_dict_recursively(self) -> None:
        payload = {
            "account": "A-DEMO0001",
            "nested": {
                "email": "user@example.com",
                "mpan": "1234567890123",
                "items": ["sk_live_TEST123", "ok"],
            },
        }
        redacted = self.redactor.redact_dict(payload)
        self.assertEqual(redacted["account"], "[REDACTED_ACCOUNT]")
        self.assertEqual(redacted["nested"]["email"], "[REDACTED_EMAIL]")
        self.assertEqual(redacted["nested"]["mpan"], "[REDACTED_MPAN]")
        self.assertEqual(redacted["nested"]["items"], ["[REDACTED_API_KEY]", "ok"])


if __name__ == "__main__":
    unittest.main()
