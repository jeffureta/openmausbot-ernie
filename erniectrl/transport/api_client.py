"""Octopus Energy REST v1 + Kraken GraphQL client using Python stdlib urllib.request."""

from __future__ import annotations

import base64
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Optional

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


class OctopusApiClient:
    """HTTP client for Octopus Energy REST v1 and Kraken GraphQL APIs."""

    REST_BASE = "https://api.octopus.energy/v1"
    GRAPHQL_URL = "https://api.octopus.energy/v1/graphql/"

    def __init__(
        self,
        api_key: str,
        account_number: str = "",
        timeout_seconds: float = 15.0,
        max_retries: int = 2,
    ) -> None:
        self._api_key = api_key
        self._account_number = account_number
        self._timeout = timeout_seconds
        self._max_retries = max(1, max_retries)
        self._jwt_token: Optional[str] = None
        self._account_cache: dict[str, dict[str, Any]] = {}

    def _basic_auth_header(self) -> str:
        if not self._api_key:
            raise AuthError("Octopus API key is required for REST requests.")
        token = base64.b64encode(f"{self._api_key}:".encode("utf-8")).decode("ascii")
        return f"Basic {token}"

    def _request_json(
        self,
        url: str,
        method: str = "GET",
        headers: Optional[dict[str, str]] = None,
        body: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        req_headers = {"Accept": "application/json"}
        if headers:
            req_headers.update(headers)
        data: Optional[bytes] = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/json")

        last_err: Optional[Exception] = None
        for attempt in range(self._max_retries):
            req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                    raw = resp.read().decode("utf-8")
                    return json.loads(raw) if raw else {}
            except urllib.error.HTTPError as exc:
                if exc.code in (401, 403):
                    raise AuthError(f"Octopus API authentication failed (HTTP {exc.code}).") from exc
                if exc.code in (429, 500, 502, 503, 504) and attempt + 1 < self._max_retries:
                    time.sleep(0.2 * (attempt + 1))
                    last_err = exc
                    continue
                raise TransportError(f"Octopus API HTTP {exc.code} for {url}") from exc
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
                last_err = exc
                if attempt + 1 < self._max_retries:
                    time.sleep(0.2 * (attempt + 1))
                    continue
                raise TransportError(f"Octopus API request failed: {exc}") from exc

        raise TransportError(f"Octopus API request failed after retries: {last_err}")

    def _get_jwt_token(self) -> str:
        if self._jwt_token:
            return self._jwt_token
        if not self._api_key:
            raise AuthError("Octopus API key is required to obtain Kraken JWT.")
        query = (
            "mutation ObtainToken($apiKey: String!) { "
            "obtainKrakenToken(input: {APIKey: $apiKey}) { token } }"
        )
        payload = self._request_json(
            self.GRAPHQL_URL,
            method="POST",
            body={"query": query, "variables": {"apiKey": self._api_key}},
        )
        token = (
            payload.get("data", {})
            .get("obtainKrakenToken", {})
            .get("token")
        )
        if not token:
            raise AuthError("Failed to obtain Kraken JWT token.")
        self._jwt_token = str(token)
        return self._jwt_token

    def _graphql(self, query: str, variables: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        token = self._get_jwt_token()
        payload = self._request_json(
            self.GRAPHQL_URL,
            method="POST",
            headers={"Authorization": f"JWT {token}"},
            body={"query": query, "variables": variables or {}},
        )
        if payload.get("errors"):
            raise TransportError(f"Kraken GraphQL error: {payload['errors']}")
        return payload.get("data", {})

    def _fetch_account_raw(self, account_number: str) -> dict[str, Any]:
        acct = account_number or self._account_number
        if not acct:
            raise AuthError("Octopus account number is required.")
        if acct not in self._account_cache:
            url = f"{self.REST_BASE}/accounts/{urllib.parse.quote(acct)}/"
            self._account_cache[acct] = self._request_json(
                url, headers={"Authorization": self._basic_auth_header()}
            )
        return self._account_cache[acct]

    def get_account(self, account_number: str) -> AccountSnapshot:
        raw = self._fetch_account_raw(account_number)
        balance_pence = int(raw.get("balance", 0))
        return AccountSnapshot(
            account_number=str(raw.get("number", account_number)),
            balance_pence=balance_pence,
            status="active",
            holder_name="",
        )

    def list_meter_points(self, account_number: str) -> list[MeterPoint]:
        raw = self._fetch_account_raw(account_number)
        meters: list[MeterPoint] = []
        for prop in raw.get("properties", []):
            for ep in prop.get("electricity_meter_points", []):
                serial = ""
                if ep.get("meters"):
                    serial = str(ep["meters"][0].get("serial_number", ""))
                meters.append(
                    MeterPoint(
                        meter_id=str(ep.get("mpan", "")),
                        fuel_type=FuelType.ELECTRICITY,
                        serial_number=serial,
                        is_smart=True,
                        account_number=account_number,
                    )
                )
            for gp in prop.get("gas_meter_points", []):
                serial = ""
                if gp.get("meters"):
                    serial = str(gp["meters"][0].get("serial_number", ""))
                meters.append(
                    MeterPoint(
                        meter_id=str(gp.get("mprn", "")),
                        fuel_type=FuelType.GAS,
                        serial_number=serial,
                        is_smart=True,
                        account_number=account_number,
                    )
                )
        return meters

    def get_consumption(
        self,
        meter_id: str,
        fuel_type: FuelType,
        limit: int = 48,
        serial_number: str = "",
    ) -> list[ConsumptionInterval]:
        fuel_path = "electricity-meter-points" if fuel_type == FuelType.ELECTRICITY else "gas-meter-points"
        if not serial_number and self._account_number:
            for m in self.list_meter_points(self._account_number):
                if m.meter_id == meter_id:
                    serial_number = m.serial_number
                    break
        url = (
            f"{self.REST_BASE}/{fuel_path}/{urllib.parse.quote(meter_id)}"
            f"/meters/{urllib.parse.quote(serial_number)}/consumption/?page_size={int(limit)}"
        )
        data = self._request_json(url, headers={"Authorization": self._basic_auth_header()})
        return [
            ConsumptionInterval(
                meter_id=meter_id,
                fuel_type=fuel_type,
                start_at=str(item.get("interval_start", "")),
                end_at=str(item.get("interval_end", "")),
                kwh=float(item.get("consumption", 0.0)),
            )
            for item in data.get("results", [])[:limit]
        ]

    def get_tariffs(self, account_number: str) -> list[TariffAgreement]:
        raw = self._fetch_account_raw(account_number)
        tariffs: list[TariffAgreement] = []
        for prop in raw.get("properties", []):
            for ep in prop.get("electricity_meter_points", []):
                for ag in ep.get("agreements", []):
                    tariffs.append(
                        TariffAgreement(
                            tariff_code=str(ag.get("tariff_code", "")),
                            display_name=str(ag.get("tariff_code", "")),
                            fuel_type=FuelType.ELECTRICITY,
                            unit_rate_pence=0.0,
                            standing_charge_pence=0.0,
                            valid_from=str(ag.get("valid_from", "")),
                            valid_to=str(ag.get("valid_to") or ""),
                        )
                    )
            for gp in prop.get("gas_meter_points", []):
                for ag in gp.get("agreements", []):
                    tariffs.append(
                        TariffAgreement(
                            tariff_code=str(ag.get("tariff_code", "")),
                            display_name=str(ag.get("tariff_code", "")),
                            fuel_type=FuelType.GAS,
                            unit_rate_pence=0.0,
                            standing_charge_pence=0.0,
                            valid_from=str(ag.get("valid_from", "")),
                            valid_to=str(ag.get("valid_to") or ""),
                        )
                    )
        return tariffs

    def get_bills(self, account_number: str) -> list[BillStatement]:
        query = (
            "query Bills($accountNumber: String!) { "
            "account(accountNumber: $accountNumber) { "
            "bills(first: 12) { edges { node { id issuedDate fromDate toDate totalCharges } } } } }"
        )
        data = self._graphql(query, {"accountNumber": account_number})
        edges = (
            data.get("account", {})
            .get("bills", {})
            .get("edges", [])
        )
        bills: list[BillStatement] = []
        for edge in edges:
            node = edge.get("node", {})
            bills.append(
                BillStatement(
                    statement_id=str(node.get("id", "")),
                    account_number=account_number,
                    period_start=str(node.get("fromDate", "")),
                    period_end=str(node.get("toDate", "")),
                    amount_pence=int(node.get("totalCharges", 0)),
                    issued_at=str(node.get("issuedDate", "")),
                )
            )
        return bills

    def get_autopay(self, account_number: str) -> AutoPaySchedule:
        query = (
            "query DirectDebit($accountNumber: String!) { "
            "account(accountNumber: $accountNumber) { "
            "directDebit { amount paymentDay isActive } } }"
        )
        data = self._graphql(query, {"accountNumber": account_number})
        dd = data.get("account", {}).get("directDebit", {})
        return AutoPaySchedule(
            account_number=account_number,
            amount_pence=int(dd.get("amount", 0)),
            collection_day=int(dd.get("paymentDay", 1)),
            is_active=bool(dd.get("isActive", True)),
        )

    def get_perks(self, account_number: str) -> list[PerkOffer]:
        query = (
            "query SavingSessions($accountNumber: String!) { "
            "savingSessions(accountNumber: $accountNumber) { "
            "events { id code startAt endAt rewardPerKwhInOctoPoints } } }"
        )
        data = self._graphql(query, {"accountNumber": account_number})
        events = data.get("savingSessions", {}).get("events", [])
        return [
            PerkOffer(
                perk_id=str(ev.get("id", "")),
                title=f"Saving Session {ev.get('code', '')}".strip(),
                description=f"{ev.get('rewardPerKwhInOctoPoints', 0)} Octopoints/kWh",
                is_claimed=False,
                expires_at=str(ev.get("startAt", "")),
            )
            for ev in events
        ]

    def execute_mutation(
        self,
        mutation_type: MutationType,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        if mutation_type == MutationType.METER_READING:
            query = (
                "mutation SubmitReading($input: CreateMeterReadingInput!) { "
                "createMeterReading(input: $input) { reading { id } } }"
            )
            data = self._graphql(query, {"input": payload})
            return {"status": "submitted", "data": data}
        if mutation_type == MutationType.PERK_OPT_IN:
            query = (
                "mutation JoinSavingSession($accountNumber: String!, $eventId: ID!) { "
                "joinSavingSessionsEvent(input: {accountNumber: $accountNumber, eventId: $eventId}) { "
                "possibleErrors { message } } }"
            )
            data = self._graphql(
                query,
                {
                    "accountNumber": payload.get("account_number", self._account_number),
                    "eventId": payload.get("perk_id", ""),
                },
            )
            errors = data.get("joinSavingSessionsEvent", {}).get("possibleErrors", [])
            if errors:
                raise TransportError(f"Saving Session opt-in failed: {errors}")
            return {"status": "opted_in", "opted_in": True, "perk_id": payload.get("perk_id", "")}
        raise TransportError(f"Mutation {mutation_type.value} is not supported via API.")
