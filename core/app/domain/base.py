"""Shared pydantic base model for all domain objects."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class DomainModel(BaseModel):
    """Immutable, strict-ish model: unknown fields are errors, values are validated on creation."""

    model_config = ConfigDict(frozen=True, extra="forbid", validate_default=True)


class MutableDomainModel(BaseModel):
    """For state objects that brokers update in place (orders, positions)."""

    model_config = ConfigDict(extra="forbid", validate_assignment=True)
