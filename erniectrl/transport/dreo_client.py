"""Dreo Cloud API (EU/UK) and offline mock transports for DR-HSH004S heaters."""

from __future__ import annotations

import hashlib
import json
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from typing import Any, Optional

from erniectrl.models import AuthError, DreoHeater, NotFoundError, TransportError

DREO_REGION_URLS = {
    "EU": "https://app-api-eu.dreo-tech.com",
    "US": "https://app-api-us.dreo-tech.com",
    "UK": "https://app-api-eu.dreo-tech.com",
}

HEATER_MODEL_PREFIXES = ("DR-HSH",)


class BaseDreoTransport(ABC):
    """Abstract interface for controlling Dreo smart heaters."""

    @abstractmethod
    def list_heaters(self) -> list[DreoHeater]:
        """Return all Dreo smart heaters linked to the account."""

    @abstractmethod
    def get_heater(self, device_sn: str) -> DreoHeater:
        """Return current state of a single Dreo heater by serial number."""

    @abstractmethod
    def set_heater_power(self, device_sn: str, *, power_on: bool) -> DreoHeater:
        """Turn a Dreo heater on or off."""

    @abstractmethod
    def restore_heater(
        self,
        device_sn: str,
        *,
        mode: str,
        target_temp_c: int,
        heat_level: int,
    ) -> DreoHeater:
        """Turn a Dreo heater back on and restore its pre-session mode and temperature."""


class MockDreoTransport(BaseDreoTransport):
    """In-memory mock transport with two default Dreo Atom One S (DR-HSH004S) heaters."""

    def __init__(self, heaters: Optional[list[DreoHeater]] = None) -> None:
        default_heaters = heaters or [
            DreoHeater(
                device_sn="DR-HSH004S-MOCK-01",
                name="Living Room Dreo",
                model="DR-HSH004S",
                power_on=True,
                mode="eco",
                target_temp_c=21,
                heat_level=2,
                is_online=True,
            ),
            DreoHeater(
                device_sn="DR-HSH004S-MOCK-02",
                name="Bedroom Dreo",
                model="DR-HSH004S",
                power_on=False,
                mode="eco",
                target_temp_c=19,
                heat_level=1,
                is_online=True,
            ),
        ]
        self._heaters: dict[str, DreoHeater] = {h.device_sn: h for h in default_heaters}

    def list_heaters(self) -> list[DreoHeater]:
        return [
            DreoHeater(**h.__dict__)
            for h in self._heaters.values()
        ]

    def get_heater(self, device_sn: str) -> DreoHeater:
        if device_sn not in self._heaters:
            raise NotFoundError(f"Dreo heater not found: {device_sn}")
        return DreoHeater(**self._heaters[device_sn].__dict__)

    def set_heater_power(self, device_sn: str, *, power_on: bool) -> DreoHeater:
        if device_sn not in self._heaters:
            raise NotFoundError(f"Dreo heater not found: {device_sn}")
        self._heaters[device_sn].power_on = power_on
        return self.get_heater(device_sn)

    def restore_heater(
        self,
        device_sn: str,
        *,
        mode: str,
        target_temp_c: int,
        heat_level: int,
    ) -> DreoHeater:
        if device_sn not in self._heaters:
            raise NotFoundError(f"Dreo heater not found: {device_sn}")
        heater = self._heaters[device_sn]
        heater.power_on = True
        heater.mode = mode
        heater.target_temp_c = target_temp_c
        heater.heat_level = heat_level
        return self.get_heater(device_sn)


