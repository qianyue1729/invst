"""Shared primitives for versioned, closed-world contracts."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
NonEmptyStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
BoundedStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2048)]
OpaqueRef = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512)]


class ContractModel(BaseModel):
    """Base for all public and persistence JSON contracts.

    Contracts are immutable and reject unknown fields so a caller cannot smuggle
    authority or silently opt into a newer schema.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class TimeRange(ContractModel):
    start: datetime
    end: datetime

    @field_validator("start", "end")
    @classmethod
    def require_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timestamps must include an RFC3339 timezone")
        return value

    def model_post_init(self, context: object, /) -> None:
        del context
        if self.end < self.start:
            raise ValueError("time range end precedes start")


class PositiveBudget(ContractModel):
    limit: int = Field(gt=0)
    remaining: int = Field(ge=0)

    def model_post_init(self, context: object, /) -> None:
        del context
        if self.remaining > self.limit:
            raise ValueError("remaining budget exceeds limit")


UuidList = Annotated[list[UUID], Field(max_length=1000)]
