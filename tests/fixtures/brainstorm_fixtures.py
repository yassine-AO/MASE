"""Representative Brainstorm prompts and deterministic mock LLM fixtures."""

from typing import NamedTuple

from backend.adapters.llm import MockLLMAdapter
from backend.core.registry import (
    BRAINSTORM_ADVANCED_PLAN_ID,
    BRAINSTORM_CRITIC_ID,
    BRAINSTORM_FEASIBILITY_ID,
    BRAINSTORM_GENERATOR_ID,
    BRAINSTORM_SIMPLE_PLAN_ID,
    BRAINSTORM_STANDARD_PLAN_ID,
    BRAINSTORM_SYNTHESIZER_ID,
)


class BrainstormPromptCase(NamedTuple):
    """Representative prompt paired with its expected deterministic plan ID."""

    name: str
    prompt: str
    expected_plan_id: str


REPRESENTATIVE_BRAINSTORM_PROMPTS: tuple[BrainstormPromptCase, ...] = (
    BrainstormPromptCase(
        name="simple_en",
        prompt="Give me 5 quick ideas for a campus carpooling app.",
        expected_plan_id=BRAINSTORM_SIMPLE_PLAN_ID,
    ),
    BrainstormPromptCase(
        name="simple_fr",
        prompt="Donne-moi rapidement cinq idées de projets IA pour le campus.",
        expected_plan_id=BRAINSTORM_SIMPLE_PLAN_ID,
    ),
    BrainstormPromptCase(
        name="standard_en",
        prompt="Propose 5 monetization ideas for a campus carpooling app and critique each.",
        expected_plan_id=BRAINSTORM_STANDARD_PLAN_ID,
    ),
    BrainstormPromptCase(
        name="standard_fr",
        prompt="Propose des idées de startup et analyse les points faibles.",
        expected_plan_id=BRAINSTORM_STANDARD_PLAN_ID,
    ),
    BrainstormPromptCase(
        name="advanced_en",
        prompt=(
            "Propose 5 monetization ideas for a campus carpooling app "
            "with a feasibility study."
        ),
        expected_plan_id=BRAINSTORM_ADVANCED_PLAN_ID,
    ),
    BrainstormPromptCase(
        name="advanced_fr",
        prompt="Réalise une étude de faisabilité pour une plateforme de covoiturage étudiant.",
        expected_plan_id=BRAINSTORM_ADVANCED_PLAN_ID,
    ),
)


def build_carpooling_mock_adapter() -> MockLLMAdapter:
    """Return a MockLLMAdapter with rich domain-specific responses for carpooling."""
    return MockLLMAdapter(
        responses={
            BRAINSTORM_GENERATOR_ID: {
                "topic": "Campus carpooling monetization",
                "ideas": [
                    {
                        "id": "idea-1",
                        "title": "Freemium Priority Matching",
                        "description": "Free basic rides with paid priority matching during peak hours.",
                        "target_users": ["Daily student commuters"],
                        "value_proposition": "Guaranteed morning ride matching.",
                    },
                    {
                        "id": "idea-2",
                        "title": "University Parking Pass Bundle",
                        "description": "Partner with campus parking to discount permits for verified carpoolers.",
                        "target_users": ["Student drivers", "Campus operations"],
                        "value_proposition": "Reduces campus congestion and parking costs.",
                    },
                ],
                "assumptions": ["Students have verified university email addresses."],
            },
            BRAINSTORM_CRITIC_ID: {
                "critiques": [
                    {
                        "idea_id": "idea-1",
                        "strengths": ["Direct user revenue"],
                        "weaknesses": ["Paywall may hurt early liquidity"],
                        "risks": ["Two-sided marketplace cold start"],
                        "contradictions": [],
                        "severity": "high",
                    },
                    {
                        "idea_id": "idea-2",
                        "strengths": ["Institutional backing"],
                        "weaknesses": ["Slow university procurement cycle"],
                        "risks": ["Dependency on parking policy"],
                        "contradictions": [],
                        "severity": "medium",
                    },
                ],
                "overall_concerns": ["Preserve free core matching until rider density is high."],
            },
            BRAINSTORM_FEASIBILITY_ID: {
                "assessments": [
                    {
                        "idea_id": "idea-1",
                        "technical_feasibility": "high",
                        "resource_requirements": ["Payment webhook", "Matching priority flag"],
                        "constraints": ["Low willingness to pay before network effect"],
                        "mitigations": ["Offer 60-day free trial"],
                        "recommended_next_step": "Validate willingness to pay via student survey.",
                    },
                    {
                        "idea_id": "idea-2",
                        "technical_feasibility": "medium",
                        "resource_requirements": ["Campus SSO", "Parking API or voucher export"],
                        "constraints": ["Requires university stakeholder sign-off"],
                        "mitigations": ["Start with manual monthly voucher codes"],
                        "recommended_next_step": "Pitch a 1-semester pilot to campus transport office.",
                    },
                ],
                "key_constraints": ["Semester calendar limits pilot windows."],
            },
            BRAINSTORM_SYNTHESIZER_ID: {
                "summary": "Launch free matching first, then monetize via university parking bundles.",
                "recommended_ideas": [
                    {
                        "idea_id": "idea-2",
                        "title": "University Parking Pass Bundle",
                        "description": "Discounted campus parking for verified carpoolers.",
                        "key_risks": ["Slow university procurement cycle"],
                        "feasibility_notes": ["Medium feasibility; start with manual vouchers"],
                        "action_plan": [
                            "Meet campus transport office",
                            "Run 1-semester voucher pilot",
                        ],
                        "priority_rank": 1,
                    },
                    {
                        "idea_id": "idea-1",
                        "title": "Freemium Priority Matching",
                        "description": "Paid priority matching once rider liquidity is established.",
                        "key_risks": ["Two-sided marketplace cold start"],
                        "feasibility_notes": ["High technical feasibility"],
                        "action_plan": ["Track match-rate KPIs before enabling paywall"],
                        "priority_rank": 2,
                    },
                ],
                "next_steps": [
                    "Launch free university-email matching MVP",
                    "Negotiate parking voucher pilot",
                ],
                "confidence_notes": "Strong alignment with campus sustainability goals.",
            },
        }
    )