class DreoCloudTransport(BaseDreoTransport):
    """Stdlib-only Dreo Cloud API client for EU/UK DR-HSH004S heaters."""

    def __init__(
        self,
        *,
        email: str = "",
        password: str = "",
        access_token: str = "",
        region: str = "EU",
        timeout_seconds: float = 10.0,
    ) -> None:
        self.email = email
        self.password = password
        self.access_token = access_token
        self.region = region.upper()
        self.base_url = DREO_REGION_URLS.get(self.region, DREO_REGION_URLS["EU"])
        self.timeout_seconds = timeout_seconds

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: Optional[dict[str, Any]] = None,
        authenticated: bool = True,
    ) -> dict[str, Any]:
        headers = {
            "Content-Type": "application/json; charset=UTF-8",
            "Accept": "application/json",
            "User-Agent": "erniectrl/0.1.0",
        }
        if authenticated:
            if not self.access_token:
                self._login()
            headers["Authorization"] = f"Bearer {self.access_token}"

        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=data,
            headers=headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
                raw = resp.read().decode("utf-8")
                payload = json.loads(raw)
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                raise AuthError(f"Dreo API auth failed (HTTP {exc.code})") from exc
            raise TransportError(f"Dreo API HTTP error {exc.code}") from exc
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise TransportError(f"Dreo API request failed: {exc}") from exc

        code = payload.get("code", 0)
        if code in (401, 403) or str(code) == "1001":
            raise AuthError(f"Dreo authentication error: {payload.get('msg', 'unauthorized')}")
        if code != 0:
            raise TransportError(f"Dreo API error (code={code}): {payload.get('msg', 'unknown')}")
        return payload

    def _login(self) -> str:
        if not self.email or not self.password:
            raise AuthError("Dreo credentials not configured (set dreo_email and ERNIE_DREO_PASSWORD).")
        password_md5 = hashlib.md5(self.password.encode("utf-8")).hexdigest()
        payload = self._request(
            "POST",
            "/api/oauth/login",
            body={
                "email": self.email,
                "encrypt": "ciphertext",
                "password": password_md5,
                "scope": "all",
            },
            authenticated=False,
        )
        token = str(payload.get("data", {}).get("access_token") or "")
        if not token:
            raise AuthError("Dreo login succeeded but returned no access_token.")
        self.access_token = token
        return token

    @staticmethod
    def _parse_heater(item: dict[str, Any]) -> DreoHeater:
        status = item.get("status") or {}
        raw_mode = str(status.get("mode") or "eco").lower()
        mode_map = {
            "hotair": "power_heat",
            "power_heat": "power_heat",
            "eco": "eco",
            "coolair": "fan_only",
            "fan_only": "fan_only",
        }
        return DreoHeater(
            device_sn=str(item.get("sn") or ""),
            name=str(item.get("deviceName") or item.get("sn") or "Dreo Heater"),
            model=str(item.get("model") or "DR-HSH004S"),
            power_on=bool(status.get("poweron", False)),
            mode=mode_map.get(raw_mode, raw_mode),
            target_temp_c=int(status.get("ecolevel") or 21),
            heat_level=int(status.get("htalevel") or 2),
            is_online=bool(status.get("connected", True)),
        )

    def list_heaters(self) -> list[DreoHeater]:
        payload = self._request("GET", "/api/v2/user-device/device/list")
        items = payload.get("data", {}).get("list") or []
        heaters: list[DreoHeater] = []
        for item in items:
            model = str(item.get("model") or "")
            if model.startswith(HEATER_MODEL_PREFIXES):
                heaters.append(self._parse_heater(item))
        return heaters

    def get_heater(self, device_sn: str) -> DreoHeater:
        for heater in self.list_heaters():
            if heater.device_sn == device_sn:
                return heater
        raise NotFoundError(f"Dreo heater not found: {device_sn}")

    def set_heater_power(self, device_sn: str, *, power_on: bool) -> DreoHeater:
        self._request(
            "POST",
            "/api/v2/user-device/device/control",
            body={
                "devicesn": device_sn,
                "desired": {"poweron": power_on},
            },
        )
        return self.get_heater(device_sn)

    def restore_heater(
        self,
        device_sn: str,
        *,
        mode: str,
        target_temp_c: int,
        heat_level: int,
    ) -> DreoHeater:
        dreo_mode = {
            "power_heat": "hotair",
            "eco": "eco",
            "fan_only": "coolair",
        }.get(mode, mode)
        self._request(
            "POST",
            "/api/v2/user-device/device/control",
            body={
                "devicesn": device_sn,
                "desired": {
                    "poweron": True,
                    "mode": dreo_mode,
                    "ecolevel": target_temp_c,
                    "htalevel": heat_level,
                },
            },
        )
        return self.get_heater(device_sn)
