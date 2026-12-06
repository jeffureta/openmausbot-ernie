"""Unit tests for OctopusTransport, MockOctopusTransport, API client, Playwright driver, and Hybrid transport."""

from __future__ import annotations

import io
import json
import unittest
from unittest.mock import MagicMock, patch
import urllib.error

from erniectrl.models import (
    AccountSnapshot,
    AuthError,
    AutoPaySchedule,
    BillStatement,
    ConsumptionInterval,
    FuelType,
    MeterPoint,
    MutationType,
    PerkOffer,
    TariffAgreement,
    TransportError,
)
from erniectrl.transport.api_client import OctopusApiClient
from erniectrl.transport.base import MockOctopusTransport, OctopusTransport
from erniectrl.transport.hybrid import HybridOctopusTransport
from erniectrl.transport.playwright_driver import PlaywrightFallbackDriver


def _make_http_response(payload: dict, status: int = 200) -> MagicMock:
    resp = MagicMock()
    resp.status = status
    resp.read.return_value = json.dumps(payload).encode("utf-8")
    resp.__enter__.return_value = resp
    resp.__exit__.return_value = False
    return resp


class TestMockOctopusTransport(unittest.TestCase):
    def setUp(self) -> None:
        self.transport = MockOctopusTransport()

    def test_implements_protocol_and_returns_demo_account(self) -> None:
        self.assertIsInstance(self.transport, OctopusTransport)
        account = self.transport.get_account("A-DEMO0001")
        self.assertIsInstance(account, AccountSnapshot)
        self.assertEqual(account.account_number, "A-DEMO0001")

        meters = self.transport.list_meter_points("A-DEMO0001")
        fuels = {m.fuel_type for m in meters}
        self.assertEqual(fuels, {FuelType.ELECTRICITY, FuelType.GAS})

    def test_provides_14_plus_days_of_intervals_and_tariff_bills_autopay_perks(self) -> None:
        meters = self.transport.list_meter_points("A-DEMO0001")
        elec_meter = next(m for m in meters if m.fuel_type == FuelType.ELECTRICITY)
        gas_meter = next(m for m in meters if m.fuel_type == FuelType.GAS)

        elec_intervals = self.transport.get_consumption(elec_meter.meter_id, FuelType.ELECTRICITY, limit=700)
        gas_intervals = self.transport.get_consumption(gas_meter.meter_id, FuelType.GAS, limit=700)
        self.assertGreaterEqual(len(elec_intervals), 14 * 48)
        self.assertGreaterEqual(len(gas_intervals), 14 * 48)

        tariffs = self.transport.get_tariffs("A-DEMO0001")
        self.assertEqual(len(tariffs), 2)
        bills = self.transport.get_bills("A-DEMO0001")
        self.assertEqual(len(bills), 2)
        autopay = self.transport.get_autopay("A-DEMO0001")
        self.assertIsInstance(autopay, AutoPaySchedule)
        perks = self.transport.get_perks("A-DEMO0001")
        self.assertTrue(any(not p.is_claimed for p in perks))

    def test_in_memory_mutations_update_state(self) -> None:
        res_reading = self.transport.execute_mutation(
            MutationType.METER_READING,
            {"account_number": "A-DEMO0001", "meter_id": "1200012345678", "reading": 45123},
        )
        self.assertEqual(res_reading["status"], "submitted")

        res_autopay = self.transport.execute_mutation(
            MutationType.AUTOPAY_CHANGE,
            {"account_number": "A-DEMO0001", "amount_pence": 14500, "collection_day": 15},
        )
        self.assertEqual(res_autopay["amount_pence"], 14500)
        self.assertEqual(self.transport.get_autopay("A-DEMO0001").amount_pence, 14500)

        res_perk = self.transport.execute_mutation(
            MutationType.PERK_OPT_IN,
            {"account_number": "A-DEMO0001", "perk_id": "saving-session-001"},
        )
        self.assertTrue(res_perk["opted_in"])
        perks = {p.perk_id: p for p in self.transport.get_perks("A-DEMO0001")}
        self.assertTrue(perks["saving-session-001"].is_claimed)


