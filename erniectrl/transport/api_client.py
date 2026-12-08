"""Octopus Energy REST v1 + Kraken GraphQL client using Python stdlib urllib.request."""

from __future__ import annotations

import base64
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Optional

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
from erniectrl.transport.redactor import PiiRedactor
from erniectrl.transport.token_cache import TokenCache, make_credential_hash


class OctopusApiClient:
    """HTTP client for Octopus Energy REST v1 and Kraken GraphQL APIs."""

    REST_BASE = "https://api.octopus.energy/v1"
    GRAPHQL_URL = "https://api.octopus.energy/v1/graphql/"
    BACKEND_GRAPHQL_URL = "https://api.backend.octopus.energy/v1/graphql/"

    def __init__(
        self,
        api_key: str = "",
        account_number: str = "",
        email: str = "",
        password: str = "",
        refresh_token: str = "",
        on_token_refresh: Optional[Callable[[str], None]] = None,
        timeout_seconds: float = 15.0,
        max_retries: int = 2,
        graphql_executor: Optional[Callable[[str, dict[str, Any]], dict[str, Any]]] = None,
        api_base_url: str = "",
        electricity_mpan: str = "",
        electricity_serial: str = "",
        gas_mprn: str = "",
        gas_serial: str = "",
        backend_graphql_url: str = "",
        token_cache: Optional[TokenCache] = None,
    ) -> None:
        self._api_key = api_key
        self._account_number = account_number
        self._email = email
        self._password = password
        self._refresh_token = refresh_token
        self._on_token_refresh = on_token_refresh
        self._timeout = timeout_seconds
        self._max_retries = max(1, max_retries)
        self._graphql_executor = graphql_executor
        self._rest_base = (api_base_url or self.REST_BASE).rstrip("/")
        self._graphql_url = f"{self._rest_base}/graphql/"
        self._backend_graphql_url = backend_graphql_url or self.BACKEND_GRAPHQL_URL
        self._electricity_mpan = electricity_mpan
        self._electricity_serial = electricity_serial
        self._gas_mprn = gas_mprn
        self._gas_serial = gas_serial
        self._jwt_token: Optional[str] = None
        self._account_cache: dict[str, dict[str, Any]] = {}
        self._graphql_account_cache: dict[str, dict[str, Any]] = {}
        self._token_cache = token_cache
        self._lock = threading.RLock()

    @property
    def has_api_credentials(self) -> bool:
        return bool(self._api_key or self._refresh_token or (self._email and self._password))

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
                if exc.code in (429, 500, 502, 503, 504) and attempt + 1 < self._max_retries:
                    time.sleep(0.2 * (attempt + 1))
                    last_err = exc
                    continue
                snippet = ""
                try:
                    raw_body = exc.read()
                    if raw_body:
                        decoded = raw_body.decode("utf-8", errors="replace")[:500]
                        snippet = PiiRedactor().redact(decoded).strip()
                except Exception:
                    snippet = ""
                if exc.code in (401, 403):
                    detail = f" ({snippet})" if snippet else ""
                    raise AuthError(f"Octopus API authentication failed (HTTP {exc.code}){detail}.") from exc
                detail = f": {snippet}" if snippet else ""
                raise TransportError(f"Octopus API HTTP {exc.code} for {url}{detail}") from exc
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
                last_err = exc
                if attempt + 1 < self._max_retries:
                    time.sleep(0.2 * (attempt + 1))
                    continue
                raise TransportError(f"Octopus API request failed: {exc}") from exc

        raise TransportError(f"Octopus API request failed after retries: {last_err}")

    def authenticate_with_password(self, email: str, password: str) -> dict[str, str]:
        """Authenticate with Octopus email + password via Kraken GraphQL."""
        query = (
            "mutation ObtainKrakenToken($input: ObtainJSONWebTokenInput!) { "
            "obtainKrakenToken(input: $input) { token refreshToken refreshExpiresIn } }"
        )
        payload = self._request_json(
            self._graphql_url,
            method="POST",
            body={"query": query, "variables": {"input": {"email": email, "password": password}}},
        )
        if payload.get("errors"):
            err_text = str(payload["errors"])
            hint = ""
            if "captchaResponse" in err_text or "KT-CT-1161" in err_text:
                hint = (
                    " Octopus requires CAPTCHA for password login; "
                    "use 'erniectrl auth configure --account <num> --api-key <key>' instead."
                )
            raise AuthError(f"Octopus password authentication failed: {payload['errors']}.{hint}")
        token_data = payload.get("data", {}).get("obtainKrakenToken") or {}
        token = str(token_data.get("token") or "")
        refresh_token = str(token_data.get("refreshToken") or "")
        if not token:
            raise AuthError("Failed to obtain Kraken JWT token with email and password.")
        self._jwt_token = token
        self._refresh_token = refresh_token
        self._email = email
        if self._on_token_refresh and refresh_token:
            self._on_token_refresh(refresh_token)
        return {"token": token, "refresh_token": refresh_token}

    def _obtain_jwt_with_api_key(self) -> str:
        query = (
            "mutation ObtainToken($apiKey: String!) { "
            "obtainKrakenToken(input: {APIKey: $apiKey}) { token } }"
        )
        payload = self._request_json(
            self._graphql_url,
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

    def _credential_hash(self) -> str:
        return make_credential_hash(
            api_key=self._api_key,
            refresh_token=self._refresh_token,
            email=self._email,
            api_base_url=self._rest_base,
        )

    def _clear_jwt_cache(self) -> None:
        with self._lock:
            self._jwt_token = None
            if self._token_cache is not None:
                self._token_cache.clear()

    def _get_jwt_token(self) -> str:
        with self._lock:
            if self._jwt_token:
                return self._jwt_token
            cred_hash = self._credential_hash()
            if self._token_cache is not None:
                cached = self._token_cache.get(cred_hash)
                if cached:
                    self._jwt_token = cached
                    return cached

            token: Optional[str] = None
            if self._api_key:
                token = self._obtain_jwt_with_api_key()
            elif self._refresh_token:
                query = (
                    "mutation RefreshKrakenToken($refreshToken: String!) { "
                    "obtainKrakenToken(input: {refreshToken: $refreshToken}) { token refreshToken } }"
                )
                try:
                    payload = self._request_json(
                        self._graphql_url,
                        method="POST",
                        body={"query": query, "variables": {"refreshToken": self._refresh_token}},
                    )
                except (AuthError, TransportError) as exc:
                    raise AuthError(f"Octopus refresh token failed: {exc}") from exc
                if payload.get("errors"):
                    raise AuthError(f"Octopus refresh token failed: {payload['errors']}")
                token_data = payload.get("data", {}).get("obtainKrakenToken") or {}
                token = str(token_data.get("token") or "")
                if not token:
                    raise AuthError("Failed to refresh Kraken JWT token.")
                self._jwt_token = token
                new_refresh = str(token_data.get("refreshToken") or "")
                if new_refresh:
                    self._refresh_token = new_refresh
                    if self._on_token_refresh:
                        self._on_token_refresh(new_refresh)
            elif self._email and self._password:
                token = self.authenticate_with_password(self._email, self._password)["token"]
            else:
                raise AuthError("Octopus credentials (API key, refresh token, or email/password) are required.")

            if token and self._token_cache is not None:
                self._token_cache.set(cred_hash, token)
            return token

    @staticmethod
    def _is_jwt_expired_error(errors: Any) -> bool:
        text = json.dumps(errors).lower()
        return any(marker in text for marker in ("kt-ct-1124", "expired", "invalid jwt"))

    def _graphql(
        self,
        query: str,
        variables: Optional[dict[str, Any]] = None,
        *,
        url: Optional[str] = None,
        auth_scheme: str = "JWT ",
    ) -> dict[str, Any]:
        if self._graphql_executor is not None:
            return self._graphql_executor(query, variables or {})
        target_url = url or self._graphql_url
        for attempt in range(2):
            token = self._get_jwt_token()
            try:
                payload = self._request_json(
                    target_url,
                    method="POST",
                    headers={"Authorization": f"{auth_scheme}{token}"},
                    body={"query": query, "variables": variables or {}},
                )
            except AuthError:
                if attempt == 0:
                    self._clear_jwt_cache()
                    continue
                raise
            if payload.get("errors"):
                if attempt == 0 and self._is_jwt_expired_error(payload["errors"]):
                    self._clear_jwt_cache()
                    continue
                raise TransportError(f"Kraken GraphQL error: {payload['errors']}")
            return payload.get("data", {})
        raise TransportError("Kraken GraphQL request failed after JWT refresh.")

    def _backend_graphql(
        self,
        query: str,
        variables: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        return self._graphql(
            query,
            variables,
            url=self._backend_graphql_url,
            auth_scheme="",
        )

    def discover_accounts(self) -> list[str]:
        """Discover account numbers associated with the authenticated viewer."""
        query = "query ViewerAccounts { viewer { accounts { number } } }"
        data = self._graphql(query)
        accounts = data.get("viewer", {}).get("accounts", [])
        return [str(a["number"]) for a in accounts if isinstance(a, dict) and a.get("number")]

    def _fetch_account_graphql(self, account_number: str) -> dict[str, Any]:
        acct = account_number or self._account_number
        if not acct:
            raise AuthError("Octopus account number is required.")
        with self._lock:
            if acct in self._graphql_account_cache:
                return self._graphql_account_cache[acct]
        query = (
            "query AccountDetails($accountNumber: String!) { "
            "account(accountNumber: $accountNumber) { "
            "number balance status "
            "properties { "
            "electricityMeterPoints { mpan meters { serialNumber } "
            "agreements { tariff { "
            "... on StandardTariff { tariffCode displayName } "
            "... on HalfHourlyTariff { tariffCode displayName } "
            "... on DayNightTariff { tariffCode displayName } "
            "... on ThreeRateTariff { tariffCode displayName } "
            "} validFrom validTo } } "
            "gasMeterPoints { mprn meters { serialNumber } "
            "agreements { tariff { "
            "... on StandardTariff { tariffCode displayName } "
            "} validFrom validTo } } "
            "} } }"
        )
        data = self._graphql(query, {"accountNumber": acct})
        account_data = data.get("account") or {}
        with self._lock:
            self._graphql_account_cache[acct] = account_data
            return self._graphql_account_cache[acct]

    def _fetch_account_raw(self, account_number: str) -> dict[str, Any]:
        acct = account_number or self._account_number
        if not acct:
            raise AuthError("Octopus account number is required.")
        with self._lock:
            if acct in self._account_cache:
                return self._account_cache[acct]
        url = f"{self._rest_base}/accounts/{urllib.parse.quote(acct)}/"
        account_data = self._request_json(
            url, headers={"Authorization": self._basic_auth_header()}
        )
        with self._lock:
            self._account_cache[acct] = account_data
            return self._account_cache[acct]

    def get_account(self, account_number: str) -> AccountSnapshot:
        if not self._api_key:
            raw = self._fetch_account_graphql(account_number)
            status = str(raw.get("status") or "active").lower()
            return AccountSnapshot(
                account_number=str(raw.get("number") or account_number),
                balance_pence=int(raw.get("balance") or 0),
                status=status,
                holder_name="",
            )
        raw = self._fetch_account_raw(account_number)
        balance_pence = int(raw.get("balance", 0))
        return AccountSnapshot(
            account_number=str(raw.get("number", account_number)),
            balance_pence=balance_pence,
            status="active",
            holder_name="",
        )

    def list_meter_points(self, account_number: str) -> list[MeterPoint]:
        meters: list[MeterPoint] = []
        try:
            if not self._api_key:
                raw = self._fetch_account_graphql(account_number)
                for prop in raw.get("properties", []):
                    for ep in prop.get("electricityMeterPoints", []):
                        serial = ""
                        if ep.get("meters"):
                            serial = str(ep["meters"][0].get("serialNumber", ""))
                        meters.append(
                            MeterPoint(
                                meter_id=str(ep.get("mpan", "")),
                                fuel_type=FuelType.ELECTRICITY,
                                serial_number=serial,
                                is_smart=True,
                                account_number=account_number,
                            )
                        )
                    for gp in prop.get("gasMeterPoints", []):
                        serial = ""
                        if gp.get("meters"):
                            serial = str(gp["meters"][0].get("serialNumber", ""))
                        meters.append(
                            MeterPoint(
                                meter_id=str(gp.get("mprn", "")),
                                fuel_type=FuelType.GAS,
                                serial_number=serial,
                                is_smart=True,
                                account_number=account_number,
                            )
                        )
            else:
                raw = self._fetch_account_raw(account_number)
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
        except TransportError:
            if not (self._electricity_mpan or self._gas_mprn):
                raise

        for m in meters:
            if not m.serial_number:
                if m.fuel_type == FuelType.ELECTRICITY and m.meter_id == self._electricity_mpan and self._electricity_serial:
                    m.serial_number = self._electricity_serial
                elif m.fuel_type == FuelType.GAS and m.meter_id == self._gas_mprn and self._gas_serial:
                    m.serial_number = self._gas_serial

        if self._electricity_mpan and not any(m.fuel_type == FuelType.ELECTRICITY for m in meters):
            meters.append(
                MeterPoint(
                    meter_id=self._electricity_mpan,
                    fuel_type=FuelType.ELECTRICITY,
                    serial_number=self._electricity_serial,
                    is_smart=True,
                    account_number=account_number,
                )
            )
        if self._gas_mprn and not any(m.fuel_type == FuelType.GAS for m in meters):
            meters.append(
                MeterPoint(
                    meter_id=self._gas_mprn,
                    fuel_type=FuelType.GAS,
                    serial_number=self._gas_serial,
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
        period_from: Optional[str] = None,
    ) -> list[ConsumptionInterval]:
        if not self._api_key:
            return self._get_consumption_graphql(
                meter_id, fuel_type, limit=limit, period_from=period_from
            )
        fuel_path = "electricity-meter-points" if fuel_type == FuelType.ELECTRICITY else "gas-meter-points"
        if not serial_number:
            if meter_id == self._electricity_mpan and self._electricity_serial:
                serial_number = self._electricity_serial
            elif meter_id == self._gas_mprn and self._gas_serial:
                serial_number = self._gas_serial
        if not serial_number and self._account_number:
            for m in self.list_meter_points(self._account_number):
                if m.meter_id == meter_id:
                    serial_number = m.serial_number
                    break
        url = (
            f"{self._rest_base}/{fuel_path}/{urllib.parse.quote(meter_id)}"
            f"/meters/{urllib.parse.quote(serial_number)}/consumption/?page_size={int(limit)}"
        )
        if period_from:
            url += f"&period_from={urllib.parse.quote(period_from)}"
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

    def _get_consumption_graphql(
        self,
        meter_id: str,
        fuel_type: FuelType,
        limit: int = 48,
        period_from: Optional[str] = None,
    ) -> list[ConsumptionInterval]:
        acct = self._account_number
        if not acct:
            raise AuthError("Octopus account number is required for GraphQL consumption.")
        point_field = "electricityMeterPoints" if fuel_type == FuelType.ELECTRICITY else "gasMeterPoints"
        id_field = "mpan" if fuel_type == FuelType.ELECTRICITY else "mprn"
        query = (
            "query Consumption($accountNumber: String!, $first: Int!) { "
            "account(accountNumber: $accountNumber) { "
            "properties { "
            f"{point_field} {{ {id_field} meters {{ serialNumber "
            "halfHourlyReadings(first: $first) { startAt endAt value } } } "
            "} } }"
        )
        data = self._graphql(query, {"accountNumber": acct, "first": int(limit)})
        intervals: list[ConsumptionInterval] = []
        for prop in data.get("account", {}).get("properties", []):
            for point in prop.get(point_field, []):
                if str(point.get(id_field, "")) != meter_id:
                    continue
                for meter in point.get("meters", []):
                    readings = meter.get("halfHourlyReadings") or meter.get("measurements") or []
                    for item in readings[:limit]:
                        start_at = str(item.get("startAt") or item.get("interval_start") or "")
                        if period_from and start_at < period_from:
                            continue
                        intervals.append(
                            ConsumptionInterval(
                                meter_id=meter_id,
                                fuel_type=fuel_type,
                                start_at=start_at,
                                end_at=str(item.get("endAt") or item.get("interval_end") or ""),
                                kwh=float(item.get("value") if item.get("value") is not None else item.get("consumption", 0.0)),
                            )
                        )
        return intervals[:limit]

    def get_tariffs(self, account_number: str) -> list[TariffAgreement]:
        if not self._api_key:
            raw = self._fetch_account_graphql(account_number)
            tariffs: list[TariffAgreement] = []
            for prop in raw.get("properties", []):
                for point_key, fuel in (
                    ("electricityMeterPoints", FuelType.ELECTRICITY),
                    ("gasMeterPoints", FuelType.GAS),
                ):
                    for point in prop.get(point_key, []):
                        for ag in point.get("agreements", []):
                            tariff = ag.get("tariff") or {}
                            code = str(tariff.get("tariffCode") or "")
                            name = str(tariff.get("displayName") or code)
                            tariffs.append(
                                TariffAgreement(
                                    tariff_code=code,
                                    display_name=name,
                                    fuel_type=fuel,
                                    unit_rate_pence=0.0,
                                    standing_charge_pence=0.0,
                                    valid_from=str(ag.get("validFrom") or ""),
                                    valid_to=str(ag.get("validTo") or ""),
                                )
                            )
            return tariffs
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
            "bills(first: 12) { edges { node { id issuedDate fromDate toDate "
            "... on StatementType { totalCharges { grossTotal } } "
            "... on InvoiceType { totalCharges { grossTotal } } "
            "} } } } }"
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
            raw_charges = node.get("totalCharges", 0)
            if isinstance(raw_charges, dict):
                amount_pence = int(raw_charges.get("grossTotal") or 0)
            else:
                amount_pence = int(raw_charges or 0)
            bills.append(
                BillStatement(
                    statement_id=str(node.get("id", "")),
                    account_number=account_number,
                    period_start=str(node.get("fromDate", "")),
                    period_end=str(node.get("toDate", "")),
                    amount_pence=amount_pence,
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
            "savingSessions { "
            "events { id code startAt endAt status rewardPerKwhInOctoPoints } "
            "account(accountNumber: $accountNumber) { "
            "hasJoinedCampaign joinedEvents { eventId } } } }"
        )
        try:
            data = self._backend_graphql(query, {"accountNumber": account_number})
        except TransportError as exc:
            if "savingSessions" in str(exc):
                return []
            raise
        ss = data.get("savingSessions", {}) or {}
        events = ss.get("events", []) or []
        account = ss.get("account", {}) or {}
        joined_ids = {
            str(je.get("eventId", ""))
            for je in (account.get("joinedEvents", []) or [])
            if isinstance(je, dict) and je.get("eventId") is not None
        }
        perks: list[PerkOffer] = []
        for ev in events:
            if not isinstance(ev, dict):
                continue
            if str(ev.get("status", "")).upper() == "DONE":
                continue
            event_id = str(ev.get("id", ""))
            code = str(ev.get("code") or event_id)
            perks.append(
                PerkOffer(
                    perk_id=code,
                    title=f"Saving Session {code}".strip(),
                    description=f"{ev.get('rewardPerKwhInOctoPoints', 0)} Octopoints/kWh",
                    is_claimed=event_id in joined_ids,
                    expires_at=str(ev.get("endAt") or ev.get("startAt") or ""),
                )
            )
        return perks

    @staticmethod
    def _raise_saving_session_error(errors: Any, event_code: str) -> None:
        raw = PiiRedactor().redact(str(errors))
        lower = raw.lower()
        if "oe-1305" in lower or "not found" in lower:
            raise NotFoundError(f"Saving session '{event_code}' not found: {raw}")
        if "campaign" in lower or "not enrolled" in lower or "not joined" in lower:
            raise ValidationError(
                f"Account is not enrolled in the Saving Sessions campaign: {raw}"
            )
        if "kt-gb-5117" in lower or "already" in lower or "ineligible" in lower:
            raise ValidationError(
                f"Cannot opt in to Saving Session '{event_code}': {raw}"
            )
        raise ValidationError(f"Saving Session opt-in failed for '{event_code}': {raw}")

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
            event_code = str(payload.get("perk_id", ""))
            query = (
                "mutation JoinSavingSession($accountNumber: String!, $eventCode: String!) { "
                "joinSavingSessionsEvent(input: {accountNumber: $accountNumber, eventCode: $eventCode}) { "
                "joinedEventCodes joinedEvent { eventId startAt endAt eventStatus } } }"
            )
            try:
                data = self._backend_graphql(
                    query,
                    {
                        "accountNumber": payload.get("account_number", self._account_number),
                        "eventCode": event_code,
                    },
                )
            except TransportError as exc:
                self._raise_saving_session_error(str(exc), event_code)
            joined = data.get("joinSavingSessionsEvent", {}) or {}
            joined_codes = [str(c) for c in (joined.get("joinedEventCodes", []) or [])]
            return {
                "status": "opted_in",
                "opted_in": True,
                "perk_id": event_code,
                "joined_event_codes": joined_codes,
            }
        raise TransportError(f"Mutation {mutation_type.value} is not supported via API.")
