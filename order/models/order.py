
from enum import Enum
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field


class OrderStatus(str, Enum):
    PENDING = "PENDING"
    CONFIRMED = "CONFIRMED"
    CANCELLED = "CANCELLED"


class OrderCreate(BaseModel):
    event_id: str = Field(min_length=1)
    quantity: int = Field(gt=0)
    email: EmailStr


class OrderResponse(BaseModel):
    order_id: UUID
    event_id: str
    quantity: int
    email: EmailStr
    status: OrderStatus
