"""Autonomous Octopus Saving Session orchestrator for Dreo smart heaters."""

from __future__ import annotations

import re
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

from erniectrl.config import ErnieConfig
from erniectrl.models import (
    AuditEntry,
    DreoHeater,
    HeaterSnapshot,
    MutationType,
    PerkOffer,
    SavingSessionRun,
    SavingSessionRunStatus,
    SavingSessionWindow,
)
from erniectrl.store import SQLiteStore
from erniectrl.transport.dreo_client import (
    BaseDreoTransport,
    DreoCloudTransport,
    MockDreoTransport,
)

_ISO_RANGE_RE = re.compile(
    r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:\d{2}))"
    r"\s*(?:to|-|–|->)\s*"
    r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:\d{2}))"
)


def parse_iso_utc(raw: str) -> datetime:
    """Parse an ISO-8601 timestamp string into a timezone-aware UTC datetime."""
    normalized = raw.strip().replace("Z", "+00:00")
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def build_dreo_transport(config: ErnieConfig) -> BaseDreoTransport:
    """Construct the configured Dreo transport (mock or EU/UK cloud)."""
    mode = (config.dreo_transport or "auto").strip().lower()
    if mode == "mock" or (mode == "auto" and config.transport == "mock"):
        return MockDreoTransport()
    if mode == "auto" and not (config.dreo_email or config.dreo_token):
        return MockDreoTransport()
    return DreoCloudTransport(
        email=config.dreo_email,
        password=config.dreo_password,
        access_token=config.dreo_token,
        region=config.dreo_region or "EU",
    )


def parse_saving_session_windows(perks: list[PerkOffer]) -> list[SavingSessionWindow]:
    """Extract SavingSessionWindow entries from Octopus PerkOffer records."""
    windows: list[SavingSessionWindow] = []
    for perk in perks:
        text = f"{perk.title} {perk.description}".lower()
        if "saving" not in text and not perk.perk_id.upper().startswith("SS"):
            continue
        match = _ISO_RANGE_RE.search(perk.description or "")
        if match:
            start_at, end_at = match.group(1), match.group(2)
        elif perk.expires_at:
            end_dt = parse_iso_utc(perk.expires_at)
            start_dt = end_dt - timedelta(hours=1)
            start_at = start_dt.isoformat()
            end_at = end_dt.isoformat()
        else:
            continue
        windows.append(
            SavingSessionWindow(
                session_id=perk.perk_id,
                title=perk.title,
                start_at=start_at,
                end_at=end_at,
                is_opted_in=perk.is_claimed,
            )
        )
    return windows


