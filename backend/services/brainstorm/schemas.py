"""Structured input/output contracts for the Brainstorm service and agents."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from backend.schemas.enums import NonEmptyStr
from backend.schemas.events import TraceEvent
from backend.schemas.metrics import RunExecutionSummary
from backend.schemas.run import RunState


class BrainstormIdea(BaseModel):
    """Single candidate idea produced by the Idea Generator."""

    model_config = ConfigDict(extra="forbid")

    id: NonEmptyStr
    title: NonEmptyStr
    description: NonEmptyStr
    target_users: list[NonEmptyStr] = Field(default_factory=list)
    value_proposition: NonEmptyStr


class GeneratorOutput(BaseModel):
    """Structured output returned by brainstorm.generator."""

    model_config = ConfigDict(extra="forbid")

    topic: NonEmptyStr
    ideas: list[BrainstormIdea] = Field(min_length=1)
    assumptions: list[NonEmptyStr] = Field(default_factory=list)


class IdeaCritique(BaseModel):
    """Critical evaluation of a single candidate idea."""

    model_config = ConfigDict(extra="forbid")

    idea_id: NonEmptyStr
    strengths: list[NonEmptyStr] = Field(default_factory=list)
    weaknesses: list[NonEmptyStr] = Field(default_factory=list)
    risks: list[NonEmptyStr] = Field(default_factory=list)
    contradictions: list[NonEmptyStr] = Field(default_factory=list)
    severity: Literal["low", "medium", "high"]


class CriticOutput(BaseModel):
    """Structured output returned by brainstorm.critic."""

    model_config = ConfigDict(extra="forbid")

    critiques: list[IdeaCritique] = Field(min_length=1)
    overall_concerns: list[NonEmptyStr] = Field(default_factory=list)


class FeasibilityAssessment(BaseModel):
    """Practical feasibility and constraint analysis for a single candidate idea."""

    model_config = ConfigDict(extra="forbid")

    idea_id: NonEmptyStr
    technical_feasibility: Literal["low", "medium", "high"]
    resource_requirements: list[NonEmptyStr] = Field(default_factory=list)
    constraints: list[NonEmptyStr] = Field(default_factory=list)
    mitigations: list[NonEmptyStr] = Field(default_factory=list)
    recommended_next_step: NonEmptyStr


class FeasibilityOutput(BaseModel):
    """Structured output returned by brainstorm.feasibility."""

    model_config = ConfigDict(extra="forbid")

    assessments: list[FeasibilityAssessment] = Field(min_length=1)
    key_constraints: list[NonEmptyStr] = Field(default_factory=list)


class SynthesizedIdea(BaseModel):
    """Consolidated recommendation combining idea, critique, and feasibility."""

    model_config = ConfigDict(extra="forbid")

    idea_id: NonEmptyStr
    title: NonEmptyStr
    description: NonEmptyStr
    key_risks: list[NonEmptyStr] = Field(default_factory=list)
    feasibility_notes: list[NonEmptyStr] = Field(default_factory=list)
    action_plan: list[NonEmptyStr] = Field(default_factory=list)
    priority_rank: int = Field(ge=1)


class SynthesisOutput(BaseModel):
    """Final structured synthesis returned by brainstorm.synthesizer."""

    model_config = ConfigDict(extra="forbid")

    summary: NonEmptyStr
    recommended_ideas: list[SynthesizedIdea] = Field(min_length=1)
    next_steps: list[NonEmptyStr] = Field(default_factory=list)
    confidence_notes: NonEmptyStr | None = None


class BrainstormRunResult(BaseModel):
    """Complete result of a BrainstormService execution, including recorded trace."""

    model_config = ConfigDict(extra="forbid")

    run_state: RunState
    synthesis: SynthesisOutput | None = None
    trace: list[TraceEvent] = Field(default_factory=list)
    execution_summary: RunExecutionSummary | None = None
