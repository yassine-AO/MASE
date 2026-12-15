"""Deterministic Brainstorm implementations for offline integration tests."""

from backend.agents import BaseAgent
from backend.core.registry import (
    BRAINSTORM_CRITIC_ID,
    BRAINSTORM_FEASIBILITY_ID,
    BRAINSTORM_GENERATOR_ID,
    BRAINSTORM_SYNTHESIZER_ID,
    AgentRegistry,
)
from backend.schemas.agent import AgentContext, AgentDefinition, AgentResult
from backend.schemas.enums import AgentExecutionStatus


class MockAgent(BaseAgent):
    catalog_id: str

    def __init__(self, registry: AgentRegistry) -> None:
        self._definition = registry.get(self.catalog_id)

    @property
    def definition(self) -> AgentDefinition:
        return self._definition

    def success(self, context: AgentContext, **output: str) -> AgentResult:
        return AgentResult(
            agent_id=self.agent_id,
            step_id=context.step_id,
            status=AgentExecutionStatus.SUCCESS,
            output=output,
        )


class MockGenerator(MockAgent):
    catalog_id = BRAINSTORM_GENERATOR_ID

    async def execute(self, context: AgentContext) -> AgentResult:
        return self.success(context, idea=f"Campus pilot for {context.user_input}")


class MockCritic(MockAgent):
    catalog_id = BRAINSTORM_CRITIC_ID

    async def execute(self, context: AgentContext) -> AgentResult:
        idea = context.previous_outputs["generate"]["idea"]
        return self.success(context, risk=f"Low participation in {idea}")


class MockFeasibility(MockAgent):
    catalog_id = BRAINSTORM_FEASIBILITY_ID

    async def execute(self, context: AgentContext) -> AgentResult:
        idea = context.previous_outputs["generate"]["idea"]
        return self.success(context, action=f"Test {idea} with ten volunteers")


class MockSynthesizer(MockAgent):
    catalog_id = BRAINSTORM_SYNTHESIZER_ID

    async def execute(self, context: AgentContext) -> AgentResult:
        inputs = context.previous_outputs
        sections = [inputs["generate"]["idea"]]
        if "critique" in inputs:
            sections.append(inputs["critique"]["risk"])
        if "feasibility" in inputs:
            sections.append(inputs["feasibility"]["action"])
        return self.success(context, summary=" | ".join(sections))
