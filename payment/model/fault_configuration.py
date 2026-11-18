from pydantic import BaseModel, ConfigDict, Field


class FaultConfiguration(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    error_rate: float = Field(
        strict=True, ge=0, le=1, allow_inf_nan=False,
        description="Failure probability: 0.8 means 80%",
    )
    delay_seconds: float = Field(
        strict=True, ge=0, allow_inf_nan=False,
        description="Artificial processing delay in seconds",
    )
