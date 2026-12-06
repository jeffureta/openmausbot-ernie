"""Strict Draft-First guardrails engine for erniectrl."""

from __future__ import annotations

from typing import Any, Callable

from erniectrl.models import (
    ActionDraft,
    DraftStatus,
    GuardrailError,
    MutationType,
    ValidationError,
)
from erniectrl.store import SQLiteStore

DRAFT_REQUIRED_MUTATIONS: frozenset[MutationType] = frozenset(
    {
        MutationType.METER_READING,
        MutationType.AUTOPAY_CHANGE,
        MutationType.ONEOFF_PAYMENT,
        MutationType.REFUND_REQUEST,
        MutationType.TARIFF_SWITCH,
    }
)

HARMLESS_PERK_MUTATIONS: frozenset[MutationType] = frozenset(
    {
        MutationType.PERK_OPT_IN,
        MutationType.WHEEL_SPIN,
    }
)


def _validate_amount_gbp(payload: dict[str, Any]) -> None:
    amount = payload.get("amount_gbp")
    if not isinstance(amount, (int, float)) or amount < 1 or amount > 5000:
        raise ValidationError(
            f"amount_gbp must be between 1 and 5000 GBP, got {amount!r}"
        )


def _validate_payload(mutation_type: MutationType, payload: dict[str, Any]) -> None:
    if mutation_type == MutationType.METER_READING:
        reading = payload.get("reading")
        if not isinstance(reading, (int, float)) or reading <= 0:
            raise ValidationError(
                f"Meter reading must be positive, got {reading!r}"
            )
    elif mutation_type == MutationType.AUTOPAY_CHANGE:
        _validate_amount_gbp(payload)
        day = payload.get("collection_day")
        if not isinstance(day, int) or day < 1 or day > 28:
            raise ValidationError(
                f"collection_day must be an integer between 1 and 28, got {day!r}"
            )
    elif mutation_type in (MutationType.ONEOFF_PAYMENT, MutationType.REFUND_REQUEST):
        _validate_amount_gbp(payload)
    elif mutation_type == MutationType.TARIFF_SWITCH:
        tariff_code = payload.get("tariff_code")
        if not isinstance(tariff_code, str) or not tariff_code.strip():
            raise ValidationError("tariff_code must be a non-empty string")


class GuardrailsEngine:
    """Enforces Strict Draft-First, input bounds, idempotency, and audit logging."""

    def __init__(self, store: SQLiteStore) -> None:
        self.store = store

    def stage_draft(
        self,
        mutation_type: MutationType,
        payload: dict[str, Any],
        idempotency_key: str,
        reason: str = "",
        actor: str = "agent",
    ) -> ActionDraft:
        if not idempotency_key or not idempotency_key.strip():
            raise ValidationError("idempotency_key must be non-empty")
        if mutation_type not in DRAFT_REQUIRED_MUTATIONS:
            raise GuardrailError(
                f"Mutation {mutation_type.value} does not use draft staging"
            )
        _validate_payload(mutation_type, payload)

        draft = self.store.create_draft(
            mutation_type=mutation_type,
            payload=payload,
            idempotency_key=idempotency_key,
            reason=reason,
        )
        self.store.append_audit(
            action="draft_staged",
            mutation_type=mutation_type.value,
            actor=actor,
            status=draft.status.value,
            details={"payload": payload, "idempotency_key": idempotency_key},
            draft_id=draft.draft_id,
        )
        return draft

    def approve_draft(self, draft_id: str, actor: str = "user") -> ActionDraft:
        draft = self.store.get_draft(draft_id)
        if draft.status != DraftStatus.PENDING:
            raise GuardrailError(
                f"Cannot approve draft {draft_id} in status {draft.status.value}"
            )
        updated = self.store.update_draft_status(draft_id, DraftStatus.APPROVED)
        self.store.append_audit(
            action="draft_approved",
            mutation_type=updated.mutation_type.value,
            actor=actor,
            status=updated.status.value,
            draft_id=draft_id,
        )
        return updated

    def reject_draft(
        self, draft_id: str, reason: str = "", actor: str = "user"
    ) -> ActionDraft:
        draft = self.store.get_draft(draft_id)
        if draft.status != DraftStatus.PENDING:
            raise GuardrailError(
                f"Cannot reject draft {draft_id} in status {draft.status.value}"
            )
        updated = self.store.update_draft_status(
            draft_id, DraftStatus.REJECTED, reason=reason
        )
        self.store.append_audit(
            action="draft_rejected",
            mutation_type=updated.mutation_type.value,
            actor=actor,
            status=updated.status.value,
            details={"reason": reason},
            draft_id=draft_id,
        )
        return updated

    def execute_draft(
        self,
        draft_id: str,
        executor: Callable[[ActionDraft], dict[str, Any]],
        actor: str = "system",
    ) -> ActionDraft:
        draft = self.store.get_draft(draft_id)
        if draft.status != DraftStatus.APPROVED:
            raise GuardrailError(
                f"Draft {draft_id} must be approved before execution (current: {draft.status.value})"
            )
        try:
            result = executor(draft)
        except Exception as exc:
            failed = self.store.update_draft_status(
                draft_id, DraftStatus.FAILED, result={"error": str(exc)}
            )
            self.store.append_audit(
                action="draft_execution_failed",
                mutation_type=failed.mutation_type.value,
                actor=actor,
                status=failed.status.value,
                details={"error": str(exc)},
                draft_id=draft_id,
            )
            raise

        executed = self.store.update_draft_status(
            draft_id, DraftStatus.EXECUTED, result=result
        )
        self.store.append_audit(
            action="draft_executed",
            mutation_type=executed.mutation_type.value,
            actor=actor,
            status=executed.status.value,
            details={"result": result},
            draft_id=draft_id,
        )
        return executed

    def execute_harmless_perk(
        self,
        mutation_type: MutationType,
        payload: dict[str, Any],
        executor: Callable[[dict[str, Any]], dict[str, Any]],
        actor: str = "user",
    ) -> dict[str, Any]:
        if mutation_type not in HARMLESS_PERK_MUTATIONS:
            raise GuardrailError(
                f"Mutation {mutation_type.value} requires Strict Draft-First approval"
            )
        result = executor(payload)
        self.store.append_audit(
            action="perk_executed",
            mutation_type=mutation_type.value,
            actor=actor,
            status="executed",
            details={"payload": payload, "result": result},
        )
        return result
