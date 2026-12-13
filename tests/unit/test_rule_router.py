"""Unit tests for the deterministic RuleRouter."""

import traceback

import pytest

from backend.core.registry import (
    BRAINSTORM_ADVANCED_PLAN_ID,
    BRAINSTORM_GENERATOR_ID,
    BRAINSTORM_SIMPLE_PLAN_ID,
    BRAINSTORM_STANDARD_PLAN_ID,
    AgentRegistry,
    PlanRegistry,
    build_mvp_catalog,
)
from backend.router import (
    InvalidRoutingInputError,
    RoutingConfigurationError,
    RuleRouter,
    ServiceUnavailableError,
    UnknownServiceError,
)
from backend.schemas.agent import AgentDefinition
from backend.schemas.enums import ErrorCode, ServiceType
from backend.schemas.plan import ExecutionPlan, ExecutionStep


def _make_router() -> RuleRouter:
    catalog = build_mvp_catalog()
    return RuleRouter(catalog.plan_registry)


@pytest.mark.parametrize(
    ("service", "prompt", "expected_plan_id"),
    [
        (
            "brainstorm",
            "Donne-moi rapidement cinq idées de projets IA.",
            BRAINSTORM_SIMPLE_PLAN_ID,
        ),
        (
            "brainstorm",
            "Propose des idées de projets et analyse leurs points faibles.",
            BRAINSTORM_STANDARD_PLAN_ID,
        ),
        (
            "brainstorm",
            "Réalise une étude de faisabilité.",
            BRAINSTORM_ADVANCED_PLAN_ID,
        ),
        (
            "brainstorm",
            "Donne-moi rapidement une analyse approfondie.",
            BRAINSTORM_ADVANCED_PLAN_ID,
        ),
        (
            "brainstorm",
            "Propose des idées de startup.",
            BRAINSTORM_STANDARD_PLAN_ID,
        ),
        (
            "brainstorm",
            "Give me quick ideas.",
            BRAINSTORM_SIMPLE_PLAN_ID,
        ),
        (
            "brainstorm",
            "Identify the weaknesses.",
            BRAINSTORM_STANDARD_PLAN_ID,
        ),
        (
            "brainstorm",
            "Perform an in-depth analysis.",
            BRAINSTORM_ADVANCED_PLAN_ID,
        ),
        (
            "brainstorm",
            "Give me a quick answer with a feasibility study.",
            BRAINSTORM_ADVANCED_PLAN_ID,
        ),
    ],
)
def test_rule_router_valid_scenarios(
    service: str,
    prompt: str,
    expected_plan_id: str,
) -> None:
    router = _make_router()
    plan = router.route(service, prompt)

    assert plan.plan_id == expected_plan_id
    assert plan.service == ServiceType.BRAINSTORM


@pytest.mark.parametrize(
    ("service", "prompt", "expected_exc", "expected_reason"),
    [
        ("unknown_service", "Test", UnknownServiceError, "UNKNOWN_SERVICE"),
        ("research", "Research request", ServiceUnavailableError, "SERVICE_UNAVAILABLE"),
        ("document_analyzer", "Analyze this PDF", ServiceUnavailableError, "SERVICE_UNAVAILABLE"),
        ("brainstorm", "", InvalidRoutingInputError, "INVALID_INPUT"),
        ("brainstorm", "   \t\n  ", InvalidRoutingInputError, "INVALID_INPUT"),
    ],
)
def test_rule_router_rejection_scenarios(
    service: str,
    prompt: str,
    expected_exc: type[Exception],
    expected_reason: str,
) -> None:
    router = _make_router()
    with pytest.raises(expected_exc) as exc_info:
        router.route(service, prompt)

    assert exc_info.value.reason == expected_reason  # type: ignore[attr-defined]
    assert exc_info.value.error_code == ErrorCode.VALIDATION_ERROR  # type: ignore[attr-defined]


def test_case_and_accent_and_whitespace_and_unicode_normalization() -> None:
    router = _make_router()

    variants = [
        "Réalise une étude de faisabilité.",
        "RÉALISE   UNE   ÉTUDE   DE   FAISABILITÉ.",
        "realise\tune\netude de faisabilite",
        "\uff32\uff45\uff41\uff4c\uff49\uff53\uff45 une e\u0301tude de faisabilite\u0301",
    ]
    selected_ids = [router.route(ServiceType.BRAINSTORM, v).plan_id for v in variants]
    assert all(pid == BRAINSTORM_ADVANCED_PLAN_ID for pid in selected_ids)


def test_phrase_boundary_matching_avoids_partial_word_false_positives() -> None:
    router = _make_router()

    # "critique" should not match "autocritique" or "critiqued" -> falls back to default standard,
    # while "quickly" should not match "unquickly" if tested against simple.
    # Let's test "autocritique" vs "critique" with a conflicting simple keyword:
    # "autocritique rapidement" -> "critique" must NOT match "autocritique", so SIMPLE wins!
    plan = router.route(ServiceType.BRAINSTORM, "Fais une autocritique rapidement.")
    assert plan.plan_id == BRAINSTORM_SIMPLE_PLAN_ID


