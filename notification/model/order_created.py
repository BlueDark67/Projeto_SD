from typing import Literal

from pydantic import BaseModel, Field


class OrderCreated(BaseModel):
    type: Literal["OrderCreated"]
    order_id: str = Field(min_length=1)
    email: str = Field(min_length=1)