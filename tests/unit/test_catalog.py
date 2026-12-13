"""Unit tests for the MVP Brainstorm catalogue."""

from backend.core.registry import (
    BRAINSTORM_ADVANCED_PLAN_ID,
    BRAINSTORM_CRITIC_ID,
    BRAINSTORM_FEASIBILITY_ID,
    BRAINSTORM_GENERATOR_ID,
    BRAINSTORM_SIMPLE_PLAN_ID,
    BRAINSTORM_STANDARD_PLAN_ID,
    build_mvp_catalog,
)
from backend.schemas.enums import ServiceType


def test_catalog_contains_expected_brainstorm_agents() -> None:
    catalog = build_mvp_catalog()
    agents = catalog.agent_registry.list_agents()

    assert [a.agent_id for a in agents] == sorted(
        [
            BRAINSTORM_GENERATOR_ID,
            BRAINSTORM_CRITIC_ID,
            BRAINSTORM_FEASIBILITY_ID,
            BRAINSTORM_SYNTHESIZER_ID_EXPECTED := "brainstorm.synthesizer",
        ]
    )
    assert len(agents) == 4
    for agent in agents:
        assert agent.service == ServiceType.BRAINSTORM
    assert catalog.agent_registry.get(BRAINSTORM_GENERATOR_ID).required_tools == ["llm"]


def test_catalog_contains_expected_brainstorm_plans_and_graphs() -> None:
    catalog = build_mvp_catalog()
    plans = catalog.plan_registry.list_plans()

    assert [p.plan_id for p in plans] == sorted(
        [
            BRAINSTORM_SIMPLE_PLAN_ID,
            BRAINSTORM_STANDARD_PLAN_ID,
            BRAINSTORM_ADVANCED_PLAN_ID,
        ]
    )
    assert len(plans) == 3

    simple = catalog.plan_registry.get(BRAINSTORM_SIMPLE_PLAN_ID)
    assert [(s.step_id, s.agent_id, s.depends_on) for s in simple.steps] == [
        ("generate", BRAINSTORM_GENERATOR_ID, []),
        ("synthesize", "brainstorm.synthesizer", ["generate"]),
    ]
    assert simple.final_step_id == "synthesize"

    standard = catalog.plan_registry.get(BRAINSTORM_STANDARD_PLAN_ID)
    assert [(s.step_id, s.agent_id, s.depends_on) for s in standard.steps] == [
        ("generate", BRAINSTORM_GENERATOR_ID, []),
        ("critique", BRAINSTORM_CRITIC_ID, ["generate"]),
        ("synthesize", "brainstorm.synthesizer", ["critique"]),
    ]
    assert standard.final_step_id == "synthesize"

    advanced = catalog.plan_registry.get(BRAINSTORM_ADVANCED_PLAN_ID)
    assert [(s.step_id, s.agent_id, s.depends_on) for s in advanced.steps] == [
        ("generate", BRAINSTORM_GENERATOR_ID, []),
        ("critique", BRAINSTORM_CRITIC_ID, ["generate"]),
        ("feasibility", BRAINSTORM_FEASIBILITY_ID, ["generate"]),
        ("synthesize", "brainstorm.synthesizer", ["critique", "feasibility"]),
    ]
    assert advanced.final_step_id == "synthesize"


def test_catalog_all_step_references_resolve_to_brainstorm_agents() -> None:
    catalog = build_mvp_catalog()
    for plan in catalog.plan_registry.list_plans():
        assert plan.service == ServiceType.BRAINSTORM
        for step in plan.steps:
            agent = catalog.agent_registry.get(step.agent_id)
            assert agent.service == plan.service


def test_catalog_has_no_research_or_document_analyzer_plans() -> None:
    catalog = build_mvp_catalog()
    assert catalog.plan_registry.list_plans(service=ServiceType.RESEARCH) == []
    assert catalog.plan_registry.list_plans(service=ServiceType.DOCUMENT_ANALYZER) == []


def test_building_catalog_twice_produces_independent_equivalent_registries() -> None:
    cat_a = build_mvp_catalog()
    cat_b = build_mvp_catalog()

    assert cat_a.agent_registry is not cat_b.agent_registry
    assert cat_a.plan_registry is not cat_b.plan_registry
    assert cat_a.agent_registry.list_agents() == cat_b.agent_registry.list_agents()
    assert cat_a.plan_registry.list_plans() == cat_b.plan_registry.list_plans()