class TestOctopusApiClient(unittest.TestCase):
    def setUp(self) -> None:
        self.client = OctopusApiClient(api_key="sk_live_DEMO_KEY", account_number="A-DEMO0001", max_retries=1)

    @patch("urllib.request.urlopen")
    def test_get_account_and_meter_points(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _make_http_response(
            {
                "number": "A-DEMO0001",
                "properties": [
                    {
                        "electricity_meter_points": [
                            {
                                "mpan": "1200012345678",
                                "meters": [{"serial_number": "E12345", "registers": []}],
                                "agreements": [
                                    {
                                        "tariff_code": "E-1R-VAR-22-11-01-A",
                                        "valid_from": "2025-01-01T00:00:00Z",
                                        "valid_to": None,
                                    }
                                ],
                            }
                        ],
                        "gas_meter_points": [
                            {
                                "mprn": "9876543210",
                                "meters": [{"serial_number": "G67890"}],
                                "agreements": [
                                    {
                                        "tariff_code": "G-1R-VAR-22-11-01-A",
                                        "valid_from": "2025-01-01T00:00:00Z",
                                        "valid_to": None,
                                    }
                                ],
                            }
                        ],
                    }
                ],
            }
        )
        account = self.client.get_account("A-DEMO0001")
        self.assertEqual(account.account_number, "A-DEMO0001")
        meters = self.client.list_meter_points("A-DEMO0001")
        self.assertEqual(len(meters), 2)
        self.assertEqual(meters[0].meter_id, "1200012345678")
        self.assertEqual(meters[1].meter_id, "9876543210")

    @patch("urllib.request.urlopen")
    def test_graphql_token_caching_and_saving_session_opt_in(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.side_effect = [
            _make_http_response({"data": {"obtainKrakenToken": {"token": "jwt.demo.token"}}}),
            _make_http_response(
                {
                    "data": {
                        "savingSessions": {
                            "events": [
                                {
                                    "id": "ss-1",
                                    "code": "SS-01",
                                    "startAt": "2026-12-06T17:00:00Z",
                                    "endAt": "2026-12-06T18:00:00Z",
                                    "rewardPerKwhInOctoPoints": 1800,
                                }
                            ]
                        }
                    }
                }
            ),
            _make_http_response({"data": {"joinSavingSessionsEvent": {"possibleErrors": []}}}),
        ]
        perks = self.client.get_perks("A-DEMO0001")
        self.assertEqual(len(perks), 1)
        self.assertEqual(perks[0].perk_id, "ss-1")

        res = self.client.execute_mutation(
            MutationType.PERK_OPT_IN,
            {"account_number": "A-DEMO0001", "perk_id": "ss-1"},
        )
        self.assertTrue(res["opted_in"])
        # Token fetched once and cached for subsequent GraphQL calls
        self.assertEqual(mock_urlopen.call_count, 3)

    @patch("urllib.request.urlopen")
    def test_http_401_maps_to_auth_error(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.side_effect = urllib.error.HTTPError(
            url="https://api.octopus.energy/v1/accounts/A-DEMO0001/",
            code=401,
            msg="Unauthorized",
            hdrs=None,
            fp=io.BytesIO(b'{"detail":"Invalid API key"}'),
        )
        with self.assertRaises(AuthError):
            self.client.get_account("A-DEMO0001")


class TestPlaywrightFallbackDriver(unittest.TestCase):
    def test_missing_playwright_raises_actionable_transport_error(self) -> None:
        driver = PlaywrightFallbackDriver(profile_dir="./data/chrome-profile")
        with patch.dict("sys.modules", {"playwright": None, "playwright.sync_api": None}):
            with self.assertRaises(TransportError) as ctx:
                driver.browser_login()
            self.assertIn("playwright", str(ctx.exception).lower())

    def test_inspect_redacts_pii(self) -> None:
        driver = PlaywrightFallbackDriver(profile_dir="./data/chrome-profile")
        raw = driver.redact_capture(
            {
                "url": "https://octopus.energy/dashboard/A-DEMO0001",
                "dom_snippet": "Account A-DEMO0001 MPAN 1200012345678",
                "xhr": [{"email": "demo@example.com"}],
            }
        )
        self.assertNotIn("A-DEMO0001", raw["url"])
        self.assertNotIn("1200012345678", raw["dom_snippet"])
        self.assertNotIn("demo@example.com", raw["xhr"][0]["email"])


class TestHybridOctopusTransport(unittest.TestCase):
    def test_routes_api_and_browser_mutations(self) -> None:
        api = MagicMock()
        browser = MagicMock()
        api.get_account.return_value = AccountSnapshot(account_number="A-DEMO0001", balance_pence=1000)
        api.execute_mutation.return_value = {"via": "api"}
        browser.execute_mutation.return_value = {"via": "browser"}

        hybrid = HybridOctopusTransport(api_client=api, browser_driver=browser)
        self.assertEqual(hybrid.get_account("A-DEMO0001").balance_pence, 1000)
        api.get_account.assert_called_once_with("A-DEMO0001")

        res_api = hybrid.execute_mutation(MutationType.METER_READING, {"reading": 123})
        self.assertEqual(res_api["via"], "api")
        api.execute_mutation.assert_called_once()

        res_browser = hybrid.execute_mutation(MutationType.AUTOPAY_CHANGE, {"amount_pence": 12000})
        self.assertEqual(res_browser["via"], "browser")
        browser.execute_mutation.assert_called_once()


if __name__ == "__main__":
    unittest.main()
