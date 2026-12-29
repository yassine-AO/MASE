# Task 11 | Routing benchmark v1

[Card](https://trello.com/c/wYvdpBFH) · [Team report](https://app.notion.com/p/445ac99d9a238111936dee220f5f754e)

## What we measured

The application still uses RuleRouter. The experiment adds an evaluation-only LLM selector and hybrid selector. The service is already selected by the user. Only Brainstorm has multiple registered plans.

The [dataset](datasets/routing.tsv) has 42 authored English and French requests. The intended plan is the smallest level matching the requested work. Simple generates and synthesizes names or ideas. Standard adds critique for comparisons and weaknesses. Advanced adds a feasibility analyst for risk, resource and technical work. The balanced split has 24 development, 12 validation and 6 reserved test requests. Topics are distinct across splits. No model was trained. The reserved rows are public for reproducibility but excluded from the runner and report. Do not tune against them.

- Rules use the existing normalized, prioritized keyword policy. The measured rule path also detects conflicts, so this slightly overstates plain rule latency.
- The LLM receives the prompt and three choices, never the label. Groq GPT-OSS 20B uses temperature 0, JSON mode and a 512-token cap. Unknown selections and request failures count as invalid. No silent fallback.
- Hybrid delegates on negation, zero matching levels or multiple matching levels. It uses the exact same LLM observation on delegated cases. This paired simulation isolates the policy choice. A separately deployed hybrid could see different rate limits.
- Fixed always runs Standard. Single answers directly in one call under the same final output schema. Single has no plan label.

[Selections](results/v1/selections.csv) show the final choice per prompt. [Summary](results/v1/summary.json) separates first attempts, latest attempts and validation. A match is agreement with the author's effort label. It does not establish optimal cost or answer quality. Labels and the model prompt reflect the same conventions. This small sample needs independent review before generalizing.

## Answer pilot and rubric

IDs 25–30 cover two prompts per level. Each distinct selected plan runs once per prompt with GPT-OSS 120B, including fixed Standard and the single-call control. Each policy shares the same answer when it chooses that plan. Multi-agent runs use existing role prompts and temperatures with one retry per step. Single uses temperature 0.3 and at most 4096 output tokens. Candidate order reverses on odd IDs. A successful answer must validate against SynthesisOutput.

[Matched rows](results/v1/matched.csv) add routing and execution time and estimated USD. Both initial and latest answer views hold the recovered routing decisions constant. The initial view uses the first recorded attempt for each distinct execution, including any selection that first became available later. Completed means exclude failures. Missing prices stay unknown. Costs are uncached provider list estimates. Neither waiting between benchmark cases nor earlier failed attempts are included in a recovered observation. Consult the raw JSONL files for each attempt. Do not interpret those means as invoices or sustained throughput.

Two binary checks per case give at most 12 points per policy. Failures receive zero. One checks the requested count. The other checks distinct titles for naming, risk entries for each option on comparisons, or presence of the stated budget and per-idea feasibility notes for design. These are narrow format and coverage indicators. They cannot establish originality, correctness of cost arithmetic, or whether a detailed answer was appropriate. Review the saved answers before relying on a score.

The two-page PDF control generates a June distractor and a July target in memory. Check the 740 kWh claim, page 2 and the exact supporting quote separately. The live Research control checks READ COMMITTED, a PostgreSQL documentation URL and verbatim excerpts with matching source IDs. Each service has only one plan. These smoke checks do not enter the router ranking.

## Reproduction

Run from the repository root with the backend environment activated. To rebuild the committed results without credentials or network calls:

```powershell
python -m ml.evaluation.report ml/results/v1
python -m pytest -q tests/unit/test_task11.py
```

For a fresh live run, set LLM_PROVIDER=groq, LLM_API_KEY and the [Research settings](../docs/architecture/research-service.md#live-evaluation-setup) in your private environment. Use GPT-OSS 20B for the base model, 120B for review, E5 reranking, Tavily Basic with an API key, zero search retries and the documented tool prices. Use an isolated pgvector database ending in _test and a separate upload directory. No other server should hold its writer lock. Live commands consume quota. Avoid simultaneous providers sharing a quota.

```powershell
python -m alembic upgrade head
python -m ml.evaluation.routes ml/results/local
python -m ml.evaluation.answers ml/results/local
python -m ml.evaluation.controls ml/results/local
python -m ml.evaluation.report ml/results/local
```

Use a fresh output directory per configuration. Rerun the same command after quota reset to retry failed cases while preserving earlier attempts. The first v1 sweep used 2.1 seconds between routing requests and 4 seconds between executions. Subsequent runs use 10 and 18 seconds respectively after throttling. Live outputs, page availability, latency and quotas vary. Only the stored comparison is deterministic.

## Interpreting v1

On 36 development and validation requests after rate-limit recovery, rules agreed with 23 labels, the LLM with 36 and hybrid with 34 using 17 model calls. The two misses involved vocabulary in the topic itself (19 and 22). On validation alone both model-based policies matched all 12. Keep hybrid as an experimental candidate and keep direct answers as a serious control. No production switch or training decision follows from label agreement alone.

The raw first sweep produced 19 rate-limit failures. The simulated hybrid shared that traffic, so these logs cannot predict its independent rate limits. Use blind human comparisons on more varied requests before training a supervised router. Training should target actual answer utility, including latency and cost, instead of simply learning our three written labels.
