from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, is_dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Optional

from erniectrl.briefing import BriefingEngine
from erniectrl.config import ErnieConfig, load_config, save_config
from erniectrl.diagnostics import run_doctor
from erniectrl.eta import TimingStore, estimate_operation
from erniectrl.explainer import PlainAmericanExplainer
from erniectrl.graphing import UsageGraphEngine
from erniectrl.guardrails import GuardrailsEngine
from erniectrl.models import (
    ActionDraft,
    AuthError,
    AutoPaySchedule,
    DraftStatus,
    FuelType,
    MutationType,
    NotFoundError,
    ValidationError,
)
from erniectrl.store import SQLiteStore
from erniectrl.transport import (
    HybridOctopusTransport,
    MockOctopusTransport,
    OctopusApiClient,
    OctopusTransport,
    PlaywrightFallbackDriver,
)
from erniectrl.transport.token_cache import TokenCache


def serialize(obj: Any) -> Any:
    """Convert dataclasses, Enums, Paths, and datetimes into JSON-safe primitives."""
    if is_dataclass(obj) and not isinstance(obj, type):
        return {k: serialize(v) for k, v in asdict(obj).items()}
    if isinstance(obj, Enum):
        return obj.value
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, datetime):
        return obj.isoformat()
    if isinstance(obj, list):
        return [serialize(item) for item in obj]
    if isinstance(obj, dict):
        return {k: serialize(v) for k, v in obj.items()}
    return obj


