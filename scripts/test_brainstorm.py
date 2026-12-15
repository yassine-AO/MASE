"""Runnable CLI script to test the Brainstorm service (offline mock or live Groq Cloud)."""

import argparse
import asyncio
import os
from pathlib import Path
import sys

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from dotenv import load_dotenv

from backend.adapters import BaseLLMAdapter, MockLLMAdapter, create_llm_adapter
from backend.core.registry import (
    BRAINSTORM_ADVANCED_PLAN_ID,
    BRAINSTORM_SIMPLE_PLAN_ID,
    BRAINSTORM_STANDARD_PLAN_ID,
)
from backend.schemas.events import AgentCompletedEvent
from backend.services.brainstorm import BrainstormService

PLAN_ALIASES = {
    "simple": BRAINSTORM_SIMPLE_PLAN_ID,
    "standard": BRAINSTORM_STANDARD_PLAN_ID,
    "advanced": BRAINSTORM_ADVANCED_PLAN_ID,
}

DEFAULT_PROMPT = (
    "Propose 3 monetization ideas for a campus carpooling app with a feasibility study."
)


def _select_adapter(force_mock: bool) -> tuple[BaseLLMAdapter, str]:
    """Choose MockLLMAdapter when offline or forced, otherwise load configured provider."""
    load_dotenv()
    api_key = (os.getenv("LLM_API_KEY") or os.getenv("GROQ_API_KEY") or "").strip()
    provider = os.getenv("LLM_PROVIDER", "mock").strip().lower()

    if force_mock or provider == "mock" or not api_key or api_key == "your-api-key-here":
        return MockLLMAdapter(), "MockLLMAdapter (offline)"
    return create_llm_adapter(), f"{provider} ({os.getenv('LLM_MODEL', 'default')})"


async def _run_demo(prompt: str, plan_id: str | None, force_mock: bool) -> int:
    adapter, adapter_label = _select_adapter(force_mock)
    service = BrainstormService(llm=adapter)

    print(f"Adapter : {adapter_label}")
    print(f"Prompt  : {prompt}")
    result = await service.run(prompt, plan_id=plan_id)

    print(f"Run ID  : {result.run_state.run_id}")
    print(f"Plan    : {result.run_state.plan_id}")
    print(f"Status  : {result.run_state.status.value}")

    if result.run_state.errors:
        print("\nErrors:")
        for err in result.run_state.errors:
            print(f"  - [{err.error_code.value}] {err.message} (retryable={err.retryable})")
        return 1

    if result.synthesis is not None:
        print("\n=== Structured Synthesis ===")
        print(f"Summary: {result.synthesis.summary}")
        print("\nRecommended Ideas:")
        for idea in result.synthesis.recommended_ideas:
            print(f"  #{idea.priority_rank} {idea.title}: {idea.description}")
            if idea.key_risks:
                print(f"     Risks       : {', '.join(idea.key_risks)}")
            if idea.feasibility_notes:
                print(f"     Feasibility : {', '.join(idea.feasibility_notes)}")
            if idea.action_plan:
                print(f"     Action Plan : {', '.join(idea.action_plan)}")
        if result.synthesis.next_steps:
            print("\nNext Steps:")
            for step in result.synthesis.next_steps:
                print(f"  - {step}")

    print(f"\n=== Recorded Trace ({len(result.trace)} events) ===")
    for event in result.trace:
        extra = ""
        if isinstance(event, AgentCompletedEvent) and event.payload.metrics is not None:
            m = event.payload.metrics
            extra = f" | model={m.model_name}, tokens={m.total_tokens}, latency={m.duration_ms}ms"
        print(f"  {event.sequence_number:02d}. {event.event_type.value}{extra}")

    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Run a BrainstormService test.")
    parser.add_argument("--prompt", default=DEFAULT_PROMPT, help="User prompt to brainstorm.")
    parser.add_argument(
        "--plan",
        choices=sorted(PLAN_ALIASES),
        default=None,
        help="Optional plan override (simple, standard, advanced).",
    )
    parser.add_argument(
        "--mock",
        action="store_true",
        help="Force offline MockLLMAdapter even if .env has an API key.",
    )
    args = parser.parse_args()
    plan_id = PLAN_ALIASES[args.plan] if args.plan else None
    return asyncio.run(_run_demo(args.prompt, plan_id, args.mock))


if __name__ == "__main__":
    raise SystemExit(main())