def test_conflicting_keywords_respect_priority_order() -> None:
    router = _make_router()

    # Advanced > Standard > Simple
    assert (
        router.route(
            ServiceType.BRAINSTORM,
            "Give me quick ideas with weaknesses and a risk analysis.",
        ).plan_id
        == BRAINSTORM_ADVANCED_PLAN_ID
    )
    assert (
        router.route(
            ServiceType.BRAINSTORM,
            "Give me quick ideas and list the pros and cons.",
        ).plan_id
        == BRAINSTORM_STANDARD_PLAN_ID
    )


def test_repeated_routing_calls_are_deterministic() -> None:
    router = _make_router()
    prompt = "Donne-moi rapidement une analyse approfondie des risques."

    results = [router.route(ServiceType.BRAINSTORM, prompt) for _ in range(10)]
    assert all(r == results[0] for r in results)
    assert results[0].plan_id == BRAINSTORM_ADVANCED_PLAN_ID


def test_missing_target_plan_raises_configuration_error() -> None:
    empty_agents = AgentRegistry()
    empty_plans = PlanRegistry(empty_agents)
    router = RuleRouter(empty_plans)

    with pytest.raises(RoutingConfigurationError) as exc_info:
        router.route(ServiceType.BRAINSTORM, "Give me quick ideas.")

    assert exc_info.value.error_code == ErrorCode.INVALID_PLAN
    assert exc_info.value.reason == "MISSING_TARGET_PLAN"


def test_mismatched_service_on_target_plan_raises_configuration_error() -> None:
    agent_reg = AgentRegistry()
    agent_reg.register(
        AgentDefinition(
            agent_id="research.worker",
            name="Research Worker",
            description="Does research.",
            service=ServiceType.RESEARCH,
            capabilities=["search"],
            required_tools=["web_search"],
        )
    )
    plan_reg = PlanRegistry(agent_reg)
    plan_reg.register(
        ExecutionPlan(
            plan_id=BRAINSTORM_SIMPLE_PLAN_ID,
            service=ServiceType.RESEARCH,
            steps=[ExecutionStep(step_id="s1", agent_id="research.worker")],
            final_step_id="s1",
        )
    )
    router = RuleRouter(plan_reg)

    with pytest.raises(RoutingConfigurationError) as exc_info:
        router.route(ServiceType.BRAINSTORM, "Give me quick ideas.")

    assert exc_info.value.error_code == ErrorCode.INVALID_PLAN
    assert exc_info.value.reason == "SERVICE_MISMATCH"


def test_mutating_returned_plan_does_not_affect_subsequent_routes() -> None:
    router = _make_router()

    first = router.route(ServiceType.BRAINSTORM, "Give me quick ideas.")
    first.steps.clear()
    first.final_step_id = "tampered"

    second = router.route(ServiceType.BRAINSTORM, "Give me quick ideas.")
    assert len(second.steps) == 2
    assert second.final_step_id == "synthesize"
    assert second.steps[0].agent_id == BRAINSTORM_GENERATOR_ID


def test_rejects_non_string_prompts_and_invalid_service_types() -> None:
    router = _make_router()

    for bad_prompt in (None, 123, ["ideas"], {"prompt": "hi"}):
        with pytest.raises(InvalidRoutingInputError):
            router.route(ServiceType.BRAINSTORM, bad_prompt)  # type: ignore[arg-type]

    for bad_service in (None, 42, ["brainstorm"]):
        with pytest.raises(InvalidRoutingInputError):
            router.route(bad_service, "Valid prompt")  # type: ignore[arg-type]


def test_independent_router_instances() -> None:
    cat_a = build_mvp_catalog()
    cat_b = build_mvp_catalog()
    router_a = RuleRouter(cat_a.plan_registry)
    router_b = RuleRouter(cat_b.plan_registry)

    plan_a = router_a.route("brainstorm", "Perform an in-depth analysis.")
    plan_b = router_b.route("brainstorm", "Perform an in-depth analysis.")

    assert plan_a == plan_b
    assert plan_a is not plan_b


def test_router_errors_do_not_leak_sensitive_markers() -> None:
    router = _make_router()
    marker = "SYNTHETIC_SECRET_MARKER_ROUTER_7733"

    # Case 1: Unknown service string containing sensitive marker
    with pytest.raises(UnknownServiceError) as svc_exc:
        router.route(marker, "Valid prompt")
    svc_json = svc_exc.value.to_error_response().model_dump_json()
    assert marker not in svc_json
    assert svc_exc.value.error_code == ErrorCode.VALIDATION_ERROR

    # Case 2: Invalid non-string prompt containing sensitive marker
    with pytest.raises(InvalidRoutingInputError) as prompt_exc:
        router.route(ServiceType.BRAINSTORM, {"secret": marker})  # type: ignore[arg-type]
    assert marker not in prompt_exc.value.to_error_response().model_dump_json()

    # Case 3: Invalid non-string service containing sensitive marker
    with pytest.raises(InvalidRoutingInputError) as bad_svc_exc:
        router.route([marker], "Valid prompt")  # type: ignore[arg-type]
    assert marker not in bad_svc_exc.value.to_error_response().model_dump_json()

    # Case 4: Chained traceback check on unknown service
    assert svc_exc.value.__cause__ is None
    assert svc_exc.value.__suppress_context__ is True
    assert marker not in "".join(traceback.format_exception(svc_exc.value))
