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
    NotFoundError,
    PerkOffer,
    TariffAgreement,
    TransportError,
    ValidationError,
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
                                    "id": "ss-done",
                                    "code": "SS-DONE",
                                    "startAt": "2026-12-01T17:00:00Z",
                                    "endAt": "2026-12-01T18:00:00Z",
                                    "status": "DONE",
                                    "rewardPerKwhInOctoPoints": 1200,
                                },
                                {
                                    "id": "ss-1",
                                    "code": "SS-01",
                                    "startAt": "2026-12-06T17:00:00Z",
                                    "endAt": "2026-12-06T18:00:00Z",
                                    "status": "UPCOMING",
                                    "rewardPerKwhInOctoPoints": 1800,
                                },
                                {
                                    "id": "ss-2",
                                    "code": "SS-02",
                                    "startAt": "2026-12-07T17:00:00Z",
                                    "endAt": "2026-12-07T18:00:00Z",
                                    "status": "UPCOMING",
                                    "rewardPerKwhInOctoPoints": 2000,
                                },
                            ],
                            "account": {
                                "hasJoinedCampaign": True,
                                "joinedEvents": [{"eventId": "ss-2"}],
                            },
                        }
                    }
                }
            ),
            _make_http_response(
                {
                    "data": {
                        "joinSavingSessionsEvent": {
                            "joinedEventCodes": ["SS-01", "SS-02"],
                            "joinedEvent": {
                                "eventId": "ss-1",
                                "startAt": "2026-12-06T17:00:00Z",
                                "endAt": "2026-12-06T18:00:00Z",
                                "eventStatus": "JOINED",
                            },
                        }
                    }
                }
            ),
        ]
        perks = self.client.get_perks("A-DEMO0001")
        self.assertEqual(len(perks), 2)
        self.assertEqual(perks[0].perk_id, "SS-01")
        self.assertFalse(perks[0].is_claimed)
        self.assertEqual(perks[0].expires_at, "2026-12-06T18:00:00Z")
        self.assertEqual(perks[1].perk_id, "SS-02")
        self.assertTrue(perks[1].is_claimed)

        res = self.client.execute_mutation(
            MutationType.PERK_OPT_IN,
            {"account_number": "A-DEMO0001", "perk_id": "SS-01"},
        )
        self.assertTrue(res["opted_in"])
        self.assertEqual(res["perk_id"], "SS-01")
        self.assertEqual(res["joined_event_codes"], ["SS-01", "SS-02"])
        # Token fetched once and cached for subsequent GraphQL calls
        self.assertEqual(mock_urlopen.call_count, 3)

        # Verify backend GraphQL URL, bare Authorization header, and eventCode variable
        perks_req = mock_urlopen.call_args_list[1].args[0]
        self.assertEqual(perks_req.full_url, "https://api.backend.octopus.energy/v1/graphql/")
        self.assertEqual(perks_req.headers.get("Authorization"), "jwt.demo.token")

        opt_in_req = mock_urlopen.call_args_list[2].args[0]
        self.assertEqual(opt_in_req.full_url, "https://api.backend.octopus.energy/v1/graphql/")
        self.assertEqual(opt_in_req.headers.get("Authorization"), "jwt.demo.token")
        opt_in_body = json.loads(opt_in_req.data.decode("utf-8"))
        self.assertEqual(opt_in_body["variables"]["eventCode"], "SS-01")

    @patch("urllib.request.urlopen")
    def test_saving_session_opt_in_oe_1305_not_found(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.side_effect = [
            _make_http_response({"data": {"obtainKrakenToken": {"token": "jwt.demo.token"}}}),
            _make_http_response(
                {"errors": [{"message": "OE-1305: Saving session event not found"}]}
            ),
        ]
        with self.assertRaises(NotFoundError):
            self.client.execute_mutation(
                MutationType.PERK_OPT_IN,
                {"account_number": "A-DEMO0001", "perk_id": "SS-MISSING"},
            )

    @patch("urllib.request.urlopen")
    def test_saving_session_opt_in_campaign_not_enrolled_raises_validation_error(
        self, mock_urlopen: MagicMock
    ) -> None:
        mock_urlopen.side_effect = [
            _make_http_response({"data": {"obtainKrakenToken": {"token": "jwt.demo.token"}}}),
            _make_http_response(
                {"errors": [{"message": "Account is not enrolled in saving sessions campaign"}]}
            ),
        ]
        with self.assertRaises(ValidationError):
            self.client.execute_mutation(
                MutationType.PERK_OPT_IN,
                {"account_number": "A-DEMO0001", "perk_id": "SS-01"},
            )

    @patch("urllib.request.urlopen")
    def test_saving_session_opt_in_kt_gb_5117_already_joined_raises_validation_error(
        self, mock_urlopen: MagicMock
    ) -> None:
        mock_urlopen.side_effect = [
            _make_http_response({"data": {"obtainKrakenToken": {"token": "jwt.demo.token"}}}),
            _make_http_response(
                {"errors": [{"message": "KT-GB-5117: Account already joined this event"}]}
            ),
        ]
        with self.assertRaises(ValidationError):
            self.client.execute_mutation(
                MutationType.PERK_OPT_IN,
                {"account_number": "A-DEMO0001", "perk_id": "SS-01"},
            )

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

    @patch("urllib.request.urlopen")
    def test_authenticate_with_password_and_callback(self, mock_urlopen: MagicMock) -> None:
        refreshed: list[str] = []
        client = OctopusApiClient(on_token_refresh=refreshed.append, max_retries=1)
        mock_urlopen.return_value = _make_http_response(
            {
                "data": {
                    "obtainKrakenToken": {
                        "token": "jwt.pw.token",
                        "refreshToken": "rt.pw.token",
                        "refreshExpiresIn": 604800,
                    }
                }
            }
        )
        res = client.authenticate_with_password("demo@example.com", "secret-pw")
        self.assertEqual(res, {"token": "jwt.pw.token", "refresh_token": "rt.pw.token"})
        self.assertEqual(refreshed, ["rt.pw.token"])

    @patch("urllib.request.urlopen")
    def test_authenticate_with_password_error_raises_auth_error(self, mock_urlopen: MagicMock) -> None:
        client = OctopusApiClient(max_retries=1)
        mock_urlopen.return_value = _make_http_response(
            {"errors": [{"message": "Invalid credentials"}]}
        )
        with self.assertRaises(AuthError):
            client.authenticate_with_password("demo@example.com", "wrong-pw")

    @patch("urllib.request.urlopen")
    def test_refresh_token_flow_and_jwt_retry_on_expired(self, mock_urlopen: MagicMock) -> None:
        refreshed: list[str] = []
        client = OctopusApiClient(
            refresh_token="rt.initial",
            on_token_refresh=refreshed.append,
            max_retries=1,
        )
        mock_urlopen.side_effect = [
            _make_http_response(
                {"data": {"obtainKrakenToken": {"token": "jwt.1", "refreshToken": "rt.2"}}}
            ),
            _make_http_response(
                {"errors": [{"message": "KT-CT-1124: Invalid JWT: token expired"}]}
            ),
            _make_http_response(
                {"data": {"obtainKrakenToken": {"token": "jwt.2", "refreshToken": "rt.3"}}}
            ),
            _make_http_response(
                {"data": {"viewer": {"accounts": [{"number": "A-DEMO0001"}, {"number": "A-DEMO0002"}]}}}
            ),
        ]
        accounts = client.discover_accounts()
        self.assertEqual(accounts, ["A-DEMO0001", "A-DEMO0002"])
        self.assertEqual(refreshed, ["rt.2", "rt.3"])

    def test_missing_credentials_raises_auth_error(self) -> None:
        client = OctopusApiClient(max_retries=1)
        with self.assertRaises(AuthError):
            client.discover_accounts()

    @patch("urllib.request.urlopen")
    def test_graphql_read_fallbacks_when_no_api_key(self, mock_urlopen: MagicMock) -> None:
        client = OctopusApiClient(
            email="demo@example.com",
            password="secret",
            account_number="A-DEMO0001",
            max_retries=1,
        )
        mock_urlopen.side_effect = [
            _make_http_response(
                {"data": {"obtainKrakenToken": {"token": "jwt.demo", "refreshToken": "rt.demo"}}}
            ),
            _make_http_response(
                {
                    "data": {
                        "account": {
                            "number": "A-DEMO0001",
                            "balance": -1250,
                            "status": "ACTIVE",
                            "properties": [
                                {
                                    "electricityMeterPoints": [
                                        {
                                            "mpan": "1200012345678",
                                            "meters": [{"serialNumber": "E12345"}],
                                            "agreements": [
                                                {
                                                    "tariff": {
                                                        "tariffCode": "E-1R-VAR-22-11-01-A",
                                                        "displayName": "Flexible Octopus",
                                                    },
                                                    "validFrom": "2025-01-01T00:00:00Z",
                                                    "validTo": None,
                                                }
                                            ],
                                        }
                                    ],
                                    "gasMeterPoints": [
                                        {
                                            "mprn": "9876543210",
                                            "meters": [{"serialNumber": "G67890"}],
                                            "agreements": [
                                                {
                                                    "tariff": {
                                                        "tariffCode": "G-1R-VAR-22-11-01-A",
                                                        "displayName": "Flexible Octopus Gas",
                                                    },
                                                    "validFrom": "2025-01-01T00:00:00Z",
                                                    "validTo": None,
                                                }
                                            ],
                                        }
                                    ],
                                }
                            ],
                        }
                    }
                }
            ),
            _make_http_response(
                {
                    "data": {
                        "account": {
                            "properties": [
                                {
                                    "electricityMeterPoints": [
                                        {
                                            "mpan": "1200012345678",
                                            "meters": [
                                                {
                                                    "serialNumber": "E12345",
                                                    "halfHourlyReadings": [
                                                        {
                                                            "startAt": "2026-12-06T00:00:00Z",
                                                            "endAt": "2026-12-06T00:30:00Z",
                                                            "value": 0.42,
                                                        }
                                                    ],
                                                }
                                            ],
                                        }
                                    ]
                                }
                            ]
                        }
                    }
                }
            ),
        ]
        account = client.get_account("A-DEMO0001")
        self.assertEqual(account.account_number, "A-DEMO0001")
        self.assertEqual(account.balance_pence, -1250)
        self.assertEqual(account.status, "active")

        meters = client.list_meter_points("A-DEMO0001")
        self.assertEqual(len(meters), 2)
        self.assertEqual(meters[0].meter_id, "1200012345678")
        self.assertEqual(meters[1].meter_id, "9876543210")

        tariffs = client.get_tariffs("A-DEMO0001")
        self.assertEqual(len(tariffs), 2)
        self.assertEqual(tariffs[0].display_name, "Flexible Octopus")

        intervals = client.get_consumption("1200012345678", FuelType.ELECTRICITY, limit=10)
        self.assertEqual(len(intervals), 1)
        self.assertAlmostEqual(intervals[0].kwh, 0.42)
        self.assertEqual(intervals[0].start_at, "2026-12-06T00:00:00Z")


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

    def test_api_client_has_api_credentials_and_graphql_executor(self) -> None:
        self.assertFalse(OctopusApiClient().has_api_credentials)
        self.assertFalse(OctopusApiClient(email="demo@example.com").has_api_credentials)
        self.assertFalse(OctopusApiClient(password="secret").has_api_credentials)
        self.assertTrue(OctopusApiClient(api_key="sk_live_TEST123").has_api_credentials)
        self.assertTrue(OctopusApiClient(refresh_token="refresh-tok").has_api_credentials)
        self.assertTrue(
            OctopusApiClient(email="demo@example.com", password="secret").has_api_credentials
        )

        executor = MagicMock(return_value={"viewer": {"accounts": [{"number": "A-DEMO0001"}]}})
        client = OctopusApiClient(account_number="A-DEMO0001", graphql_executor=executor)
        accounts = client.discover_accounts()
        self.assertEqual(accounts, ["A-DEMO0001"])
        executor.assert_called_once_with(
            "query ViewerAccounts { viewer { accounts { number } } }",
            {},
        )

    def test_hybrid_falls_back_to_browser_graphql_on_auth_error(self) -> None:
        api = MagicMock()
        api.has_api_credentials = True
        api._account_number = "A-DEMO0001"
        api.get_account.side_effect = AuthError("expired")

        browser = MagicMock()
        browser.graphql.return_value = {
            "account": {"number": "A-DEMO0001", "balance": -1250, "status": "ACTIVE"}
        }

        hybrid = HybridOctopusTransport(api_client=api, browser_driver=browser)
        snap = hybrid.get_account("A-DEMO0001")
        self.assertEqual(snap.account_number, "A-DEMO0001")
        self.assertEqual(snap.balance_pence, -1250)
        api.get_account.assert_called_once_with("A-DEMO0001")
        browser.graphql.assert_called_once()

    def test_hybrid_browser_only_mode_skips_api_client(self) -> None:
        api = MagicMock()
        api.has_api_credentials = False
        api._account_number = "A-DEMO0001"

        browser = MagicMock()
        browser.graphql.return_value = {
            "account": {"number": "A-DEMO0001", "balance": 500, "status": "ACTIVE"}
        }

        hybrid = HybridOctopusTransport(api_client=api, browser_driver=browser)
        snap = hybrid.get_account("A-DEMO0001")
        self.assertEqual(snap.account_number, "A-DEMO0001")
        self.assertEqual(snap.balance_pence, 500)
        api.get_account.assert_not_called()
        browser.graphql.assert_called_once()

        browser.graphql.return_value = {"submitMeterReading": {"ok": True}}
        res = hybrid.execute_mutation(
            MutationType.METER_READING,
            {"meter_id": "1200012345678", "reading": 123},
        )
        self.assertEqual(res, {"status": "submitted", "data": {"submitMeterReading": {"ok": True}}})
        api.execute_mutation.assert_not_called()

    def test_hybrid_browser_api_client_passes_through_config(self) -> None:
        api = OctopusApiClient(
            account_number="A-DEMO0001",
            api_base_url="https://api.oeus-kraken.energy/v1/",
            electricity_mpan="1200012345678",
            electricity_serial="E12345",
            gas_mprn="9876543210",
            gas_serial="G67890",
        )
        browser = MagicMock()
        hybrid = HybridOctopusTransport(api_client=api, browser_driver=browser)
        client = hybrid._browser_api_client()
        self.assertEqual(client._rest_base, "https://api.oeus-kraken.energy/v1")
        self.assertEqual(client._graphql_url, "https://api.oeus-kraken.energy/v1/graphql/")
        self.assertEqual(client._electricity_mpan, "1200012345678")
        self.assertEqual(client._electricity_serial, "E12345")
        self.assertEqual(client._gas_mprn, "9876543210")
        self.assertEqual(client._gas_serial, "G67890")


class TestOctopusApiClientEnhancements(unittest.TestCase):
    @patch("urllib.request.urlopen")
    def test_custom_api_base_url_used_for_rest_and_graphql(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _make_http_response({"data": {"obtainKrakenToken": {"token": "jwt-1"}}})
        client = OctopusApiClient(
            api_key="sk_live_TEST123",
            account_number="A-DEMO0001",
            api_base_url="https://api.oeus-kraken.energy/v1/",
        )
        self.assertEqual(client._rest_base, "https://api.oeus-kraken.energy/v1")
        self.assertEqual(client._graphql_url, "https://api.oeus-kraken.energy/v1/graphql/")
        token = client._get_jwt_token()
        self.assertEqual(token, "jwt-1")
        req = mock_urlopen.call_args[0][0]
        self.assertEqual(req.full_url, "https://api.oeus-kraken.energy/v1/graphql/")

    @patch("urllib.request.urlopen")
    def test_request_json_includes_redacted_http_error_body(self, mock_urlopen: MagicMock) -> None:
        import io
        import urllib.error

        body = io.BytesIO(b'{"error": "bad request for A-DEMO0001"}')
        mock_urlopen.side_effect = urllib.error.HTTPError(
            "https://api.octopus.energy/v1/graphql/",
            400,
            "Bad Request",
            {},
            body,
        )
        client = OctopusApiClient(api_key="sk_live_TEST123", max_retries=1)
        with self.assertRaises(TransportError) as ctx:
            client._request_json("https://api.octopus.energy/v1/graphql/", method="POST", body={"query": "{}"})
        msg = str(ctx.exception)
        self.assertIn("400", msg)
        self.assertNotIn("A-DEMO0001", msg)
        self.assertIn("bad request", msg)

    @patch("urllib.request.urlopen")
    def test_get_jwt_token_prioritizes_api_key_over_refresh_token(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _make_http_response({"data": {"obtainKrakenToken": {"token": "jwt-from-key"}}})
        client = OctopusApiClient(api_key="sk_live_TEST123", refresh_token="refresh-tok")
        token = client._get_jwt_token()
        self.assertEqual(token, "jwt-from-key")
        req = mock_urlopen.call_args[0][0]
        sent = json.loads(req.data.decode("utf-8"))
        self.assertIn("APIKey", sent["query"])

    @patch("urllib.request.urlopen")
    def test_authenticate_with_password_captcha_hint(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _make_http_response(
            {"errors": [{"message": "CAPTCHA required", "extensions": {"code": "KT-CT-1161"}}]}
        )
        client = OctopusApiClient()
        with self.assertRaises(AuthError) as ctx:
            client.authenticate_with_password("demo@example.com", "secret")
        self.assertIn("erniectrl auth configure --account <num> --api-key <key>", str(ctx.exception))

    @patch("urllib.request.urlopen")
    def test_list_meter_points_backfills_serial_and_appends_fallback(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _make_http_response(
            {
                "properties": [
                    {
                        "electricity_meter_points": [{"mpan": "1200012345678", "meters": []}],
                        "gas_meter_points": [],
                    }
                ]
            }
        )
        client = OctopusApiClient(
            api_key="sk_live_TEST123",
            account_number="A-DEMO0001",
            electricity_mpan="1200012345678",
            electricity_serial="E12345",
            gas_mprn="9876543210",
            gas_serial="G67890",
        )
        meters = client.list_meter_points("A-DEMO0001")
        self.assertEqual(len(meters), 2)
        self.assertEqual(meters[0].meter_id, "1200012345678")
        self.assertEqual(meters[0].serial_number, "E12345")
        self.assertEqual(meters[1].meter_id, "9876543210")
        self.assertEqual(meters[1].fuel_type, FuelType.GAS)
        self.assertEqual(meters[1].serial_number, "G67890")

    @patch("urllib.request.urlopen")
    def test_get_consumption_uses_configured_serial_before_listing(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _make_http_response({"results": []})
        client = OctopusApiClient(
            api_key="sk_live_TEST123",
            account_number="A-DEMO0001",
            electricity_mpan="1200012345678",
            electricity_serial="E12345",
        )
        client.get_consumption("1200012345678", FuelType.ELECTRICITY, limit=10)
        self.assertEqual(mock_urlopen.call_count, 1)
        req = mock_urlopen.call_args[0][0]
        self.assertIn("/meters/E12345/consumption/", req.full_url)

    def test_mock_and_hybrid_get_consumption_period_from(self) -> None:
        mock = MockOctopusTransport()
        all_items = mock.get_consumption("1200012345678", FuelType.ELECTRICITY, limit=200)
        self.assertGreater(len(all_items), 2)
        cutoff = all_items[len(all_items) // 2].start_at
        filtered = mock.get_consumption("1200012345678", FuelType.ELECTRICITY, limit=200, period_from=cutoff)
        self.assertTrue(all(item.start_at >= cutoff for item in filtered))
        self.assertLess(len(filtered), len(all_items))

        api_mock = MagicMock(has_api_credentials=True)
        api_mock.get_consumption.return_value = filtered
        hybrid = HybridOctopusTransport(api_client=api_mock)
        hybrid_filtered = hybrid.get_consumption("1200012345678", FuelType.ELECTRICITY, limit=200, period_from=cutoff)
        self.assertEqual(hybrid_filtered, filtered)
        api_mock.get_consumption.assert_called_once_with(
            "1200012345678", FuelType.ELECTRICITY, limit=200, period_from=cutoff
        )

    @patch("urllib.request.urlopen")
    def test_api_client_get_consumption_period_from_rest_and_graphql(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _make_http_response({"results": []})
        client = OctopusApiClient(
            api_key="sk_live_TEST123",
            account_number="A-DEMO0001",
            electricity_mpan="1200012345678",
            electricity_serial="E12345",
        )
        client.get_consumption(
            "1200012345678",
            FuelType.ELECTRICITY,
            limit=10,
            period_from="2026-01-01T00:00:00Z",
        )
        req = mock_urlopen.call_args[0][0]
        self.assertIn("period_from=2026-01-01T00%3A00%3A00Z", req.full_url)

        gql_client = OctopusApiClient(
            account_number="A-DEMO0001",
            graphql_executor=lambda q, v: {
                "account": {
                    "properties": [
                        {
                            "electricityMeterPoints": [
                                {
                                    "mpan": "1200012345678",
                                    "meters": [
                                        {
                                            "halfHourlyReadings": [
                                                {"startAt": "2026-01-01T00:00:00Z", "endAt": "2026-01-01T00:30:00Z", "value": 0.5},
                                                {"startAt": "2026-01-02T00:00:00Z", "endAt": "2026-01-02T00:30:00Z", "value": 0.7},
                                            ]
                                        }
                                    ],
                                }
                            ]
                        }
                    ]
                }
            },
        )
        gql_items = gql_client.get_consumption(
            "1200012345678",
            FuelType.ELECTRICITY,
            limit=10,
            period_from="2026-01-02T00:00:00Z",
        )
        self.assertEqual(len(gql_items), 1)
        self.assertEqual(gql_items[0].start_at, "2026-01-02T00:00:00Z")

    @patch("urllib.request.urlopen")
    def test_api_client_token_cache_hit_miss_and_clear_on_expired(self, mock_urlopen: MagicMock) -> None:
        import tempfile
        from pathlib import Path
        from erniectrl.transport.token_cache import TokenCache, make_credential_hash

        with tempfile.TemporaryDirectory() as tmp:
            cache = TokenCache(Path(tmp) / "tokens.json")
            cred_hash = make_credential_hash(api_key="sk_live_TEST123", api_base_url="https://api.octopus.energy/v1")
            cache.set(cred_hash, "cached-jwt-token", expires_at=9999999999.0)

            mock_urlopen.return_value = _make_http_response({"data": {"viewer": {"email": "user@example.com"}}})
            client = OctopusApiClient(api_key="sk_live_TEST123", token_cache=cache)
            data = client._graphql("query { viewer { email } }")
            self.assertEqual(data["viewer"]["email"], "user@example.com")
            self.assertEqual(mock_urlopen.call_count, 1)
            self.assertEqual(mock_urlopen.call_args[0][0].headers["Authorization"], "JWT cached-jwt-token")

            # Expired JWT error clears cache and retries
            mock_urlopen.reset_mock()
            mock_urlopen.side_effect = [
                _make_http_response({"errors": [{"message": "KT-CT-1124 expired"}]}),
                _make_http_response({"data": {"obtainKrakenToken": {"token": "fresh-jwt"}}}),
                _make_http_response({"data": {"viewer": {"email": "user@example.com"}}}),
            ]
            data2 = client._graphql("query { viewer { email } }")
            self.assertEqual(data2["viewer"]["email"], "user@example.com")
            self.assertEqual(cache.get(cred_hash), "fresh-jwt")


if __name__ == "__main__":
    unittest.main()
