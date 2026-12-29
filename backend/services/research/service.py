"""Register the Research plan and execute it with the MASE orchestrator."""

from backend.adapters.llm import BaseLLMAdapter
from backend.adapters.search import create_search_adapter
from backend.core.message_bus import EventStream
from backend.core.orchestrator import AgentResolver, ExecutionPolicy, Orchestrator
from backend.core.orchestrator.pricing import PricingCatalog
from backend.core.registry import AgentRegistry, PlanRegistry
from backend.router import RuleRouter
from backend.router.rule_router import RESEARCH_PLAN_ID
from backend.schemas.agent import AgentDefinition
from backend.schemas.enums import ServiceType
from backend.schemas.plan import ExecutionPlan, ExecutionStep
from backend.schemas.run import RunState

from .agents import (EvidenceVerifierAgent, PageReader, ResearchSynthesizerAgent, ResearchWork,
                     SearchAgent, SearchFactory, SourceReaderAgent)

STEPS = (
    ("search", "Search for sources", "search"),
    ("read", "Read and extract source passages", "page_reader"),
    ("verify", "Verify evidence and review claims", None),
    ("synthesize", "Assemble the grounded report", None),
)


class ResearchService:
    # Tavily owns its bounded retries. Repeating whole stages could duplicate external charges.
    default_policy = ExecutionPolicy(timeout_seconds=75, max_retries=0)

    def __init__(self, llm: BaseLLMAdapter, *, search_factory: SearchFactory = create_search_adapter,
                 reader: PageReader | None = None):
        self._llm = llm
        self._search_factory = search_factory
        self._reader = reader
        self._registry = AgentRegistry()
        self._plans = PlanRegistry(self._registry)
        steps = []
        for step_id, name, tool in STEPS:
            agent_id = f"research.{step_id}"
            self._registry.register(AgentDefinition(
                agent_id=agent_id, name=name, description=name, service=ServiceType.RESEARCH,
                capabilities=[step_id], required_tools=[tool] if tool else [],
            ))
            steps.append(ExecutionStep(step_id=step_id, agent_id=agent_id, description=name,
                                       depends_on=[steps[-1].step_id] if steps else []))
        self._plans.register(ExecutionPlan(plan_id=RESEARCH_PLAN_ID, service=ServiceType.RESEARCH,
                                          steps=steps, final_step_id="synthesize"))
        self._router = RuleRouter(self._plans)

    async def run(
        self, state: RunState, stream: EventStream, *,
        policy: ExecutionPolicy | None = None, pricing: PricingCatalog | None = None,
    ) -> RunState:
        plan = self._router.route(state.service, state.user_input)
        work = ResearchWork()
        resolver = AgentResolver(self._registry)
        resolver.register(SearchAgent(self._registry.get("research.search"), work, stream, self._search_factory))
        resolver.register(SourceReaderAgent(self._registry.get("research.read"), work, stream, self._reader))
        resolver.register(EvidenceVerifierAgent(self._registry.get("research.verify"), work, stream, self._llm))
        resolver.register(ResearchSynthesizerAgent(self._registry.get("research.synthesize"), work, stream, self._llm))
        return await Orchestrator(resolver, policy=policy or self.default_policy, pricing=pricing).execute(
            state.model_copy(update={"plan_id": plan.plan_id}), plan, stream=stream,
        )
