"""One isolated four-step MASE execution per document request."""

from time import perf_counter

from backend.adapters.llm import LLMAdapterError, MockLLMAdapter
from backend.adapters.pdf import DocumentError
from backend.agents.base import BaseAgent
from backend.core.orchestrator import AgentResolver, ExecutionPolicy, Orchestrator
from backend.core.registry import AgentRegistry, PlanRegistry
from backend.router import RuleRouter
from backend.schemas.agent import AgentDefinition, AgentResult, ExecutionMetrics
from backend.schemas.enums import AgentExecutionStatus, ErrorCode, ServiceType
from backend.schemas.errors import ErrorResponse
from backend.schemas.plan import ExecutionPlan, ExecutionStep
from .analysis import DocumentResult, analyze, verify

SERVICE = ServiceType.DOCUMENT_ANALYZER


class DocumentAgent(BaseAgent):
    def __init__(self, definition, operation):
        self._definition = definition
        self.operation = operation

    @property
    def definition(self):
        return self._definition

    async def execute(self, context):
        ids = dict(agent_id=self.agent_id, step_id=context.step_id)
        try:
            started = perf_counter()
            metrics = ExecutionMetrics()
            output = await self.operation(metrics)
            metrics.duration_ms = (perf_counter() - started) * 1000
            return AgentResult(**ids, output=output, status=AgentExecutionStatus.SUCCESS, metrics=metrics)
        except (DocumentError, LLMAdapterError) as exc:
            error = ErrorResponse(
                **ids, run_id=context.run_id,
                error_code=getattr(exc, "error_code", ErrorCode.VALIDATION_ERROR),
                message=str(exc) if isinstance(exc, DocumentError) else (
                    str(exc) if getattr(exc, "details", None) else "Document generation failed."
                ),
                retryable=getattr(exc, "retryable", False),
                details=getattr(exc, "details", None),
            )
            return AgentResult(**ids, status=AgentExecutionStatus.FAILED, error=error)


class DocumentService:
    def __init__(self, index, llm):
        self.index = index
        self.llm = llm

    async def run(self, state, stream, upload_id, mode, *, policy=None, pricing=None):
        # Keep raw passages out of the event log and scoped to this run.
        count = 0
        passages = {}
        unreadable = []
        findings = []

        async def extract(_metrics):
            nonlocal count
            count = await self.index.ensure(upload_id)
            return {"page_count": count, "upload_id": str(upload_id), "mode": mode}

        async def retrieve(_metrics):
            question = state.user_input if mode == "qa" else None
            selected, pages = await self.index.retrieve(upload_id, question)
            passages.update(selected)
            unreadable.extend(sorted(set(range(1, count + 1)) - pages))
            return {"passages": len(selected), "unreadable_pages": unreadable}

        async def generate(metrics):
            findings.extend(await analyze(self.llm, passages, mode, state.user_input, metrics))
            return {"findings": len(findings)}

        async def check(_metrics):
            return DocumentResult(
                upload_id=upload_id, mode=mode, page_count=count, unreadable_pages=unreadable,
                citations=verify(findings, passages), extractive=isinstance(self.llm, MockLLMAdapter),
            ).model_dump(mode="json")

        registry = AgentRegistry()
        resolver = AgentResolver(registry)
        steps = []
        for key, label, operation in [
            ("extract", "Extract and index pages", extract),
            ("retrieve", "Select passages", retrieve),
            ("analyze", "Analyze evidence", generate),
            ("verify", "Verify quotations", check),
        ]:
            definition = AgentDefinition(agent_id="document." + key, name=label,
                                         description=label, service=SERVICE, capabilities=[key])
            registry.register(definition)
            resolver.register(DocumentAgent(definition, operation))
            steps.append(ExecutionStep(step_id=key, agent_id=definition.agent_id, description=label,
                                       depends_on=[steps[-1].step_id] if steps else []))
        plans = PlanRegistry(registry)
        plans.register(ExecutionPlan(plan_id="document.standard.v1", service=SERVICE,
                                     steps=steps, final_step_id="verify"))
        plan = RuleRouter(plans).route(SERVICE, state.user_input)
        effective_policy = policy if policy is not None else ExecutionPolicy(
            timeout_seconds=300, run_timeout_seconds=600, max_retries=0
        )
        return await Orchestrator(resolver, policy=effective_policy, pricing=pricing).execute(
            state.model_copy(update={"plan_id": plan.plan_id}), plan, stream=stream
        )
