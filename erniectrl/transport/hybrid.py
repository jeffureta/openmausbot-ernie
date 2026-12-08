"""HybridOctopusTransport routing reads & API mutations to API and web-only actions to Playwright."""

from __future__ import annotations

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

    def _browser_api_client(self, account_number: str = "") -> OctopusApiClient:
        return OctopusApiClient(
            account_number=account_number or self._api._account_number,
            graphql_executor=self._browser.graphql,
            api_base_url=self._api._rest_base,
            electricity_mpan=self._api._electricity_mpan,
            electricity_serial=self._api._electricity_serial,
            gas_mprn=self._api._gas_mprn,
            gas_serial=self._api._gas_serial,
        )

    def _call_api_or_browser(self, method_name: str, *args: Any, **kwargs: Any) -> Any:
        if self._api.has_api_credentials:
            try:
                return getattr(self._api, method_name)(*args, **kwargs)
            except AuthError:
                return getattr(self._browser_api_client(), method_name)(*args, **kwargs)
        return getattr(self._browser_api_client(), method_name)(*args, **kwargs)

    def discover_accounts(self) -> list[str]:
        return self._call_api_or_browser("discover_accounts")

    def get_account(self, account_number: str) -> AccountSnapshot:
        return self._call_api_or_browser("get_account", account_number)

    def list_meter_points(self, account_number: str) -> list[MeterPoint]:
        return self._call_api_or_browser("list_meter_points", account_number)

    def get_consumption(
        self,
        meter_id: str,
        fuel_type: FuelType,
        limit: int = 48,
        period_from: Optional[str] = None,
    ) -> list[ConsumptionInterval]:
        return self._call_api_or_browser(
            "get_consumption",
            meter_id,
            fuel_type,
            limit=limit,
            period_from=period_from,
        )

    def get_tariffs(self, account_number: str) -> list[TariffAgreement]:
        return self._call_api_or_browser("get_tariffs", account_number)

    def get_bills(self, account_number: str) -> list[BillStatement]:
        return self._call_api_or_browser("get_bills", account_number)

    def get_autopay(self, account_number: str) -> AutoPaySchedule:
        return self._call_api_or_browser("get_autopay", account_number)

    def get_perks(self, account_number: str) -> list[PerkOffer]:
        return self._call_api_or_browser("get_perks", account_number)

    def execute_mutation(
        self,
        mutation_type: MutationType,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        if mutation_type in self._API_MUTATIONS:
            return self._call_api_or_browser("execute_mutation", mutation_type, payload)
        return self._browser.execute_mutation(mutation_type, payload)
