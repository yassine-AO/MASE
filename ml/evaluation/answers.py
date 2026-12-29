"""Execute each distinct selected plan once per validation input."""
import asyncio
import json
import sys
from pathlib import Path
from time import perf_counter

from dotenv import load_dotenv
from backend.adapters.llm import LLMMessage, LLMRequest, LLMAdapterError, create_llm_adapter
from backend.core.orchestrator import ExecutionPolicy, PricingCatalog
from backend.services.brainstorm.service import BrainstormService, SynthesisOutput
from ml.evaluation.routes import cases, live_output, read_routes

MODEL = "openai/gpt-oss-120b"


async def execute(service, prompt, plan):
    start = perf_counter()
    if plan == "single":
        req = LLMRequest(model=MODEL, messages=[
            LLMMessage(role="system", content="Answer directly in the user's language. Respect counts. Return JSON matching "
                       + json.dumps(SynthesisOutput.model_json_schema())),
            LLMMessage(role="user", content=prompt)], temperature=0.3, max_tokens=4096, json_mode=True)
        try:
            response = await service.llm.generate(req)
            usage = response.usage
            price = PricingCatalog().lookup_llm("groq", MODEL)
            cost = price.calculate_cost_usd(usage.prompt_tokens, usage.completion_tokens) if usage else None
            try:
                answer = SynthesisOutput.model_validate_json(response.content)
            except ValueError:
                answer = None
            error = None if answer else "invalid_schema"
        except LLMAdapterError as exc:
            answer, cost, error = None, None, exc.error_code.value
    else:
        run = await service.run(prompt, plan_id=f"brainstorm.{plan}.v1")
        answer = run.synthesis
        cost = run.execution_summary.estimated_cost_usd
        error = None if answer else run.run_state.errors[-1].error_code.value
    return dict(plan=plan, ms=round((perf_counter() - start) * 1000, 2), usd=cost,
                error=error, answer=answer.model_dump() if answer else None)


async def run(out):
    live_output(out)
    load_dotenv()
    service = BrainstormService(llm=create_llm_adapter(provider="groq"), model=MODEL,
                                policy=ExecutionPolicy(max_retries=1))
    path = out / "answers.jsonl"
    rows = [json.loads(s) for s in path.read_text(encoding="utf8").splitlines()] if path.exists() else []
    done = {(r["id"], r["plan"]) for r in rows if r["answer"]}
    routes = read_routes(out / "routes.jsonl")
    if any(not routes.get(str(i), {}).get("llm", {}).get("plan") for i in range(25, 31)):
        raise ValueError("Finish the six pilot routing cases before execution")
    for case in cases():
        key = case["id"]
        if not "25" <= key <= "30":
            continue
        r = routes[key]
        plans = list(dict.fromkeys(["single", "standard", r["rule"], r["llm"]["plan"]]))
        if int(key) % 2:
            plans.reverse()
        for plan in plans:
            if not plan or (key, plan) in done:
                continue
            result = await execute(service, case["prompt"], plan)
            with path.open("a", encoding="utf8") as dest:
                print(json.dumps(dict(id=key, **result)), file=dest)
            print(key, plan, result["error"], flush=True)
            await asyncio.sleep(18)


if __name__ == "__main__":
    asyncio.run(run(Path(sys.argv[1])))
