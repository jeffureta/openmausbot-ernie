"""HybridOctopusTransport routing reads & API mutations to API and web-only actions to Playwright."""

from __future__ import annotations

from typing import Any, Optional

from erniectrl.models import (
    AccountSnapshot,
    AutoPaySchedule,
    BillStatement,
    ConsumptionInterval,
    FuelType,
    MeterPoint,
    MutationType,
    PerkOffer,
    TariffAgreement,
)
from erniectrl.transport.api_client import OctopusApiClient
from erniectrl.transport.playwright_driver import PlaywrightFallbackDriver


class HybridOctopusTransport:
    """Routes reads and API-supported mutations to OctopusApiClient, web-only actions to Playwright."""

    _API_MUTATIONS = {
        MutationType.METER_READING,
        MutationType.PERK_OPT_IN,
    }

    def __init__(
        self,
        api_client: OctopusApiClient,
        browser_driver: Optional[PlaywrightFallbackDriver] = None,
    ) -> None:
        self._api = api_client
        self._browser = browser_driver or PlaywrightFallbackDriver()

    def get_account(self, account_number: str) -> AccountSnapshot:
        return self._api.get_account(account_number)

    def list_meter_points(self, account_number: str) -> list[MeterPoint]:
        return self._api.list_meter_points(account_number)

    def get_consumption(
        self,
        meter_id: str,
        fuel_type: FuelType,
        limit: int = 48,
    ) -> list[ConsumptionInterval]:
        return self._api.get_consumption(meter_id, fuel_type, limit=limit)

    def get_tariffs(self, account_number: str) -> list[TariffAgreement]:
        return self._api.get_tariffs(account_number)

    def get_bills(self, account_number: str) -> list[BillStatement]:
        return self._api.get_bills(account_number)

    def get_autopay(self, account_number: str) -> AutoPaySchedule:
        return self._api.get_autopay(account_number)

    def get_perks(self, account_number: str) -> list[PerkOffer]:
        return self._api.get_perks(account_number)

    def execute_mutation(
        self,
        mutation_type: MutationType,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        if mutation_type in self._API_MUTATIONS:
            return self._api.execute_mutation(mutation_type, payload)
        return self._browser.execute_mutation(mutation_type, payload)
