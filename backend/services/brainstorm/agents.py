"""Concrete Brainstorm BaseAgent implementations backed by BaseLLMAdapter."""

from abc import abstractmethod
import json

from pydantic import BaseModel

from backend.adapters.llm import BaseLLMAdapter, LLMAdapterError, LLMMessage, LLMRequest, LLMResponse
from backend.agents import BaseAgent
from backend.core.registry import (
    BRAINSTORM_CRITIC_ID,
    BRAINSTORM_FEASIBILITY_ID,
    BRAINSTORM_GENERATOR_ID,
    BRAINSTORM_SYNTHESIZER_ID,
    AgentRegistry,
)
from backend.schemas.agent import AgentContext, AgentDefinition, AgentResult, ExecutionMetrics
from backend.schemas.enums import AgentExecutionStatus, ErrorCode
from backend.schemas.errors import ErrorResponse
from backend.services.brainstorm.schemas import (
    CriticOutput,
    FeasibilityOutput,
    GeneratorOutput,
    SynthesisOutput,
)


def _metrics_from_response(response: LLMResponse) -> ExecutionMetrics:
    """Convert an LLMResponse into the shared ExecutionMetrics contract."""
    usage = response.usage
    return ExecutionMetrics(
        duration_ms=response.latency_ms,
        model_name=response.model,
        prompt_tokens=usage.prompt_tokens if usage is not None else None,
        completion_tokens=usage.completion_tokens if usage is not None else None,
        total_tokens=usage.total_tokens if usage is not None else None,
    )


class _BaseBrainstormAgent(BaseAgent):
    """Shared execution, prompt-formatting, and error-handling logic for Brainstorm agents."""

    catalog_id: str
    output_schema: type[BaseModel]
    default_temperature: float = 0.7

    def __init__(
        self,
        registry: AgentRegistry,
        llm: BaseLLMAdapter,
        *,
        model: str | None = None,
        temperature: float | None = None,
    ) -> None:
        self._definition = registry.get(self.catalog_id)
        self._llm = llm
        self._model = model
        self._temperature = (
            temperature if temperature is not None else self.default_temperature
        )

    @property
    def definition(self) -> AgentDefinition:
        """Return the catalogue-validated AgentDefinition for this agent."""
        return self._definition

    @abstractmethod
    def _build_messages(self, context: AgentContext) -> list[LLMMessage]:
        """Build role-specific chat messages from the immutable AgentContext."""

    async def execute(self, context: AgentContext) -> AgentResult:
        """Execute one Brainstorm step and return a validated AgentResult."""
        try:
            messages = self._build_messages(context)
            request = LLMRequest(
                messages=messages,
                model=self._model,
                temperature=self._temperature,
                json_mode=True,
                metadata={
                    "agent_id": self.agent_id,
                    "step_id": context.step_id,
                    "run_id": str(context.run_id),
                },
            )
            validated, response = await self._llm.generate_structured(
                request, self.output_schema
            )
            return AgentResult(
                agent_id=self.agent_id,
                step_id=context.step_id,
                output=validated.model_dump(mode="json"),
                status=AgentExecutionStatus.SUCCESS,
                metrics=_metrics_from_response(response),
            )
        except LLMAdapterError as exc:
            return AgentResult(
                agent_id=self.agent_id,
                step_id=context.step_id,
                status=AgentExecutionStatus.FAILED,
                error=ErrorResponse(
                    error_code=exc.error_code,
                    message=str(exc),
                    run_id=context.run_id,
                    step_id=context.step_id,
                    agent_id=self.agent_id,
                    retryable=exc.retryable,
                    details=exc.details,
                ),
            )
        except Exception:
            return AgentResult(
                agent_id=self.agent_id,
                step_id=context.step_id,
                status=AgentExecutionStatus.FAILED,
                error=ErrorResponse(
                    error_code=ErrorCode.AGENT_EXECUTION_FAILED,
                    message="Brainstorm agent execution failed.",
                    run_id=context.run_id,
                    step_id=context.step_id,
                    agent_id=self.agent_id,
                    retryable=False,
                ),
            )


class DirectAgent(_BaseBrainstormAgent):
    """Answer the original request in one step using the existing result schema."""

    catalog_id = "brainstorm.direct"
    output_schema = SynthesisOutput
    default_temperature = 0.3

    def _build_messages(self, context: AgentContext) -> list[LLMMessage]:
        return [
            LLMMessage(role="system", content="Answer directly in the user's language. Respect counts. "
                       "Return JSON matching " + json.dumps(SynthesisOutput.model_json_schema())),
            LLMMessage(role="user", content=context.user_input),
        ]


