"""Domain models, enums, and exception hierarchy for erniectrl."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional


class FuelType(str, Enum):
    ELECTRICITY = "electricity"
    GAS = "gas"


class DraftStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXECUTED = "executed"
    FAILED = "failed"


class MutationType(str, Enum):
    METER_READING = "meter_reading"
    AUTOPAY_CHANGE = "autopay_change"
    ONEOFF_PAYMENT = "oneoff_payment"
    REFUND_REQUEST = "refund_request"
    TARIFF_SWITCH = "tariff_switch"
    PERK_OPT_IN = "perk_opt_in"
    WHEEL_SPIN = "wheel_spin"


class TransportMode(str, Enum):
    AUTO = "auto"
    API = "api"
    BROWSER = "browser"


class ErnieError(Exception):
    """Base exception for all erniectrl errors."""


class AuthError(ErnieError):
    """Raised when authentication or credentials fail."""


class TransportError(ErnieError):
    """Raised when API or browser transport fails."""


class GuardrailError(ErnieError):
    """Raised when a mutation violates draft-first or safety guardrails."""


class ValidationError(ErnieError):
    """Raised when input parameters fail domain validation."""


class NotFoundError(ErnieError):
    """Raised when a requested entity or draft does not exist."""


@dataclass
class AccountSnapshot:
    account_number: str
    balance_pence: int
    status: str = "active"
    holder_name: str = ""
    updated_at: str = ""


@dataclass
class MeterPoint:
    meter_id: str  # MPAN (electricity) or MPRN (gas)
    fuel_type: FuelType
    serial_number: str = ""
    is_smart: bool = True
    account_number: str = ""


@dataclass
class ConsumptionInterval:
    meter_id: str
    fuel_type: FuelType
    start_at: str
    end_at: str
    kwh: float


@dataclass
class TariffAgreement:
    tariff_code: str
    display_name: str
    fuel_type: FuelType
    unit_rate_pence: float
    standing_charge_pence: float
    exit_fee_pence: int = 0
    valid_from: str = ""
    valid_to: str = ""


@dataclass
class BillStatement:
    statement_id: str
    account_number: str
    period_start: str
    period_end: str
    amount_pence: int
    issued_at: str = ""
    pdf_url: str = ""


@dataclass
class AutoPaySchedule:
    account_number: str
    amount_pence: int
    collection_day: int
    is_active: bool = True


@dataclass
class PerkOffer:
    perk_id: str
    title: str
    description: str = ""
    is_claimed: bool = False
    expires_at: str = ""


@dataclass
class ActionDraft:
    draft_id: str
    mutation_type: MutationType
    payload: dict[str, Any]
    idempotency_key: str
    status: DraftStatus = DraftStatus.PENDING
    reason: str = ""
    created_at: str = ""
    updated_at: str = ""
    result: Optional[dict[str, Any]] = None


@dataclass
class AuditEntry:
    entry_id: Optional[int]
    action: str
    mutation_type: str
    actor: str
    status: str
    details: dict[str, Any] = field(default_factory=dict)
    draft_id: Optional[str] = None
    created_at: str = ""
