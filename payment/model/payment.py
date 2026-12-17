import re
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Annotated
from uuid import UUID

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    field_serializer,
    field_validator,
)


AMOUNT_PATTERN = r"(0|[1-9][0-9]*)\.[0-9]{2}"
TIMESTAMP_PATTERN = (
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt]"
    r"[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?"
    r"(?:[Zz]|[+-][0-9]{2}:[0-9]{2})"
)


def validate_amount(value: str) -> str:
    if re.fullmatch(AMOUNT_PATTERN, value) is None:
        raise ValueError("Amount must have exactly two decimal places")
    if Decimal(value) <= 0:
        raise ValueError("Amount must be greater than zero")
    return value


PaymentAmount = Annotated[
    str,
    Field(strict=True, pattern=f"^{AMOUNT_PATTERN}$"),
    AfterValidator(validate_amount),
]


class PaymentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_id: UUID
    amount: PaymentAmount


class PaymentStatus(str, Enum):
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"


class Payment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    order_id: UUID
    amount: PaymentAmount
    status: PaymentStatus
    processed_at: AwareDatetime

    @field_validator("processed_at", mode="before")
    @classmethod
    def validate_timestamp_input(cls, value: object) -> object:
        if isinstance(value, datetime):
            return value
        if isinstance(value, str) and re.fullmatch(TIMESTAMP_PATTERN, value):
            return value
        raise ValueError("Processed timestamp must be a timezone-aware RFC 3339 datetime")

    @field_validator("processed_at")
    @classmethod
    def normalize_timestamp(cls, value: datetime) -> datetime:
        return value.astimezone(timezone.utc)

    @field_serializer("processed_at", when_used="json")
    def serialize_timestamp(self, value: datetime) -> str:
        return value.isoformat().replace("+00:00", "Z")


class PaymentLookupStatus(str, Enum):
    CANCELLED = "CANCELLED"
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    PROCESSING = "PROCESSING"
    NOT_FOUND = "NOT_FOUND"


class PaymentLookup(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_id: UUID
    status: PaymentLookupStatus
    payment: Payment | None = None
