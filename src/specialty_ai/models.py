"""Domain models shared by the rules engine, the agents and the intake pipeline."""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class ClassOfBusiness(StrEnum):
    MARINE_CARGO = "marine_cargo"
    COMMERCIAL_PROPERTY = "commercial_property"
    CYBER = "cyber"
    PROFESSIONAL_INDEMNITY = "professional_indemnity"


class Submission(BaseModel):
    submission_id: str
    version: int = 1
    broker: str
    insured_name: str
    class_of_business: ClassOfBusiness
    activity: str
    details: dict[str, Any] = Field(default_factory=dict)

    @property
    def idempotency_key(self) -> str:
        # A broker can resend the same submission. The same id and version must never produce two decisions.
        return f"{self.submission_id}:v{self.version}"


class Appetite(StrEnum):
    IN = "in_appetite"
    REFER = "refer"
    OUT = "out_of_appetite"
    INFO_REQUIRED = "information_required"


class Recommendation(StrEnum):
    QUOTE = "quote"
    REFER = "refer"
    DECLINE = "decline"
    REQUEST_INFO = "request_information"


class RuleHit(BaseModel):
    rule_id: str
    outcome: Appetite
    reason: str


class Indication(BaseModel):
    exposure: float
    base_rate_pct: float
    loads_pct: dict[str, float] = Field(default_factory=dict)
    premium: float
    deductible: float
    limit: float | None = None


class Assessment(BaseModel):
    """What the rules engine decided. The LLM never changes any field in here."""

    appetite: Appetite
    recommendation: Recommendation
    rule_hits: list[RuleHit] = Field(default_factory=list)
    missing_fields: list[str] = Field(default_factory=list)
    indication: Indication | None = None
    within_delegated_authority: bool = False
