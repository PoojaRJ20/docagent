"""
Pydantic schemas shared across the API layer and the agent core.
"""
from __future__ import annotations

from typing import List, Literal, Optional
from pydantic import BaseModel, Field


class AgentRequest(BaseModel):
    request: str = Field(..., min_length=3, description="Natural language request from the user")


class PlanStep(BaseModel):
    """One item of the agent's self-generated TODO list."""
    id: int
    title: str
    format: Literal["paragraph", "bullets", "table"] = "paragraph"
    instructions: str
    depends_on_context: bool = True


class ExecutedStep(PlanStep):
    """A plan step after execution, carrying its generated content."""
    content: object  # str for paragraph/bullets, dict[headers/rows] for table
    status: Literal["success", "fallback"] = "success"


class AgentResponse(BaseModel):
    request: str
    document_type: str
    plan: List[PlanStep]
    execution_log: List[str]
    assumptions: List[str]
    document_filename: str
    download_url: str
    summary: str