class ErnieService:
    """Façade wiring config, SQLite store, guardrails, explainers, briefings, and transport."""

    DEFAULT_SCOPE_TTLS_HOURS: dict[str, float] = {
        "account": 1.0,
        "usage": 1.0,
        "tariffs": 24.0,
        "bills": 24.0,
        "perks": 6.0,
        "autopay": 6.0,
    }

    def __init__(
        self,
        config: Optional[ErnieConfig] = None,
        db_path: Optional[str | Path] = None,
        transport: Optional[OctopusTransport] = None,
    ) -> None:
        self.config = config or load_config()
        resolved_db = db_path if db_path is not None else self.config.data_dir / "ernie.db"
        self.store = SQLiteStore(resolved_db)
        self.guardrails = GuardrailsEngine(self.store)
        self.explainer = PlainAmericanExplainer()
        self.briefing = BriefingEngine(self.store, self.explainer)
        self._transport: Optional[OctopusTransport] = transport
        self._auto_recover_attempted: bool = False
        self._auto_discover_attempted: bool = False

    @property
    def transport(self) -> OctopusTransport:
        if self._transport is None:
            self._transport = self._build_transport(self.config)
        return self._transport

    @transport.setter
    def transport(self, value: Optional[OctopusTransport]) -> None:
        self._transport = value

    def _persist_refresh_token(self, new_refresh_token: str) -> None:
        self.config.refresh_token = new_refresh_token
        save_config(self.config)

    def _build_browser_driver(self, config: Optional[ErnieConfig] = None) -> PlaywrightFallbackDriver:
        cfg = config or self.config
        return PlaywrightFallbackDriver(
            profile_dir=cfg.resolved_profile_dir,
            chrome_path=cfg.chrome_path,
            browser_channel=cfg.browser_channel,
            operation_timeout_ms=cfg.browser_timeout_ms,
        )

    def _build_transport(self, config: ErnieConfig) -> OctopusTransport:
        mode = (config.transport or "auto").lower()
        account = config.account_number or "A-DEMO0001"
        if mode == "mock":
            return MockOctopusTransport(account_number=account)
        if not config.has_credentials:
            if self._try_auto_recover_session():
                config = self.config
                account = config.account_number or "A-DEMO0001"
        if not config.has_credentials:
            raise AuthError("Octopus credentials (API key, refresh token, or email/password) are not configured.")
        token_cache = TokenCache(config.data_dir / "token_cache.json")
        if mode == "api":
            return OctopusApiClient(
                api_key=config.api_key,
                account_number=account,
                email=config.email,
                password=config.password,
                refresh_token=config.refresh_token,
                on_token_refresh=self._persist_refresh_token,
                api_base_url=config.api_base_url,
                electricity_mpan=config.electricity_mpan,
                electricity_serial=config.electricity_serial,
                gas_mprn=config.gas_mprn,
                gas_serial=config.gas_serial,
                token_cache=token_cache,
            )
        # auto / hybrid
        api_client = OctopusApiClient(
            api_key=config.api_key,
            account_number=account,
            email=config.email,
            password=config.password,
            refresh_token=config.refresh_token,
            on_token_refresh=self._persist_refresh_token,
            api_base_url=config.api_base_url,
            electricity_mpan=config.electricity_mpan,
            electricity_serial=config.electricity_serial,
            gas_mprn=config.gas_mprn,
            gas_serial=config.gas_serial,
            token_cache=token_cache,
        )
        browser_driver = self._build_browser_driver(config)
        return HybridOctopusTransport(api_client=api_client, browser_driver=browser_driver)

    def close(self) -> None:
        self.store.close()

    def _try_auto_discover_account(self) -> Optional[str]:
        mode = (self.config.transport or "auto").lower()
        if (
            self._auto_discover_attempted
            or self.config.account_number
            or not self.config.has_credentials
            or mode == "mock"
        ):
            return self.config.account_number or None
        self._auto_discover_attempted = True
        try:
            accounts = self.transport.discover_accounts()
            if accounts:
                self.config.account_number = accounts[0]
                save_config(self.config)
                self.transport = self._build_transport(self.config)
                return accounts[0]
        except Exception:
            return None
        return None

    def _require_account_number(self) -> str:
        mode = (self.config.transport or "auto").lower()
        if mode != "mock":
            if not self.config.has_credentials:
                self._try_auto_recover_session()
            if not self.config.has_credentials:
                raise AuthError("Octopus credentials (API key, refresh token, or email/password) are not configured.")
            if not self.config.account_number:
                self._try_auto_discover_account()
            if not self.config.account_number:
                raise AuthError("Octopus account number is not configured. Run `erniectrl auth` or `erniectrl doctor`.")
            return self.config.account_number
        return self.config.account_number or "A-DEMO0001"

    def _resolve_read_account(self) -> tuple[str, bool]:
        mode = (self.config.transport or "auto").lower()
        if mode == "mock":
            return (self._require_account_number(), False)
        if self.config.has_credentials:
            if not self.config.account_number:
                self._try_auto_discover_account()
            if self.config.account_number:
                return (self.config.account_number, False)
            cached_acct = self.store.get_latest_account_number()
            if cached_acct:
                return (cached_acct, True)
            return (self._require_account_number(), False)
        cached_acct = self.config.account_number or self.store.get_latest_account_number()
        if cached_acct:
            return (cached_acct, True)
        return (self._require_account_number(), False)

    def configure_auth(
        self,
        account_number: str,
        api_key: str,
        transport: str = "auto",
        *,
        api_base_url: str = "",
        electricity_mpan: str = "",
        electricity_serial: str = "",
        gas_mprn: str = "",
        gas_serial: str = "",
    ) -> dict[str, Any]:
        self.config.account_number = account_number.strip()
        self.config.api_key = api_key.strip()
        if self.config.api_key:
            self.config.refresh_token = ""
        self.config.transport = transport.strip().lower()
        if api_base_url.strip():
            self.config.api_base_url = api_base_url.strip()
        if electricity_mpan.strip():
            self.config.electricity_mpan = electricity_mpan.strip()
        if electricity_serial.strip():
            self.config.electricity_serial = electricity_serial.strip()
        if gas_mprn.strip():
            self.config.gas_mprn = gas_mprn.strip()
        if gas_serial.strip():
            self.config.gas_serial = gas_serial.strip()
        path = save_config(self.config)
        TokenCache(self.config.data_dir / "token_cache.json").clear()
        self.transport = self._build_transport(self.config)
        if not self.config.account_number and (self.config.refresh_token or self.config.api_key):
            self._try_auto_discover_account()
        return {
            "account_number": self.config.account_number,
            "transport": self.config.transport,
            "config_path": str(path),
        }

    def login_with_password(
        self,
        email: str,
        password: str,
        account_number: str = "",
        transport: str = "auto",
    ) -> dict[str, Any]:
        clean_email = email.strip()
        client = OctopusApiClient(email=clean_email, password=password)
        auth_result = client.authenticate_with_password(clean_email, password)
        acct = account_number.strip()
        if not acct:
            accounts = client.discover_accounts()
            if not accounts:
                raise AuthError("No Octopus accounts found for this email.")
            acct = accounts[0]
        self.config.email = clean_email
        self.config.refresh_token = auth_result["refresh_token"]
        self.config.password = ""
        self.config.account_number = acct
        self.config.transport = transport.strip().lower()
        path = save_config(self.config)
        TokenCache(self.config.data_dir / "token_cache.json").clear()
        self.transport = self._build_transport(self.config)
        if not self.config.account_number and (self.config.refresh_token or self.config.api_key):
            self._try_auto_discover_account()
        return {
            "account_number": acct,
            "email": self.config.email,
            "transport": self.config.transport,
            "auth_method": "kraken_email",
            "config_path": str(path),
        }

    def auth_status(self) -> dict[str, Any]:
        if self.config.api_key:
            auth_method = "api_key"
        elif self.config.browser_session:
            auth_method = "browser_session"
        elif self.config.refresh_token or self.config.email:
            auth_method = "kraken_email"
        else:
            auth_method = "none"
        return {
            "account_number": self.config.account_number or None,
            "email": self.config.email or None,
            "has_api_key": bool(self.config.api_key),
            "has_refresh_token": bool(self.config.refresh_token),
            "has_browser_session": bool(self.config.browser_session),
            "auth_method": auth_method,
            "transport": self.config.transport,
            "data_dir": str(self.config.data_dir),
            "profile_dir": str(self.config.resolved_profile_dir),
            "profile_exists": self.config.resolved_profile_dir.exists(),
            "api_base_url": self.config.api_base_url,
            "has_electricity_meter_override": bool(self.config.electricity_mpan),
            "has_gas_meter_override": bool(self.config.gas_mprn),
        }

    def auth_logout(self) -> dict[str, Any]:
        self.config.api_key = ""
        self.config.email = ""
        self.config.password = ""
        self.config.refresh_token = ""
        self.config.account_number = ""
        self.config.browser_session = False
        save_config(self.config)
        TokenCache(self.config.data_dir / "token_cache.json").clear()
        self._build_browser_driver().clear_session()
        return {"logged_out": True, "browser_session_cleared": True}

    def browser_login(
        self,
        *,
        timeout_seconds: int = 300,
        channel: Optional[str] = None,
        account_number: str = "",
        transport: str = "auto",
    ) -> dict[str, Any]:
        driver = self._build_browser_driver()
        result = driver.browser_login(timeout_seconds=timeout_seconds, channel=channel)
        if result.get("refresh_token"):
            self.config.refresh_token = str(result["refresh_token"])
        if result.get("api_key"):
            self.config.api_key = str(result["api_key"])
        resolved_account = account_number.strip() or str(result.get("account_number") or "")
        if resolved_account:
            self.config.account_number = resolved_account
        self.config.browser_session = True
        self.config.password = ""
        self.config.transport = transport.strip().lower()
        path = save_config(self.config)
        TokenCache(self.config.data_dir / "token_cache.json").clear()
        self.transport = self._build_transport(self.config)
        if not self.config.account_number and (self.config.refresh_token or self.config.api_key):
            self._try_auto_discover_account()
        return {
            "account_number": self.config.account_number,
            "transport": self.config.transport,
            "auth_method": "browser_session",
            "login_mode": "native",
            "has_refresh_token": bool(self.config.refresh_token),
            "profile_dir": str(self.config.resolved_profile_dir),
            "config_path": str(path),
        }

    def recover_browser_session(
        self,
        *,
        channel: Optional[str] = None,
        account_number: str = "",
        transport: Optional[str] = None,
    ) -> dict[str, Any]:
        profile_dir = self.config.resolved_profile_dir
        if not profile_dir.exists():
            raise AuthError("No existing Chrome profile found. Run `erniectrl auth login` to sign in.")
        if (profile_dir / "SingletonLock").exists():
            raise AuthError("Chrome profile is currently locked. Close Chrome and re-run `erniectrl auth recover`.")
        driver = self._build_browser_driver()
        session = driver.extract_session(channel=channel)
        if not session.get("authenticated"):
            raise AuthError(
                "Existing Chrome profile does not have an active Octopus Energy session. "
                "Run `erniectrl auth login` to sign in again."
            )
        if session.get("refresh_token"):
            self.config.refresh_token = str(session["refresh_token"])
        if session.get("api_key"):
            self.config.api_key = str(session["api_key"])
        resolved_account = (
            account_number.strip()
            or str(session.get("account_number") or "")
            or self.config.account_number
        )
        if resolved_account:
            self.config.account_number = resolved_account
        self.config.browser_session = True
        self.config.password = ""
        self.config.transport = (transport or self.config.transport or "auto").strip().lower()
        path = save_config(self.config)
        TokenCache(self.config.data_dir / "token_cache.json").clear()
        self.transport = self._build_transport(self.config)
        if not self.config.account_number and (self.config.refresh_token or self.config.api_key):
            self._try_auto_discover_account()
        return {
            "account_number": self.config.account_number,
            "transport": self.config.transport,
            "auth_method": "browser_session",
            "recovered": True,
            "has_refresh_token": bool(self.config.refresh_token),
            "profile_dir": str(self.config.resolved_profile_dir),
            "config_path": str(path),
        }

    def _try_auto_recover_session(self) -> bool:
        if self._auto_recover_attempted:
            return False
        self._auto_recover_attempted = True
        if (self.config.transport or "auto").lower() == "mock" or self.config.has_credentials:
            return False
        profile_dir = self.config.resolved_profile_dir
        if not profile_dir.exists() or (profile_dir / "SingletonLock").exists():
            return False
        try:
            self.recover_browser_session()
            return self.config.has_credentials
        except Exception:
            return False

    def inspect_portal(self, out_dir: str | Path = "./inspect_output") -> dict[str, Any]:
        driver = PlaywrightFallbackDriver(
            profile_dir=self.config.data_dir / "browser_state",
            chrome_path=self.config.chrome_path,
        )
        return driver.inspect(out_dir=Path(out_dir))

    def doctor(self, last_error_only: bool = False) -> dict[str, Any]:
        return run_doctor(
            self.config,
            db_path=self.config.data_dir / "ernie.db",
            last_error_only=last_error_only,
        )

    def estimate(self, operation: str, scope: str = "all") -> dict[str, Any]:
        has_cached_data = False
        if self.config.account_number:
            has_cached_data = self.store.get_account(self.config.account_number) is not None
        store = TimingStore(self.config.data_dir)
        return estimate_operation(
            operation,
            config=self.config,
            scope=scope,
            has_cached_data=has_cached_data,
            store=store,
        )

    def _is_scope_fresh(self, scope: str, account_number: str) -> bool:
        ts_raw = self.store.get_sync_timestamp(scope)
        if not ts_raw:
            return False
        try:
            synced_at = datetime.fromisoformat(ts_raw.replace("Z", "+00:00"))
            if synced_at.tzinfo is None:
                synced_at = synced_at.replace(tzinfo=timezone.utc)
        except ValueError:
            return False
        ttl_hours = self.DEFAULT_SCOPE_TTLS_HOURS.get(scope, 1.0)
        if datetime.now(timezone.utc) - synced_at > timedelta(hours=ttl_hours):
            return False
        if scope == "account":
            return self.store.get_account(account_number) is not None
        if scope == "usage":
            meters = self.store.list_meter_points(account_number)
            return any(bool(self.store.list_consumption(m.meter_id, limit=1)) for m in meters)
        if scope == "tariffs":
            return bool(self.store.list_tariffs())
        if scope == "bills":
            return bool(self.store.list_bills(account_number))
        if scope == "perks":
            return True
        if scope == "autopay":
            return self.store.get_autopay(account_number) is not None
        return False

    def sync(
        self,
        scope: str = "all",
        days: int = 30,
        force: bool = False,
        progress_callback: Optional[Callable[[str, int, int, str], None]] = None,
    ) -> dict[str, Any]:
        account_number = self._require_account_number()
        all_scopes = ("account", "usage", "tariffs", "bills", "perks", "autopay")
        requested_scopes = set(all_scopes) if scope == "all" else {scope}
        skipped_fresh: list[str] = []
        if not force:
            needed_scopes = set()
            for s in requested_scopes:
                if self._is_scope_fresh(s, account_number):
                    skipped_fresh.append(s)
                else:
                    needed_scopes.add(s)
        else:
            needed_scopes = set(requested_scopes)

        ordered_stages = [s for s in all_scopes if s in needed_scopes]
        total_stages = len(ordered_stages)
        stage_index = {s: idx for idx, s in enumerate(ordered_stages, start=1)}
        counts: dict[str, Any] = {"account_number": account_number, "scope": scope}
        if skipped_fresh:
            counts["skipped_fresh"] = sorted(skipped_fresh)
        errors: dict[str, str] = {}

        def _emit(stage: str) -> None:
            if progress_callback is not None and stage in stage_index:
                progress_callback(stage, stage_index[stage], total_stages, f"Syncing {stage}...")

        def _handle_error(s: str, exc: Exception) -> None:
            if scope != "all":
                raise exc
            errors[s] = str(exc)

        if "account" in needed_scopes or "usage" in needed_scopes:
            if "account" in needed_scopes:
                _emit("account")
            try:
                acct = self.transport.get_account(account_number)
                self.store.upsert_account(acct)
                meters = self.transport.list_meter_points(account_number)
                self.store.upsert_meter_points(meters)
                counts["meters"] = len(meters)
                if "account" in needed_scopes:
                    self.store.set_sync_timestamp("account")
            except Exception as exc:
                if "account" in needed_scopes:
                    _handle_error("account", exc)
                elif scope != "all":
                    raise

        concurrent_scopes = [s for s in ("usage", "tariffs", "bills", "perks", "autopay") if s in needed_scopes]
        if concurrent_scopes:
            meters_for_usage = self.store.list_meter_points(account_number) if "usage" in concurrent_scopes else []
            period_from_by_meter = {
                m.meter_id: (None if force else self.store.get_latest_consumption_timestamp(m.meter_id))
                for m in meters_for_usage
            }
            limit = max(1, days) * 48

            def _fetch_usage() -> list[Any]:
                all_intervals: list[Any] = []
                for meter in meters_for_usage:
                    period_from = period_from_by_meter.get(meter.meter_id)
                    if period_from:
                        try:
                            intervals = self.transport.get_consumption(
                                meter.meter_id,
                                meter.fuel_type,
                                limit=limit,
                                period_from=period_from,
                            )
                        except TypeError:
                            intervals = self.transport.get_consumption(
                                meter.meter_id,
                                meter.fuel_type,
                                limit=limit,
                            )
                    else:
                        intervals = self.transport.get_consumption(
                            meter.meter_id,
                            meter.fuel_type,
                            limit=limit,
                        )
                    all_intervals.extend(intervals)
                return all_intervals

            fetchers: dict[str, Callable[[], Any]] = {
                "usage": _fetch_usage,
                "tariffs": lambda: self.transport.get_tariffs(account_number),
                "bills": lambda: self.transport.get_bills(account_number),
                "perks": lambda: self.transport.get_perks(account_number),
                "autopay": lambda: self.transport.get_autopay(account_number),
            }

            for s in concurrent_scopes:
                _emit(s)

            with ThreadPoolExecutor(max_workers=4) as executor:
                future_map = {s: executor.submit(fetchers[s]) for s in concurrent_scopes}
                results: dict[str, Any] = {}
                for s, fut in future_map.items():
                    try:
                        results[s] = fut.result()
                    except Exception as exc:
                        _handle_error(s, exc)

            # All SQLite writes execute on the main thread
            if "usage" in results:
                counts["consumption_intervals"] = self.store.insert_consumption(results["usage"])
                self.store.set_sync_timestamp("usage")
            if "tariffs" in results:
                self.store.upsert_tariffs(results["tariffs"])
                counts["tariffs"] = len(results["tariffs"])
                self.store.set_sync_timestamp("tariffs")
            if "bills" in results:
                self.store.upsert_bills(results["bills"])
                counts["bills"] = len(results["bills"])
                self.store.set_sync_timestamp("bills")
            if "perks" in results:
                self.store.replace_perks(results["perks"])
                counts["perks"] = len(results["perks"])
                self.store.set_sync_timestamp("perks")
            if "autopay" in results:
                ap = results["autopay"]
                if ap is not None:
                    self.store.upsert_autopay(ap)
                counts["autopay"] = 1 if ap is not None else 0
                self.store.set_sync_timestamp("autopay")

        if errors:
            counts["errors"] = errors
        return counts

    def get_account(self) -> dict[str, Any]:
        account_number, offline = self._resolve_read_account()
        acct = self.store.get_account(account_number)
        if acct is None:
            if offline:
                raise AuthError("Octopus credentials are not configured and no cached data is available for this command.")
            acct = self.transport.get_account(account_number)
            self.store.upsert_account(acct)
        res = serialize(acct)
        if offline:
            res["cached_offline"] = True
        return res

    def list_bills(self) -> list[dict[str, Any]]:
        account_number, offline = self._resolve_read_account()
        bills = self.store.list_bills(account_number)
        if not bills:
            if offline:
                raise AuthError("Octopus credentials are not configured and no cached data is available for this command.")
            bills = self.transport.get_bills(account_number)
            for bill in bills:
                self.store.upsert_bill(bill)
        return serialize(bills)

    def list_usage(self, fuel: Optional[str] = None, days: int = 7) -> list[dict[str, Any]]:
        account_number, offline = self._resolve_read_account()
        meters = self.store.list_meter_points(account_number)
        if fuel:
            fuel_enum = FuelType.ELECTRICITY if fuel.lower().startswith("elec") else FuelType.GAS
            meters = [m for m in meters if m.fuel_type == fuel_enum]
        limit = max(1, days) * 48
        intervals = []
        for meter in meters:
            intervals.extend(self.store.list_consumption(meter.meter_id, limit=limit))
        if offline and not intervals:
            raise AuthError("Octopus credentials are not configured and no cached data is available for this command.")
        return serialize(intervals)

    def usage_graph(
        self,
        period: str = "week",
        fuel: str = "all",
        granularity: str = "auto",
        refresh: bool = False,
        out_dir: Optional[str | Path] = None,
        stale_after_hours: float = 6.0,
    ) -> dict[str, Any]:
        period_days_map = {"day": 1, "week": 7, "month": 30}
        if period not in period_days_map:
            raise ValidationError(f"Invalid period '{period}'. Must be one of: day, week, month.")
        days = period_days_map[period]

        account_number, offline = self._resolve_read_account()

        def _load_intervals() -> list[Any]:
            meters = self.store.list_meter_points(account_number)
            loaded = []
            for meter in meters:
                loaded.extend(self.store.list_consumption(meter.meter_id, limit=days * 48))
            return loaded

        intervals = _load_intervals()
        last_synced = self.store.get_sync_timestamp("usage")

        is_stale = refresh or not intervals or last_synced is None
        if not is_stale and last_synced is not None:
            try:
                parsed_last = datetime.fromisoformat(last_synced.replace("Z", "+00:00"))
                if parsed_last.tzinfo is None:
                    parsed_last = parsed_last.replace(tzinfo=timezone.utc)
                now_utc = datetime.now(timezone.utc)
                if (now_utc - parsed_last) > timedelta(hours=stale_after_hours):
                    is_stale = True
            except ValueError:
                is_stale = True

        sync_warning: Optional[str] = None
        if is_stale and not offline:
            try:
                self.sync(scope="usage", days=days)
                if not self.store.list_tariffs():
                    self.sync(scope="tariffs", days=days)
                freshness_status = "refreshed"
                intervals = _load_intervals()
                last_synced = self.store.get_sync_timestamp("usage")
            except Exception as exc:
                if intervals:
                    freshness_status = "stale_cached"
                    sync_warning = str(exc)
                else:
                    raise
        else:
            freshness_status = "cached_offline" if offline else "fresh"

        target_dir = Path(out_dir) if out_dir is not None else self.config.data_dir / "charts"
        tariffs = self.store.list_tariffs()
        result = UsageGraphEngine().generate(
            account_number=account_number,
            intervals=intervals,
            period=period,
            granularity=granularity,
            fuel=fuel,
            tariffs=tariffs,
            out_dir=target_dir,
            last_synced_at=last_synced,
            freshness_status=freshness_status,
            cached_offline=offline,
            sync_warning=sync_warning,
        )
        return serialize(result)

    def current_tariffs(self) -> list[dict[str, Any]]:
        tariffs = self.store.list_tariffs()
        if not tariffs:
            _, offline = self._resolve_read_account()
            if offline:
                raise AuthError("Octopus credentials are not configured and no cached data is available for this command.")
            tariffs = self.transport.get_tariffs(self._require_account_number())
            for t in tariffs:
                self.store.upsert_tariff(t)
        return serialize(tariffs)

    def list_perks(self) -> list[dict[str, Any]]:
        perks = self.store.list_perks()
        if not perks:
            _, offline = self._resolve_read_account()
            if offline:
                raise AuthError("Octopus credentials are not configured and no cached data is available for this command.")
            perks = self.transport.get_perks(self._require_account_number())
            self.store.replace_perks(perks)
        return serialize(perks)

    def _get_autopay_safe(
        self,
        account_number: Optional[str] = None,
        allow_network: bool = False,
    ) -> Optional[AutoPaySchedule]:
        acct = account_number
        if acct is None:
            try:
                acct = self._require_account_number()
            except Exception:
                return None
        cached = self.store.get_autopay(acct)
        if cached is not None:
            return cached
        if not allow_network:
            return None
        try:
            ap = self.transport.get_autopay(acct)
            if ap is not None:
                self.store.upsert_autopay(ap)
            return ap
        except Exception:
            return None

    def _ensure_fresh(
        self,
        scopes: list[str] | set[str],
        days: int = 14,
        refresh: bool = False,
    ) -> tuple[str, Optional[str]]:
        account_number, offline = self._resolve_read_account()
        if offline:
            return ("cached_offline", None)
        needed = list(scopes) if refresh else [s for s in scopes if not self._is_scope_fresh(s, account_number)]
        if not needed:
            return ("fresh", None)
        try:
            if set(needed) >= {"account", "usage", "tariffs", "bills", "perks", "autopay"}:
                self.sync(scope="all", days=days, force=refresh)
            else:
                for s in needed:
                    self.sync(scope=s, days=days, force=refresh)
            return ("fresh", None)
        except Exception as exc:
            has_cached = self.store.get_account(account_number) is not None or bool(self.store.list_tariffs())
            if has_cached:
                return ("stale_cached", str(exc))
            raise

    def explain_summary(self, compact: bool = False, refresh: bool = False) -> dict[str, Any]:
        account_number, offline = self._resolve_read_account()
        freshness_status, sync_warning = self._ensure_fresh(
            ["account", "usage", "tariffs", "bills", "autopay"], days=14, refresh=refresh
        )
        acct = self.store.get_account(account_number)
        if acct is None:
            if offline:
                raise AuthError("Octopus credentials are not configured and no cached data is available for this command.")
            raise NotFoundError(f"Account {account_number} not synced yet. Run 'erniectrl sync' first.")
        meters = self.store.list_meter_points(account_number)
        intervals = []
        for meter in meters:
            intervals.extend(self.store.list_consumption(meter.meter_id, limit=336))
        tariffs = self.store.list_tariffs()
        bills = self.store.list_bills(account_number)
        res = self.explainer.explain_summary(
            account=acct,
            intervals=intervals,
            tariffs=tariffs,
            bills=bills,
            autopay=self._get_autopay_safe(account_number, allow_network=not offline),
        )
        if offline:
            res["cached_offline"] = True
        if sync_warning:
            res["freshness_status"] = freshness_status
            res["sync_warning"] = sync_warning
        return res

    def explain_balance(self, compact: bool = False, refresh: bool = False) -> dict[str, Any]:
        account_number, offline = self._resolve_read_account()
        freshness_status, sync_warning = self._ensure_fresh(["account", "autopay"], days=14, refresh=refresh)
        acct = self.store.get_account(account_number)
        if acct is None:
            if offline:
                raise AuthError("Octopus credentials are not configured and no cached data is available for this command.")
            raise NotFoundError(f"Account {account_number} not synced yet. Run 'erniectrl sync' first.")
        res = self.explainer.explain_balance(
            acct,
            autopay=self._get_autopay_safe(account_number, allow_network=not offline),
        )
        if offline:
            res["cached_offline"] = True
        if sync_warning:
            res["freshness_status"] = freshness_status
            res["sync_warning"] = sync_warning
        return res

    def explain_bill(
        self,
        bill_id: Optional[str] = None,
        compact: bool = False,
        refresh: bool = False,
    ) -> dict[str, Any]:
        account_number, offline = self._resolve_read_account()
        freshness_status, sync_warning = self._ensure_fresh(["bills", "tariffs", "autopay"], days=14, refresh=refresh)
        bills = self.store.list_bills(account_number)
        if not bills:
            if offline:
                raise AuthError("Octopus credentials are not configured and no cached data is available for this command.")
            raise NotFoundError("No bills found. Run 'erniectrl sync' first.")
        if bill_id is None:
            target = bills[0]
        else:
            matches = [b for b in bills if b.statement_id == bill_id]
            if not matches:
                raise NotFoundError(f"Bill '{bill_id}' not found.")
            target = matches[0]
        res = self.explainer.explain_bill(
            target,
            tariffs=self.store.list_tariffs(),
            autopay=self._get_autopay_safe(account_number, allow_network=not offline),
        )
        if offline:
            res["cached_offline"] = True
        if sync_warning:
            res["freshness_status"] = freshness_status
            res["sync_warning"] = sync_warning
        return res

    def explain_usage(
        self,
        period: str = "week",
        compact: bool = False,
        refresh: bool = False,
    ) -> dict[str, Any]:
        days_map = {"day": 1, "week": 7, "month": 30}
        days = days_map.get(period, 7)
        account_number, offline = self._resolve_read_account()
        freshness_status, sync_warning = self._ensure_fresh(["usage", "tariffs"], days=days, refresh=refresh)
        meters = self.store.list_meter_points(account_number)
        intervals = []
        for meter in meters:
            intervals.extend(self.store.list_consumption(meter.meter_id, limit=days * 48))
        if offline and not intervals:
            raise AuthError("Octopus credentials are not configured and no cached data is available for this command.")
        res = self.explainer.explain_usage(intervals, tariffs=self.store.list_tariffs())
        if offline:
            res["cached_offline"] = True
        if sync_warning:
            res["freshness_status"] = freshness_status
            res["sync_warning"] = sync_warning
        return res

    def explain_tariff(self, compact: bool = False, refresh: bool = False) -> dict[str, Any]:
        account_number, offline = self._resolve_read_account()
        freshness_status, sync_warning = self._ensure_fresh(["tariffs"], days=14, refresh=refresh)
        tariffs = self.store.list_tariffs()
        if offline and not tariffs:
            self._require_account_number()
        res = self.explainer.explain_tariff(tariffs)
        if offline:
            res["cached_offline"] = True
        if sync_warning:
            res["freshness_status"] = freshness_status
            res["sync_warning"] = sync_warning
        return res

    def opt_in_perk(self, session_id: str) -> dict[str, Any]:
        payload = {"perk_id": session_id, "session_id": session_id, "account_number": self._require_account_number()}
        result = self.guardrails.execute_harmless_perk(
            MutationType.PERK_OPT_IN,
            payload,
            executor=lambda p: self.transport.execute_mutation(MutationType.PERK_OPT_IN, p),
        )
        if result.get("opted_in") or result.get("status") == "opted_in":
            self.store.mark_perk_claimed(session_id)
        return result

    def wheel_spin(self) -> dict[str, Any]:
        payload = {"account_number": self._require_account_number()}
        return self.guardrails.execute_harmless_perk(
            MutationType.WHEEL_SPIN,
            payload,
            executor=lambda p: self.transport.execute_mutation(MutationType.WHEEL_SPIN, p),
        )

    def _stage(self, mutation_type: MutationType, payload: dict[str, Any], reason: str = "") -> ActionDraft:
        key = f"{mutation_type.value}-{uuid.uuid4().hex[:12]}"
        return self.guardrails.stage_draft(
            mutation_type=mutation_type,
            payload=payload,
            idempotency_key=key,
            reason=reason,
        )

    def draft_meter_reading(self, fuel: str, value: float, reason: str = "") -> ActionDraft:
        fuel_norm = "electricity" if fuel.lower().startswith("elec") else "gas"
        return self._stage(
            MutationType.METER_READING,
            {"account_number": self._require_account_number(), "fuel_type": fuel_norm, "reading": value},
            reason=reason,
        )

    def draft_autopay_change(self, amount: float, day: Optional[int] = None, reason: str = "") -> ActionDraft:
        payload: dict[str, Any] = {"account_number": self._require_account_number(), "amount_gbp": amount}
        if day is not None:
            payload["collection_day"] = day
        return self._stage(MutationType.AUTOPAY_CHANGE, payload, reason=reason)

    def draft_oneoff_payment(self, amount: float, reason: str = "") -> ActionDraft:
        return self._stage(
            MutationType.ONEOFF_PAYMENT,
            {"account_number": self._require_account_number(), "amount_gbp": amount},
            reason=reason,
        )

    def draft_refund_request(self, amount: float, reason: str = "") -> ActionDraft:
        return self._stage(
            MutationType.REFUND_REQUEST,
            {"account_number": self._require_account_number(), "amount_gbp": amount},
            reason=reason,
        )

    def draft_tariff_switch(self, code: str, reason: str = "") -> ActionDraft:
        return self._stage(
            MutationType.TARIFF_SWITCH,
            {"account_number": self._require_account_number(), "tariff_code": code},
            reason=reason,
        )

    def list_drafts(self, status: Optional[str] = None) -> list[ActionDraft]:
        status_enum = DraftStatus(status) if status else None
        return self.store.list_drafts(status=status_enum)

    def show_draft(self, draft_id: str) -> ActionDraft:
        draft = self.store.get_draft(draft_id)
        if draft is None:
            raise NotFoundError(f"Draft '{draft_id}' not found.")
        return draft

    def approve_draft(self, draft_id: str) -> ActionDraft:
        return self.guardrails.approve_draft(draft_id)

    def reject_draft(self, draft_id: str, reason: str = "") -> ActionDraft:
        return self.guardrails.reject_draft(draft_id, reason=reason)

    def execute_draft(self, draft_id: str) -> ActionDraft:
        return self.guardrails.execute_draft(
            draft_id,
            executor=lambda d: self.transport.execute_mutation(d.mutation_type, d.payload),
        )

    def briefing_weekly(self, refresh: bool = False) -> dict[str, Any]:
        account_number, offline = self._resolve_read_account()
        freshness_status, sync_warning = self._ensure_fresh(
            ["account", "usage", "tariffs", "bills", "perks", "autopay"], days=14, refresh=refresh
        )
        res = self.briefing.weekly_digest(
            account_number,
            autopay=self._get_autopay_safe(account_number, allow_network=not offline),
        )
        if offline:
            res["cached_offline"] = True
        if sync_warning:
            res["freshness_status"] = freshness_status
            res["sync_warning"] = sync_warning
        return res

    def briefing_watch(self, refresh: bool = False) -> dict[str, Any]:
        account_number, offline = self._resolve_read_account()
        freshness_status, sync_warning = self._ensure_fresh(
            ["account", "usage", "tariffs", "bills", "perks", "autopay"], days=14, refresh=refresh
        )
        autopay = self._get_autopay_safe(account_number, allow_network=not offline)
        res = self.briefing.watch_alerts(account_number, autopay=autopay)
        if offline:
            res["cached_offline"] = True
        if sync_warning:
            res["freshness_status"] = freshness_status
            res["sync_warning"] = sync_warning
        return res

    def status(self, refresh: bool = False, compact: bool = False) -> dict[str, Any]:
        account_number, offline = self._resolve_read_account()
        scopes = ["account", "usage", "tariffs", "bills", "perks", "autopay"]
        freshness_status, sync_warning = self._ensure_fresh(scopes, days=14, refresh=refresh)
        summary = self.explain_summary(compact=compact, refresh=False)
        autopay = self._get_autopay_safe(account_number, allow_network=False)
        watch = self.briefing.watch_alerts(account_number, autopay=autopay)
        open_perks = [serialize(p) for p in self.store.list_perks() if not p.is_claimed]
        timestamps = {s: self.store.get_sync_timestamp(s) for s in scopes}
        autopay_health = serialize(autopay) if autopay is not None else None
        res: dict[str, Any] = {
            "account_number": account_number,
            "headline": summary.get("headline", f"Account {account_number}"),
            "summary": summary,
            "autopay_health": autopay_health,
            "alerts": watch.get("alerts", []),
            "open_perks": open_perks,
            "freshness": {
                "status": freshness_status,
                "timestamps": timestamps,
            },
        }
        if offline:
            res["cached_offline"] = True
        if sync_warning:
            res["sync_warning"] = sync_warning
        return res

    def list_audit(self, limit: int = 20) -> list[dict[str, Any]]:
        return serialize(self.store.list_audit_log(limit=limit))