class SavingSessionController:
    """Idempotent state machine for Octopus Saving Sessions + Dreo heater control."""

    def __init__(
        self,
        *,
        store: SQLiteStore,
        dreo_transport: BaseDreoTransport,
        fetch_windows: Callable[[], list[SavingSessionWindow]],
        opt_in_callback: Callable[[str], dict[str, Any]],
    ) -> None:
        self.store = store
        self.dreo = dreo_transport
        self.fetch_windows = fetch_windows
        self.opt_in_callback = opt_in_callback

    def _audit(self, action: str, status: str, details: dict[str, Any]) -> None:
        self.store.append_audit(
            action=action,
            mutation_type=MutationType.HEATER_CONTROL.value,
            actor="erniectrl.saving_sessions",
            status=status,
            details=details,
        )

    def status(self) -> dict[str, Any]:
        """Return current persisted Saving Session runs and Dreo heater states."""
        runs = self.store.list_saving_session_runs(limit=20)
        heaters = self.dreo.list_heaters()
        return {
            "heaters": [asdict(h) for h in heaters],
            "runs": [
                {
                    "session_id": r.session_id,
                    "start_at": r.start_at,
                    "end_at": r.end_at,
                    "status": r.status.value,
                    "snapshots": [asdict(s) for s in r.snapshots],
                    "notes": r.notes,
                    "updated_at": r.updated_at,
                }
                for r in runs
            ],
        }

    def tick(
        self,
        *,
        now: Optional[datetime] = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Execute one idempotent reconciliation tick for all Saving Sessions."""
        current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        windows = self.fetch_windows()
        actions: list[dict[str, Any]] = []

        for window in windows:
            start_dt = parse_iso_utc(window.start_at)
            end_dt = parse_iso_utc(window.end_at)
            existing = self.store.get_saving_session_run(window.session_id)

            # 1. Autonomous opt-in before session ends
            if not window.is_opted_in and current < end_dt:
                if not dry_run:
                    self.opt_in_callback(window.session_id)
                actions.append({"session_id": window.session_id, "action": "opt_in", "dry_run": dry_run})

            # 2. Before session start -> record SCHEDULED
            if current < start_dt:
                if existing is None and not dry_run:
                    self.store.upsert_saving_session_run(
                        SavingSessionRun(
                            session_id=window.session_id,
                            start_at=window.start_at,
                            end_at=window.end_at,
                            status=SavingSessionRunStatus.SCHEDULED,
                            notes="Auto-opted in; awaiting session start.",
                        )
                    )
                continue

            # 3. During active session -> snapshot & turn OFF running heaters once
            if start_dt <= current < end_dt:
                if existing is not None and existing.status == SavingSessionRunStatus.ACTIVE:
                    continue
                heaters = self.dreo.list_heaters()
                snapshots = [
                    HeaterSnapshot(
                        device_sn=h.device_sn,
                        name=h.name,
                        power_on=h.power_on,
                        mode=h.mode,
                        target_temp_c=h.target_temp_c,
                        heat_level=h.heat_level,
                        captured_at=current.isoformat(),
                    )
                    for h in heaters
                ]
                turned_off: list[str] = []
                for h in heaters:
                    if h.power_on:
                        if not dry_run:
                            self.dreo.set_heater_power(h.device_sn, power_on=False)
                        turned_off.append(h.device_sn)

                if not dry_run:
                    self.store.upsert_saving_session_run(
                        SavingSessionRun(
                            session_id=window.session_id,
                            start_at=window.start_at,
                            end_at=window.end_at,
                            status=SavingSessionRunStatus.ACTIVE,
                            snapshots=snapshots,
                            notes=f"Turned off {len(turned_off)} heater(s).",
                        )
                    )
                    self._audit(
                        action="saving_session_shutoff",
                        status="executed",
                        details={
                            "session_id": window.session_id,
                            "turned_off": turned_off,
                        },
                    )
                actions.append(
                    {
                        "session_id": window.session_id,
                        "action": "shutoff",
                        "turned_off": turned_off,
                        "dry_run": dry_run,
                    }
                )
                continue

            # 4. After session end -> restore heaters that were ON (unless manually overridden)
            if current >= end_dt:
                if existing is None or existing.status != SavingSessionRunStatus.ACTIVE:
                    continue
                restored: list[str] = []
                skipped_manual_override: list[str] = []
                for snap in existing.snapshots:
                    if not snap.power_on:
                        continue
                    live: DreoHeater = self.dreo.get_heater(snap.device_sn)
                    if live.power_on:
                        skipped_manual_override.append(snap.device_sn)
                        continue
                    if not dry_run:
                        self.dreo.restore_heater(
                            snap.device_sn,
                            mode=snap.mode,
                            target_temp_c=snap.target_temp_c,
                            heat_level=snap.heat_level,
                        )
                    restored.append(snap.device_sn)

                if not dry_run:
                    self.store.upsert_saving_session_run(
                        SavingSessionRun(
                            session_id=window.session_id,
                            start_at=window.start_at,
                            end_at=window.end_at,
                            status=SavingSessionRunStatus.RESTORED,
                            snapshots=existing.snapshots,
                            notes=(
                                f"Restored {len(restored)} heater(s); "
                                f"skipped {len(skipped_manual_override)} manual override(s)."
                            ),
                        )
                    )
                    self._audit(
                        action="saving_session_restore",
                        status="executed",
                        details={
                            "session_id": window.session_id,
                            "restored": restored,
                            "skipped_manual_override": skipped_manual_override,
                        },
                    )
                actions.append(
                    {
                        "session_id": window.session_id,
                        "action": "restore",
                        "restored": restored,
                        "skipped_manual_override": skipped_manual_override,
                        "dry_run": dry_run,
                    }
                )

        return {
            "checked_at": current.isoformat(),
            "sessions_processed": len(windows),
            "actions": actions,
            "dry_run": dry_run,
        }
