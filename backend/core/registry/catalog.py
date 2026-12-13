"""Factory for the MVP Brainstorm agent and execution plan catalogue.

Note: Registered AgentDefinition objects are static metadata definitions only.
Production agent implementations belong to Task 05.
"""

from typing import NamedTuple

from backend.core.registry.agent_registry import AgentRegistry
from backend.core.registry.plan_registry import PlanRegistry
from backend.schemas.agent import AgentDefinition
from backend.schemas.enums import ServiceType
from backend.schemas.plan import ExecutionPlan, ExecutionStep

BRAINSTORM_GENERATOR_ID = "brainstorm.generator"
BRAINSTORM_CRITIC_ID = "brainstorm.critic"
BRAINSTORM_FEASIBILITY_ID = "brainstorm.feasibility"
BRAINSTORM_SYNTHESIZER_ID = "brainstorm.synthesizer"

BRAINSTORM_SIMPLE_PLAN_ID = "brainstorm.simple.v1"
BRAINSTORM_STANDARD_PLAN_ID = "brainstorm.standard.v1"
BRAINSTORM_ADVANCED_PLAN_ID = "brainstorm.advanced.v1"


class MvpCatalog(NamedTuple):
    """Container holding independent, validated AgentRegistry and PlanRegistry instances."""

    agent_registry: AgentRegistry
    plan_registry: PlanRegistry


def _mvp_brainstorm_agents() -> list[AgentDefinition]:
    """Return fresh MVP Brainstorm AgentDefinition metadata objects."""
    return [
        AgentDefinition(
            agent_id=BRAINSTORM_GENERATOR_ID,
            name="Idea Generator",
            description="Generate relevant ideas and possible solutions.",
            service=ServiceType.BRAINSTORM,
            capabilities=["idea_generation"],
            required_tools=["llm"],
        ),
        AgentDefinition(
            agent_id=BRAINSTORM_CRITIC_ID,
            name="Critic",
            description="Identify weaknesses, contradictions and risks.",
            service=ServiceType.BRAINSTORM,
            capabilities=["critique", "risk_identification"],
            required_tools=["llm"],
        ),
        AgentDefinition(
            agent_id=BRAINSTORM_FEASIBILITY_ID,
            name="Feasibility Analyst",
            description="Assess practical feasibility and constraints.",
            service=ServiceType.BRAINSTORM,
            capabilities=["feasibility_analysis", "constraint_evaluation"],
            required_tools=["llm"],
        ),
        AgentDefinition(
            agent_id=BRAINSTORM_SYNTHESIZER_ID,
            name="Synthesizer",
            description="Consolidate previous results into the final answer.",
            service=ServiceType.BRAINSTORM,
            capabilities=["synthesis"],
            required_tools=["llm"],
        ),
    ]


def _mvp_brainstorm_plans() -> list[ExecutionPlan]:
    """Return fresh MVP Brainstorm ExecutionPlan definitions."""
    return [
        ExecutionPlan(
            plan_id=BRAINSTORM_SIMPLE_PLAN_ID,
            service=ServiceType.BRAINSTORM,
            steps=[
                ExecutionStep(
                    step_id="generate",
                    agent_id=BRAINSTORM_GENERATOR_ID,
                    description="Generate initial ideas.",
                ),
                ExecutionStep(
                    step_id="synthesize",
                    agent_id=BRAINSTORM_SYNTHESIZER_ID,
                    depends_on=["generate"],
                    description="Consolidate generated ideas into a concise final answer.",
                ),
            ],
            final_step_id="synthesize",
        ),
        ExecutionPlan(
            plan_id=BRAINSTORM_STANDARD_PLAN_ID,
            service=ServiceType.BRAINSTORM,
            steps=[
                ExecutionStep(
                    step_id="generate",
                    agent_id=BRAINSTORM_GENERATOR_ID,
                    description="Generate relevant ideas and candidate solutions.",
                ),
                ExecutionStep(
                    step_id="critique",
                    agent_id=BRAINSTORM_CRITIC_ID,
                    depends_on=["generate"],
                    description="Identify weaknesses, contradictions, and risks.",
                ),
                ExecutionStep(
                    step_id="synthesize",
                    agent_id=BRAINSTORM_SYNTHESIZER_ID,
                    depends_on=["critique"],
                    description="Consolidate ideas and critique into the final answer.",
                ),
            ],
            final_step_id="synthesize",
        ),
        ExecutionPlan(
            plan_id=BRAINSTORM_ADVANCED_PLAN_ID,
            service=ServiceType.BRAINSTORM,
            steps=[
                ExecutionStep(
                    step_id="generate",
                    agent_id=BRAINSTORM_GENERATOR_ID,
                    description="Generate relevant ideas and candidate solutions.",
                ),
                ExecutionStep(
                    step_id="critique",
                    agent_id=BRAINSTORM_CRITIC_ID,
                    depends_on=["generate"],
                    description="Identify weaknesses, contradictions, and risks.",
                ),
                ExecutionStep(
                    step_id="feasibility",
                    agent_id=BRAINSTORM_FEASIBILITY_ID,
                    depends_on=["generate"],
                    description="Assess practical feasibility and technical constraints.",
                ),
                ExecutionStep(
                    step_id="synthesize",
                    agent_id=BRAINSTORM_SYNTHESIZER_ID,
                    depends_on=["critique", "feasibility"],
                    description="Consolidate ideas, critique, and feasibility into the final answer.",
                ),
            ],
            final_step_id="synthesize",
        ),
    ]


def build_mvp_catalog() -> MvpCatalog:
    """Build and return a fresh, validated MVP Brainstorm catalogue."""
    agent_registry = AgentRegistry()
    for definition in _mvp_brainstorm_agents():
        agent_registry.register(definition)

    plan_registry = PlanRegistry(agent_registry)
    for plan in _mvp_brainstorm_plans():
        plan_registry.register(plan)

    return MvpCatalog(agent_registry=agent_registry, plan_registry=plan_registry)
