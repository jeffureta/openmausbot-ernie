"""SQLite persistence layer for erniectrl."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from erniectrl.models import (
    AccountSnapshot,
    ActionDraft,
    AuditEntry,
    AutoPaySchedule,
    BillStatement,
    ConsumptionInterval,
    DraftStatus,
    FuelType,
    GuardrailError,
    HeaterSnapshot,
    MeterPoint,
    MutationType,
    NotFoundError,
    PerkOffer,
    SavingSessionRun,
    SavingSessionRunStatus,
    TariffAgreement,
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class SQLiteStore:
    """SQLite store supporting :memory: for tests and WAL mode for file-backed DBs."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON;")
        if self.db_path != ":memory:":
            self.conn.execute("PRAGMA journal_mode = WAL;")
        self._init_schema()

    def close(self) -> None:
        self.conn.close()

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS account_snapshot (
                account_number TEXT PRIMARY KEY,
                balance_pence INTEGER NOT NULL,
                status TEXT NOT NULL,
                holder_name TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS meter_points (
                meter_id TEXT PRIMARY KEY,
                fuel_type TEXT NOT NULL,
                serial_number TEXT NOT NULL,
                is_smart INTEGER NOT NULL,
                account_number TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS consumption_intervals (
                meter_id TEXT NOT NULL,
                fuel_type TEXT NOT NULL,
                start_at TEXT NOT NULL,
                end_at TEXT NOT NULL,
                kwh REAL NOT NULL,
                PRIMARY KEY (meter_id, start_at)
            );

            CREATE TABLE IF NOT EXISTS tariffs (
                tariff_code TEXT PRIMARY KEY,
                display_name TEXT NOT NULL,
                fuel_type TEXT NOT NULL,
                unit_rate_pence REAL NOT NULL,
                standing_charge_pence REAL NOT NULL,
                exit_fee_pence INTEGER NOT NULL,
                valid_from TEXT NOT NULL,
                valid_to TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS bills (
                statement_id TEXT PRIMARY KEY,
                account_number TEXT NOT NULL,
                period_start TEXT NOT NULL,
                period_end TEXT NOT NULL,
                amount_pence INTEGER NOT NULL,
                issued_at TEXT NOT NULL,
                pdf_url TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS perks (
                perk_id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                description TEXT NOT NULL,
                is_claimed INTEGER NOT NULL,
                expires_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS action_drafts (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                draft_id TEXT UNIQUE NOT NULL,
                mutation_type TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                idempotency_key TEXT UNIQUE NOT NULL,
                status TEXT NOT NULL,
                reason TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                result_json TEXT
            );

            CREATE TABLE IF NOT EXISTS audit_log (
                entry_id INTEGER PRIMARY KEY AUTOINCREMENT,
                action TEXT NOT NULL,
                mutation_type TEXT NOT NULL,
                actor TEXT NOT NULL,
                status TEXT NOT NULL,
                details_json TEXT NOT NULL,
                draft_id TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS alert_state (
                alert_key TEXT PRIMARY KEY,
                state_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS autopay_schedule (
                account_number TEXT PRIMARY KEY,
                amount_pence INTEGER NOT NULL,
                collection_day INTEGER NOT NULL,
                is_active INTEGER NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS saving_session_runs (
                session_id TEXT PRIMARY KEY,
                start_at TEXT NOT NULL,
                end_at TEXT NOT NULL,
                status TEXT NOT NULL,
                snapshots_json TEXT NOT NULL,
                notes TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_meter_points_account ON meter_points(account_number);
            CREATE INDEX IF NOT EXISTS idx_bills_account_issued ON bills(account_number, issued_at DESC);
            CREATE INDEX IF NOT EXISTS idx_audit_log_created ON audit_log(created_at DESC);
            """
        )
        self.conn.commit()

    def upsert_account(self, account: AccountSnapshot) -> None:
        now = account.updated_at or _utc_now()
        self.conn.execute(
            """
            INSERT INTO account_snapshot (account_number, balance_pence, status, holder_name, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(account_number) DO UPDATE SET
                balance_pence = excluded.balance_pence,
                status = excluded.status,
                holder_name = excluded.holder_name,
                updated_at = excluded.updated_at
            """,
            (account.account_number, account.balance_pence, account.status, account.holder_name, now),
        )
        self.conn.commit()

    def get_account(self, account_number: str) -> Optional[AccountSnapshot]:
        row = self.conn.execute(
            "SELECT * FROM account_snapshot WHERE account_number = ?",
            (account_number,),
        ).fetchone()
        if row is None:
            return None
        return AccountSnapshot(
            account_number=row["account_number"],
            balance_pence=row["balance_pence"],
            status=row["status"],
            holder_name=row["holder_name"],
            updated_at=row["updated_at"],
        )

    def get_latest_account_number(self) -> Optional[str]:
        row = self.conn.execute(
            "SELECT account_number FROM account_snapshot ORDER BY updated_at DESC LIMIT 1"
        ).fetchone()
        if row is not None:
            return str(row["account_number"])
        row = self.conn.execute(
            "SELECT account_number FROM bills ORDER BY issued_at DESC LIMIT 1"
        ).fetchone()
        if row is not None:
            return str(row["account_number"])
        return None

    def upsert_meter_point(self, meter: MeterPoint) -> None:
        self.upsert_meter_points([meter])

    def upsert_meter_points(self, meters: list[MeterPoint]) -> None:
        if not meters:
            return
        with self.conn:
            self.conn.executemany(
                """
                INSERT INTO meter_points (meter_id, fuel_type, serial_number, is_smart, account_number)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(meter_id) DO UPDATE SET
                    fuel_type = excluded.fuel_type,
                    serial_number = excluded.serial_number,
                    is_smart = excluded.is_smart,
                    account_number = excluded.account_number
                """,
                [
                    (
                        m.meter_id,
                        m.fuel_type.value,
                        m.serial_number,
                        int(m.is_smart),
                        m.account_number,
                    )
                    for m in meters
                ],
            )

    def list_meter_points(self, account_number: Optional[str] = None) -> list[MeterPoint]:
        if account_number is None:
            rows = self.conn.execute("SELECT * FROM meter_points ORDER BY meter_id").fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM meter_points WHERE account_number = ? ORDER BY meter_id",
                (account_number,),
            ).fetchall()
        return [
            MeterPoint(
                meter_id=r["meter_id"],
                fuel_type=FuelType(r["fuel_type"]),
                serial_number=r["serial_number"],
                is_smart=bool(r["is_smart"]),
                account_number=r["account_number"],
            )
            for r in rows
        ]

    def insert_consumption(self, intervals: list[ConsumptionInterval]) -> int:
        if not intervals:
            return 0
        self.conn.executemany(
            """
            INSERT OR REPLACE INTO consumption_intervals (meter_id, fuel_type, start_at, end_at, kwh)
            VALUES (?, ?, ?, ?, ?)
            """,
            [
                (i.meter_id, i.fuel_type.value, i.start_at, i.end_at, i.kwh)
                for i in intervals
            ],
        )
        self.conn.commit()
        return len(intervals)

    def list_consumption(self, meter_id: str, limit: int = 48) -> list[ConsumptionInterval]:
        rows = self.conn.execute(
            """
            SELECT * FROM consumption_intervals
            WHERE meter_id = ?
            ORDER BY start_at DESC
            LIMIT ?
            """,
            (meter_id, limit),
        ).fetchall()
        return [
            ConsumptionInterval(
                meter_id=r["meter_id"],
                fuel_type=FuelType(r["fuel_type"]),
                start_at=r["start_at"],
                end_at=r["end_at"],
                kwh=r["kwh"],
            )
            for r in rows
        ]

    def get_latest_consumption_timestamp(self, meter_id: str) -> Optional[str]:
        row = self.conn.execute(
            "SELECT MAX(start_at) AS latest FROM consumption_intervals WHERE meter_id = ?",
            (meter_id,),
        ).fetchone()
        if row and row["latest"]:
            return str(row["latest"])
        return None

    def upsert_tariff(self, tariff: TariffAgreement) -> None:
        self.upsert_tariffs([tariff])

    def upsert_tariffs(self, tariffs: list[TariffAgreement]) -> None:
        if not tariffs:
            return
        with self.conn:
            self.conn.executemany(
                """
                INSERT INTO tariffs (
                    tariff_code, display_name, fuel_type, unit_rate_pence,
                    standing_charge_pence, exit_fee_pence, valid_from, valid_to
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(tariff_code) DO UPDATE SET
                    display_name = excluded.display_name,
                    fuel_type = excluded.fuel_type,
                    unit_rate_pence = excluded.unit_rate_pence,
                    standing_charge_pence = excluded.standing_charge_pence,
                    exit_fee_pence = excluded.exit_fee_pence,
                    valid_from = excluded.valid_from,
                    valid_to = excluded.valid_to
                """,
                [
                    (
                        t.tariff_code,
                        t.display_name,
                        t.fuel_type.value,
                        t.unit_rate_pence,
                        t.standing_charge_pence,
                        t.exit_fee_pence,
                        t.valid_from,
                        t.valid_to,
                    )
                    for t in tariffs
                ],
            )

    def list_tariffs(self, fuel_type: Optional[FuelType] = None) -> list[TariffAgreement]:
        if fuel_type is None:
            rows = self.conn.execute("SELECT * FROM tariffs ORDER BY tariff_code").fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM tariffs WHERE fuel_type = ? ORDER BY tariff_code",
                (fuel_type.value,),
            ).fetchall()
        return [
            TariffAgreement(
                tariff_code=r["tariff_code"],
                display_name=r["display_name"],
                fuel_type=FuelType(r["fuel_type"]),
                unit_rate_pence=r["unit_rate_pence"],
                standing_charge_pence=r["standing_charge_pence"],
                exit_fee_pence=r["exit_fee_pence"],
                valid_from=r["valid_from"],
                valid_to=r["valid_to"],
            )
            for r in rows
        ]

    def upsert_bill(self, bill: BillStatement) -> None:
        self.upsert_bills([bill])

    def upsert_bills(self, bills: list[BillStatement]) -> None:
        if not bills:
            return
        with self.conn:
            self.conn.executemany(
                """
                INSERT INTO bills (
                    statement_id, account_number, period_start, period_end,
                    amount_pence, issued_at, pdf_url
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(statement_id) DO UPDATE SET
                    account_number = excluded.account_number,
                    period_start = excluded.period_start,
                    period_end = excluded.period_end,
                    amount_pence = excluded.amount_pence,
                    issued_at = excluded.issued_at,
                    pdf_url = excluded.pdf_url
                """,
                [
                    (
                        b.statement_id,
                        b.account_number,
                        b.period_start,
                        b.period_end,
                        b.amount_pence,
                        b.issued_at,
                        b.pdf_url,
                    )
                    for b in bills
                ],
            )

    def upsert_autopay(self, schedule: AutoPaySchedule) -> None:
        now = _utc_now()
        with self.conn:
            self.conn.execute(
                """
                INSERT INTO autopay_schedule (
                    account_number, amount_pence, collection_day, is_active, updated_at
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(account_number) DO UPDATE SET
                    amount_pence = excluded.amount_pence,
                    collection_day = excluded.collection_day,
                    is_active = excluded.is_active,
                    updated_at = excluded.updated_at
                """,
                (
                    schedule.account_number,
                    schedule.amount_pence,
                    schedule.collection_day,
                    int(schedule.is_active),
                    now,
                ),
            )

    def get_autopay(self, account_number: str) -> Optional[AutoPaySchedule]:
        row = self.conn.execute(
            "SELECT * FROM autopay_schedule WHERE account_number = ?",
            (account_number,),
        ).fetchone()
        if not row:
            return None
        return AutoPaySchedule(
            account_number=row["account_number"],
            amount_pence=row["amount_pence"],
            collection_day=row["collection_day"],
            is_active=bool(row["is_active"]),
        )

    def list_bills(self, account_number: str) -> list[BillStatement]:
        rows = self.conn.execute(
            "SELECT * FROM bills WHERE account_number = ? ORDER BY period_end DESC",
            (account_number,),
        ).fetchall()
        return [
            BillStatement(
                statement_id=r["statement_id"],
                account_number=r["account_number"],
                period_start=r["period_start"],
                period_end=r["period_end"],
                amount_pence=r["amount_pence"],
                issued_at=r["issued_at"],
                pdf_url=r["pdf_url"],
            )
            for r in rows
        ]

    def upsert_perk(self, perk: PerkOffer) -> None:
        self.conn.execute(
            """
            INSERT INTO perks (perk_id, title, description, is_claimed, expires_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(perk_id) DO UPDATE SET
                title = excluded.title,
                description = excluded.description,
                is_claimed = excluded.is_claimed,
                expires_at = excluded.expires_at
            """,
            (perk.perk_id, perk.title, perk.description, int(perk.is_claimed), perk.expires_at),
        )
        self.conn.commit()

    def replace_perks(self, perks: list[PerkOffer]) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM perks")
            for perk in perks:
                self.conn.execute(
                    """
                    INSERT INTO perks (perk_id, title, description, is_claimed, expires_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (perk.perk_id, perk.title, perk.description, int(perk.is_claimed), perk.expires_at),
                )

    def mark_perk_claimed(self, perk_id: str) -> None:
        self.conn.execute(
            "UPDATE perks SET is_claimed = 1 WHERE perk_id = ?",
            (perk_id,),
        )
        self.conn.commit()

    def list_perks(self) -> list[PerkOffer]:
        rows = self.conn.execute("SELECT * FROM perks ORDER BY perk_id").fetchall()
        return [
            PerkOffer(
                perk_id=r["perk_id"],
                title=r["title"],
                description=r["description"],
                is_claimed=bool(r["is_claimed"]),
                expires_at=r["expires_at"],
            )
            for r in rows
        ]

    def create_draft(
        self,
        mutation_type: MutationType,
        payload: dict[str, Any],
        idempotency_key: str,
        reason: str = "",
    ) -> ActionDraft:
        now = _utc_now()
        row = self.conn.execute(
            "SELECT COALESCE(MAX(seq), 0) + 1 AS next_seq FROM action_drafts"
        ).fetchone()
        next_seq = int(row["next_seq"])
        draft_id = f"D-{next_seq:03d}"
        try:
            self.conn.execute(
                """
                INSERT INTO action_drafts (
                    draft_id, mutation_type, payload_json, idempotency_key,
                    status, reason, created_at, updated_at, result_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL)
                """,
                (
                    draft_id,
                    mutation_type.value,
                    json.dumps(payload),
                    idempotency_key,
                    DraftStatus.PENDING.value,
                    reason,
                    now,
                    now,
                ),
            )
            self.conn.commit()
        except sqlite3.IntegrityError as exc:
            self.conn.rollback()
            raise GuardrailError(
                f"Duplicate idempotency_key: {idempotency_key}"
            ) from exc

        return ActionDraft(
            draft_id=draft_id,
            mutation_type=mutation_type,
            payload=payload,
            idempotency_key=idempotency_key,
            status=DraftStatus.PENDING,
            reason=reason,
            created_at=now,
            updated_at=now,
            result=None,
        )

    def _row_to_draft(self, row: sqlite3.Row) -> ActionDraft:
        return ActionDraft(
            draft_id=row["draft_id"],
            mutation_type=MutationType(row["mutation_type"]),
            payload=json.loads(row["payload_json"]),
            idempotency_key=row["idempotency_key"],
            status=DraftStatus(row["status"]),
            reason=row["reason"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            result=json.loads(row["result_json"]) if row["result_json"] else None,
        )

    def get_draft(self, draft_id: str) -> ActionDraft:
        row = self.conn.execute(
            "SELECT * FROM action_drafts WHERE draft_id = ?",
            (draft_id,),
        ).fetchone()
        if row is None:
            raise NotFoundError(f"Draft not found: {draft_id}")
        return self._row_to_draft(row)

    def get_draft_by_idempotency_key(self, idempotency_key: str) -> Optional[ActionDraft]:
        row = self.conn.execute(
            "SELECT * FROM action_drafts WHERE idempotency_key = ?",
            (idempotency_key,),
        ).fetchone()
        return self._row_to_draft(row) if row is not None else None

    def list_drafts(self, status: Optional[DraftStatus] = None) -> list[ActionDraft]:
        if status is None:
            rows = self.conn.execute("SELECT * FROM action_drafts ORDER BY seq ASC").fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM action_drafts WHERE status = ? ORDER BY seq ASC",
                (status.value,),
            ).fetchall()
        return [self._row_to_draft(r) for r in rows]

    def update_draft_status(
        self,
        draft_id: str,
        status: DraftStatus,
        reason: Optional[str] = None,
        result: Optional[dict[str, Any]] = None,
    ) -> ActionDraft:
        existing = self.get_draft(draft_id)
        now = _utc_now()
        new_reason = reason if reason is not None else existing.reason
        result_json = json.dumps(result) if result is not None else (
            json.dumps(existing.result) if existing.result is not None else None
        )
        self.conn.execute(
            """
            UPDATE action_drafts
            SET status = ?, reason = ?, updated_at = ?, result_json = ?
            WHERE draft_id = ?
            """,
            (status.value, new_reason, now, result_json, draft_id),
        )
        self.conn.commit()
        return self.get_draft(draft_id)

    def append_audit(
        self,
        action: str,
        mutation_type: str,
        actor: str,
        status: str,
        details: Optional[dict[str, Any]] = None,
        draft_id: Optional[str] = None,
    ) -> AuditEntry:
        now = _utc_now()
        payload = details or {}
        cur = self.conn.execute(
            """
            INSERT INTO audit_log (action, mutation_type, actor, status, details_json, draft_id, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (action, mutation_type, actor, status, json.dumps(payload), draft_id, now),
        )
        self.conn.commit()
        return AuditEntry(
            entry_id=cur.lastrowid,
            action=action,
            mutation_type=mutation_type,
            actor=actor,
            status=status,
            details=payload,
            draft_id=draft_id,
            created_at=now,
        )

    def list_audit_log(self, limit: int = 100) -> list[AuditEntry]:
        rows = self.conn.execute(
            "SELECT * FROM audit_log ORDER BY entry_id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [
            AuditEntry(
                entry_id=r["entry_id"],
                action=r["action"],
                mutation_type=r["mutation_type"],
                actor=r["actor"],
                status=r["status"],
                details=json.loads(r["details_json"]),
                draft_id=r["draft_id"],
                created_at=r["created_at"],
            )
            for r in rows
        ]

    def set_alert_state(self, alert_key: str, state: dict[str, Any]) -> None:
        now = _utc_now()
        self.conn.execute(
            """
            INSERT INTO alert_state (alert_key, state_json, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(alert_key) DO UPDATE SET
                state_json = excluded.state_json,
                updated_at = excluded.updated_at
            """,
            (alert_key, json.dumps(state), now),
        )
        self.conn.commit()

    def get_alert_state(self, alert_key: str) -> Optional[dict[str, Any]]:
        row = self.conn.execute(
            "SELECT state_json FROM alert_state WHERE alert_key = ?",
            (alert_key,),
        ).fetchone()
        return json.loads(row["state_json"]) if row is not None else None

    def set_sync_timestamp(self, scope: str, synced_at: Optional[str] = None) -> str:
        ts = synced_at or _utc_now()
        self.set_alert_state(f"sync_meta:{scope}", {"synced_at": ts})
        return ts

    def get_sync_timestamp(self, scope: str) -> Optional[str]:
        state = self.get_alert_state(f"sync_meta:{scope}")
        if state is None:
            return None
        val = state.get("synced_at")
        return str(val) if val is not None else None

    def upsert_saving_session_run(self, run: SavingSessionRun) -> None:
        now = run.updated_at or _utc_now()
        snapshots_payload = [
            {
                "device_sn": s.device_sn,
                "name": s.name,
                "power_on": s.power_on,
                "mode": s.mode,
                "target_temp_c": s.target_temp_c,
                "heat_level": s.heat_level,
                "captured_at": s.captured_at,
            }
            for s in run.snapshots
        ]
        self.conn.execute(
            """
            INSERT INTO saving_session_runs (
                session_id, start_at, end_at, status, snapshots_json, notes, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(session_id) DO UPDATE SET
                start_at = excluded.start_at,
                end_at = excluded.end_at,
                status = excluded.status,
                snapshots_json = excluded.snapshots_json,
                notes = excluded.notes,
                updated_at = excluded.updated_at
            """,
            (
                run.session_id,
                run.start_at,
                run.end_at,
                run.status.value,
                json.dumps(snapshots_payload),
                run.notes,
                now,
            ),
        )
        self.conn.commit()

    def get_saving_session_run(self, session_id: str) -> Optional[SavingSessionRun]:
        row = self.conn.execute(
            "SELECT * FROM saving_session_runs WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        if row is None:
            return None
        return self._row_to_saving_session_run(row)

    def list_saving_session_runs(self, limit: int = 50) -> list[SavingSessionRun]:
        rows = self.conn.execute(
            "SELECT * FROM saving_session_runs ORDER BY start_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [self._row_to_saving_session_run(r) for r in rows]

    @staticmethod
    def _row_to_saving_session_run(row: sqlite3.Row) -> SavingSessionRun:
        raw_snaps = json.loads(row["snapshots_json"])
        snapshots = [
            HeaterSnapshot(
                device_sn=s["device_sn"],
                name=s["name"],
                power_on=bool(s["power_on"]),
                mode=str(s["mode"]),
                target_temp_c=int(s["target_temp_c"]),
                heat_level=int(s["heat_level"]),
                captured_at=str(s.get("captured_at") or ""),
            )
            for s in raw_snaps
        ]
        return SavingSessionRun(
            session_id=row["session_id"],
            start_at=row["start_at"],
            end_at=row["end_at"],
            status=SavingSessionRunStatus(row["status"]),
            snapshots=snapshots,
            updated_at=row["updated_at"],
            notes=row["notes"],
        )
