from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from mediaforge.models.amazon_script_tools import ScriptInput, ScriptOutput


class CandidateSource(BaseModel):
    run_id: UUID
    attempt: int
    mode: str
    site: str
    url: str
    collected_at: datetime | None
    sources_observed: int
    sample_count: int | None
    facts: dict
    assumptions: dict
    missing: list[str]


class CandidateDecision(BaseModel):
    status: Literal["pending", "adopted", "declined"] = "pending"
    evidence_needed: str = Field(default="", max_length=2000)
    rationale: str = Field(default="", max_length=2000)
    sku: str = Field(default="", max_length=255)
    assignee: str = Field(default="", max_length=120)


class ResearchCandidate(CandidateDecision):
    asin: str
    sources: list[CandidateSource]


class SavedToolResult(BaseModel):
    project: str = Field(min_length=1, max_length=100)
    inputs: ScriptInput
    report: ScriptOutput


class ToolDownload(BaseModel):
    project: str = Field(min_length=1, max_length=100)
    report_id: UUID