class IdeaGeneratorAgent(_BaseBrainstormAgent):
    """Generate structured candidate ideas and underlying assumptions."""

    catalog_id = BRAINSTORM_GENERATOR_ID
    output_schema = GeneratorOutput
    default_temperature = 0.7

    def _build_messages(self, context: AgentContext) -> list[LLMMessage]:
        schema_json = json.dumps(GeneratorOutput.model_json_schema())
        return [
            LLMMessage(
                role="system",
                content=(
                    "You are the Idea Generator in a multi-agent Brainstorm engine. "
                    "Respond ONLY with valid JSON matching this schema: "
                    f"{schema_json}"
                ),
            ),
            LLMMessage(
                role="user",
                content=f"Generate diverse, practical ideas for this request:\n{context.user_input}",
            ),
        ]


class CriticAgent(_BaseBrainstormAgent):
    """Identify weaknesses, contradictions, and risks in generated ideas."""

    catalog_id = BRAINSTORM_CRITIC_ID
    output_schema = CriticOutput
    default_temperature = 0.4

    def _build_messages(self, context: AgentContext) -> list[LLMMessage]:
        generated = context.previous_outputs.get("generate")
        if generated is None:
            raise ValueError("CriticAgent requires 'generate' output in previous_outputs.")
        schema_json = json.dumps(CriticOutput.model_json_schema())
        return [
            LLMMessage(
                role="system",
                content=(
                    "You are the Critic in a multi-agent Brainstorm engine. "
                    "Identify weaknesses, contradictions, and risks for each idea. "
                    "Respond ONLY with valid JSON matching this schema: "
                    f"{schema_json}"
                ),
            ),
            LLMMessage(
                role="user",
                content=(
                    f"Original request:\n{context.user_input}\n\n"
                    f"Generated ideas:\n{json.dumps(generated)}"
                ),
            ),
        ]


class FeasibilityAnalystAgent(_BaseBrainstormAgent):
    """Evaluate practical feasibility, resource requirements, and constraints."""

    catalog_id = BRAINSTORM_FEASIBILITY_ID
    output_schema = FeasibilityOutput
    default_temperature = 0.3

    def _build_messages(self, context: AgentContext) -> list[LLMMessage]:
        generated = context.previous_outputs.get("generate")
        if generated is None:
            raise ValueError(
                "FeasibilityAnalystAgent requires 'generate' output in previous_outputs."
            )
        schema_json = json.dumps(FeasibilityOutput.model_json_schema())
        return [
            LLMMessage(
                role="system",
                content=(
                    "You are the Feasibility Analyst in a multi-agent Brainstorm engine. "
                    "Evaluate technical feasibility, resources, constraints, and mitigations. "
                    "Respond ONLY with valid JSON matching this schema: "
                    f"{schema_json}"
                ),
            ),
            LLMMessage(
                role="user",
                content=(
                    f"Original request:\n{context.user_input}\n\n"
                    f"Generated ideas:\n{json.dumps(generated)}"
                ),
            ),
        ]


class SynthesizerAgent(_BaseBrainstormAgent):
    """Consolidate ideas, critique, and feasibility into a ranked final synthesis."""

    catalog_id = BRAINSTORM_SYNTHESIZER_ID
    output_schema = SynthesisOutput
    default_temperature = 0.3

    def _build_messages(self, context: AgentContext) -> list[LLMMessage]:
        generated = context.previous_outputs.get("generate")
        if generated is None:
            raise ValueError("SynthesizerAgent requires 'generate' output in previous_outputs.")
        sections = [
            f"Original request:\n{context.user_input}",
            f"Generated ideas:\n{json.dumps(generated)}",
        ]
        if "critique" in context.previous_outputs:
            sections.append(f"Critique:\n{json.dumps(context.previous_outputs['critique'])}")
        if "feasibility" in context.previous_outputs:
            sections.append(
                f"Feasibility analysis:\n{json.dumps(context.previous_outputs['feasibility'])}"
            )
        schema_json = json.dumps(SynthesisOutput.model_json_schema())
        return [
            LLMMessage(
                role="system",
                content=(
                    "You are the Synthesizer in a multi-agent Brainstorm engine. "
                    "Consolidate all available inputs into a clear, prioritized action plan. "
                    "Respond ONLY with valid JSON matching this schema: "
                    f"{schema_json}"
                ),
            ),
            LLMMessage(
                role="user",
                content="\n\n".join(sections),
            ),
        ]
