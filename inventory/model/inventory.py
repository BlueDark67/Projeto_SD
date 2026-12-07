from uuid import UUID

from pydantic import BaseModel, Field


# Limite para que valores enormes deem 422 em vez de rebentarem no SQLite.
MAX_INTEGER = 2_147_483_647


class StockSet(BaseModel):
    event_id: int = Field(gt=0, le=MAX_INTEGER)
    total_tickets: int = Field(ge=0, le=MAX_INTEGER)


class Stock(BaseModel):
    event_id: int
    total_tickets: int
    available_tickets: int


class ReserveRequest(BaseModel):
    order_id: UUID
    event_id: int = Field(gt=0, le=MAX_INTEGER)
    quantity: int = Field(gt=0, le=MAX_INTEGER)


class Reservation(ReserveRequest):
    status: str


class ReleaseRequest(BaseModel):
    order_id: UUID


class Release(ReleaseRequest):
    status: str
