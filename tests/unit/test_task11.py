import asyncio
import json

import pytest

from backend.adapters.llm import LLMResponse
from ml.evaluation.routes import cases, rule, select_plan, PLANS
from ml.evaluation.report import checks, decision, summarize
from ml.evaluation.controls import score, PAGES


@pytest.mark.parametrize("prompt,plan,reason", [
    ("Une RÉPONSE courte", "simple", "clear"),
    ("A critique with pros and cons", "standard", "clear"),
    ("Quickly give a feasibility study", "advanced", "conflict"),
    ("Sans analyse approfondie", "advanced", "negation"),
    ("Suggest campus apps", "standard", "unmatched"),
])
def test_gate(prompt, plan, reason):
    assert rule(prompt) == (plan, reason)


class Fake:
    def __init__(self, plan):
        self.plan = plan
        self.calls = 0

    async def generate(self, request):
        self.calls += 1
        return LLMResponse(model="test", content=json.dumps({"plan": self.plan}))


def test_live_gate_and_invalid_selection():
    client = Fake("simple")
    assert asyncio.run(select_plan("Give a critique", "hybrid", client)) == "standard"
    assert client.calls == 0
    assert asyncio.run(select_plan("Without a critique", "hybrid", client)) == "simple"
    assert client.calls == 1
    assert asyncio.run(select_plan("Give ideas", "llm", Fake("research.standard.v1"))) is None
    with pytest.raises(ValueError):
        asyncio.run(select_plan("", "rule", client))


def test_matched_rows_charge_only_selected_calls():
    row = dict(id="a", rule="simple", reason="clear", rule_ms=1,
               llm=dict(plan=None, usd=None, ms=10))
    assert decision(row, "hybrid") == ("simple", 1, 0, False)
    row["reason"] = "conflict"
    assert decision(row, "hybrid") == (None, 11, None, True)
    result = summarize([row], {"a": "simple"}, "hybrid")
    assert result["valid"] == result["matched"] == 0
    assert result["unknown_costs"] == 1 and result["mean_known_usd"] is None


def test_split_and_control_scores():
    rows = cases()
    assert len({r["id"] for r in rows}) == len({r["prompt"] for r in rows}) == len(rows)
    for split in ("train", "validation", "test"):
        assert {r["target"] for r in rows if r["split"] == split} == set(PLANS)
    assert checks("26", None) == (False, False)
    wrong = dict(claim="740 kWh", quote=PAGES[1], page=1)
    assert score("document_analyzer", dict(citations=[wrong])) == {
        "correct": True, "page": False, "grounded": False}



def test_replay_uses_latest_attempt_without_charging_twice(tmp_path):
    from ml.evaluation.report import build
    from ml.evaluation.routes import live_output, ROOT

    with pytest.raises(ValueError):
        live_output(ROOT / "results/v1")
    decisions, answers = [], []
    for c in cases():
        if c["split"] == "test":
            continue
        decisions.append(dict(id=c["id"], rule="standard", reason="clear", rule_ms=1,
                              llm=dict(plan="standard", ms=5, usd=0.001)))
        if "25" <= c["id"] <= "30":
            for plan in ["single", "standard"]:
                answers.append(dict(id=c["id"], plan=plan, ms=100, usd=0.05, error=None,
                                    answer=dict(recommended_ideas=[dict(title="a", key_risks=[], feasibility_notes=[])])))
    answers.insert(0, dict(answers[1], answer=None, error="RATE_LIMIT_ERROR", usd=None))
    for file, rows in [("routes", decisions), ("answers", answers)]:
        (tmp_path / (file + ".jsonl")).write_text("\n".join(map(json.dumps, rows)), encoding="utf8")
    result = build(tmp_path)
    assert result["initial_answers"]["rule"]["successes"] == 5
    assert result["latest_answers"]["rule"]["successes"] == 6
    assert result["latest_answers"]["hybrid"]["completed_mean_ms"] == 101
    assert result["latest_answers"]["llm"]["completed_mean_known_usd"] == pytest.approx(0.051)
    assert result["execution_pairs"] == 12
    assert result == build(tmp_path)
