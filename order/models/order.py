from datetime import datetime
from decimal import Decimal
from enum import Enum
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field


class OrderStatus(str, Enum):
    PENDING = "PENDING"
    CONFIRMED = "CONFIRMED"
    CANCELLED = "CANCELLED"
    FAILED = "FAILED"


class OrderCreate(BaseModel):
    event_id: int = Field(gt=0)
    quantity: int = Field(gt=0)
    email: EmailStr
    customer_id: UUID | None = None


class OrderResponse(BaseModel):
    order_id: UUID
    customer_id: UUID
    event_id: int
    quantity: int
    email: EmailStr
    created_at: datetime
    total_amount: Decimal
    status: OrderStatus