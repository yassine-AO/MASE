"""High-level Brainstorm service wiring routing, orchestration, and concrete agents."""

from backend.adapters.llm import BaseLLMAdapter, MockLLMAdapter
from backend.core.message_bus import EventStream
from backend.core.orchestrator import AgentResolver, ExecutionPolicy, Orchestrator, PricingCatalog
from backend.core.registry import AgentRegistry, MvpCatalog, build_mvp_catalog
from backend.router import RuleRouter
from backend.router.hybrid import DIRECT_PLAN, HybridRouter
from backend.schemas.agent import AgentDefinition
from backend.schemas.plan import ExecutionPlan, ExecutionStep
from backend.schemas.enums import RunStatus, ServiceType
from backend.schemas.run import RunState
from backend.services.brainstorm.agents import (
    CriticAgent,
    DirectAgent,
    FeasibilityAnalystAgent,
    IdeaGeneratorAgent,
    SynthesizerAgent,
)
from backend.services.brainstorm.schemas import BrainstormRunResult, SynthesisOutput


def register_brainstorm_agents(
    resolver: AgentResolver,
    registry: AgentRegistry,
    llm: BaseLLMAdapter,
    *,
    model: str | None = None,
) -> None:
    """Register all concrete Brainstorm agents with an AgentResolver."""
    for agent_cls in (
        IdeaGeneratorAgent,
        CriticAgent,
        FeasibilityAnalystAgent,
        SynthesizerAgent,
    ):
        resolver.register(agent_cls(registry, llm, model=model))


class BrainstormService:
    """Coordinate routing, multi-agent execution, and trace capture for Brainstorm runs."""

    def __init__(
        self,
        llm: BaseLLMAdapter | None = None,
        *,
        catalog: MvpCatalog | None = None,
        hybrid: bool = False,
        policy: ExecutionPolicy | None = None,
        pricing: PricingCatalog | None = None,
        model: str | None = None,
    ) -> None:
        self._llm = llm if llm is not None else MockLLMAdapter()
        self._catalog = catalog if catalog is not None else build_mvp_catalog()
        self._router = RuleRouter(self._catalog.plan_registry)
        self._resolver = AgentResolver(self._catalog.agent_registry)
        register_brainstorm_agents(
            self._resolver,
            self._catalog.agent_registry,
            self._llm,
            model=model,
        )
        self._hybrid = None
        if hybrid:
            registry, plans = self._catalog
            if not registry.contains(DirectAgent.catalog_id):
                registry.register(AgentDefinition(
                    agent_id=DirectAgent.catalog_id, name="Direct answer", service=ServiceType.BRAINSTORM,
                    description="Answer the request directly.", capabilities=["direct_answer"], required_tools=["llm"],
                ))
            if not plans.contains(DIRECT_PLAN):
                plans.register(ExecutionPlan(
                    plan_id=DIRECT_PLAN, service=ServiceType.BRAINSTORM,
                    steps=[ExecutionStep(step_id="answer", agent_id=DirectAgent.catalog_id)], final_step_id="answer",
                ))
            self._resolver.register(DirectAgent(registry, self._llm, model=model))
            self._hybrid = HybridRouter(plans, self._llm, model)
        self._policy = policy if policy is not None else ExecutionPolicy()
        self._pricing = pricing
        self._orchestrator = Orchestrator(
            self._resolver, policy=self._policy, pricing=self._pricing
        )

    @property
    def policy(self) -> ExecutionPolicy:
        return self._policy

    @property
    def pricing(self) -> PricingCatalog | None:
        return self._pricing

    @property
    def llm(self) -> BaseLLMAdapter:
        return self._llm

    @property
    def catalog(self) -> MvpCatalog:
        """Return the validated agent and plan catalogue used by this service."""
        return self._catalog

    @property
    def router(self) -> RuleRouter:
        """Return the baseline RuleRouter for explicit policy comparisons."""
        return self._router

    async def run(
        self,
        prompt: str,
        *,
        plan_id: str | None = None,
        stream: EventStream | None = None,
        policy: ExecutionPolicy | None = None,
        pricing: PricingCatalog | None = None,
    ) -> BrainstormRunResult:
        """Execute a Brainstorm request and return the final state, synthesis, and trace."""
        if plan_id is not None:
            plan = self._catalog.plan_registry.get(plan_id)
            if plan.service != ServiceType.BRAINSTORM:
                raise ValueError(f"Plan '{plan_id}' does not belong to brainstorm service.")
        else:
            plan = self._router.route(ServiceType.BRAINSTORM, prompt)

        initial_state = RunState(
            service=ServiceType.BRAINSTORM,
            user_input=prompt,
            plan_id=plan.plan_id,
            **({"run_id": stream.run_id} if stream is not None else {}),
        )
        run_stream = stream if stream is not None else EventStream(initial_state.run_id)
        final_state = await self._orchestrator.execute(
            initial_state, plan, stream=run_stream, policy=policy, pricing=pricing,
            select_plan=self._hybrid.select if self._hybrid and plan_id is None else None,
        )

        synthesis: SynthesisOutput | None = None
        if final_state.status == RunStatus.COMPLETED and final_state.final_result is not None:
            synthesis = SynthesisOutput.model_validate(final_state.final_result)

        return BrainstormRunResult(
            run_state=final_state,
            synthesis=synthesis,
            trace=run_stream.history(),
            execution_summary=run_stream.execution_summary,
        )
