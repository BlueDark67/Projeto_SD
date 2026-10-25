from decimal import Decimal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class Event(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
    )

    id: int = Field(gt=0)
    name: str = Field(min_length=1)
    venue_type: str = Field(min_length=1)
    venue: str = Field(min_length=1)
    description: str = Field(min_length=1)
    city: str = Field(min_length=1)
    date: AwareDatetime
    base_price: Decimal = Field(
        ge=0,
        max_digits=10,
        decimal_places=2,
    )
    total_tickets: int = Field(gt=0)