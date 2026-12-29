# Research service and source verification

Research answers questions from cited passages. Discovery, reading, evidence verification and synthesis execute as four MASE agents under `research.standard.v1`. The same run UUID identifies the API request, orchestrator state, events, messages and PostgreSQL records.

## Runtime

```mermaid
flowchart LR
    A[React or HTTP client] --> B[FastAPI and RunManager]
    B --> C[RuleRouter and PlanRegistry]
    C --> D[Orchestrator and AgentResolver]
    D --> E[Search]
    E --> F[Source reader]
    F --> G[Evidence verifier]
    G --> H[Research synthesizer]
    D -. execution events and MessageBus .-> I[(PostgreSQL trace)]
    H -. report .-> I
    I --> J[REST history and WebSocket replay]
    J --> A
```

| Step | Responsibility | Trace data |
| --- | --- | --- |
| `research.search` | Validates the question, normalizes whitespace, preserves its wording, retrieves ranked metadata and deduplicates URLs. Kafka and RabbitMQ publisher documentation is promoted when present. | Provider, source count and search tool events |
| `research.read` | Reads independently of search snippets, extracts bounded text and retains passages with source-scoped identifiers. Source errors and duplicate redirect targets are recorded. | Read and passage counts, skipped source reasons and reader tool events |
| `research.verify` | Checks source ownership and exact quotes. Reviews relevance, semantic support and conflicts using the existing LLM interface in live mode. Fixture claims use curated quote pairings. | Proposed and verified claim counts, accepted and rejected citation counts, model usage where available |
| `research.synthesize` | Orders verified findings. Formats a report from fixed statements and validated evidence. A model can propose a permutation of verified IDs when multiple live findings qualify. | Final report and observed timing and model usage |

Every step uses the existing `AgentRegistry`, `PlanRegistry`, `RuleRouter`, `AgentResolver`, `Orchestrator`, `EventStream` and `MessageBus`. The run keeps raw extracted text and unverified material in an in-memory workspace. Step outputs include bounded counters. PostgreSQL stores sources, the cited passages, exact excerpts, errors, messages and step metrics through the existing journal and JSONB columns. Once saved, the report and trace are read without running search, page reading or model generation again.

## Providers and limits

| Variable | Default | Behavior |
| --- | --- | --- |
| `SEARCH_PROVIDER` | `mock` | `mock` or `tavily` |
| `TAVILY_API_KEY` | empty | Copy from [Tavily](https://app.tavily.com/) into the private .env file. Takes precedence over keyless access. |
| `TAVILY_ALLOW_KEYLESS` | false | Opt into [limited live access](https://docs.tavily.com/documentation/keyless) with no key when SEARCH_PROVIDER=tavily |
| `RESEARCH_REVIEW_MODEL` | empty | Optional second model on the same provider for support judgments. Defaults to the proposal model. |
| `RESEARCH_RERANK_E5` | 0 | Set to 1 after downloading the PDF analyzer weights to rerank up to five lexical candidates per live source with multilingual E5. |
| `SEARCH_MAX_RESULTS` | `5` | 1–10 sources per question |
| `SEARCH_TIMEOUT_SECONDS` | `10` | 0.1–20 seconds per Tavily attempt, including response streaming |
| `SEARCH_MAX_RETRIES` | `1` | 0–2 additional attempts for transient failures |
| `SEARCH_READ_TIMEOUT_SECONDS` | `8` | 0.1–15 seconds per source across DNS, robots and redirects |
| `LLM_PROVIDER` | `mock` | See the existing LLM adapter setup. Live semantic review requires a configured real provider. |

Mock mode recognizes supported forms of a single, direct Kafka and RabbitMQ comparison about retention or replay in French or English. It matches the whole question before loading the bundled synthetic pages. Incidental mentions, topic exclusions and extra requests return `insufficient_evidence` with zero citations. Rephrase within the documented comparison forms to rehearse the workflow, for example `Compare Kafka and RabbitMQ message retention and replay.`

Tavily uses the official `POST /search` endpoint and requests basic search, limited results and published dates where provided. Search answers and raw page content are disabled. Missing dates remain absent. HTTP authentication, budget, timeout, rate limit, invalid payload and connectivity errors are classified. The adapter honors bounded `Retry-After` values and stops when the requested wait exceeds two seconds. Research loads search configuration within its own run, and a Tavily error terminates that run. The credentials and provider response bodies stay out of trace errors. Configure billing and provider access before using live mode. [Tavily Search API](https://docs.tavily.com/documentation/api-reference/endpoint/search)

### Live evaluation setup

Set `LLM_PROVIDER=groq`, `LLM_MODEL=openai/gpt-oss-20b` and `RESEARCH_REVIEW_MODEL=openai/gpt-oss-120b`. Supply the Groq key via `LLM_API_KEY`. Enable Tavily and set `SEARCH_MAX_RETRIES=0` for one search request per search step. Restart the backend after changing the environment. Live queries go to Tavily and selected passages go to the model provider.

For comparable list-price estimates use this .env entry with live Tavily Basic search. The local reader has no external API fee. Each search step counts once even if internal retries are enabled. Remove this override for mock search.

```dotenv
MASE_TOOL_PRICING_JSON='[{"tool_name":"search","price_per_call_usd":0.008,"source":"https://docs.tavily.com/documentation/api-credits"},{"tool_name":"page_reader","price_per_call_usd":0,"source":"local HTTP reader"}]'
```

Free credits, keyless access, token caching and plan discounts can reduce actual charges. The estimate excludes local compute. Models from the same family can share errors, so review source dates and evidence manually when scoring quality.

## Web reading and evidence

- Only public HTTP(S) URLs on their standard ports are eligible for reading. DNS answers are validated, including mixed public and non-public responses. Each connection uses a validated address while preserving the original `Host`, SNI and certificate verification. Each redirect is checked again. The reader disables ambient proxies, redirects handled by the transport and cross-request connection reuse. [OWASP SSRF prevention](https://cheatsheetseries.owasp.org/cheatsheets/Server_Side_Request_Forgery_Prevention_Cheat_Sheet.html)
- The reader checks `robots.txt` and stops conservatively when access rules are unavailable or contain unsupported wildcard restrictions. It skips access-denied responses, pages that declare snippet restrictions or a recognizable paywall, compressed responses, unsupported MIME types, and oversized downloads. It executes no JavaScript, requests no credentials and uses no session cookies. It runs up to three source jobs in parallel, evaluates up to four successive URLs per source, and caps each `robots.txt` and page download at 64 KiB and 1 MiB respectively.
- HTML extraction drops common non-content elements and prefers `<main>` or `<article>`. It normalizes whitespace and HTML entities. Selection keeps up to two 900-character passages per source and sixteen overall. An exact quote means a substring of that extracted normalized passage.
- `ResearchSource` records discovery URL and the final consulted URL, when available. `SourcePassage` records its owning source. `Evidence` links a claim ID to a source ID, passage ID, exact excerpt and consulted URL. The program constructs the citation URL from reader metadata. `VerifiedClaim` carries the finding or interpretation and its numbered `ResearchCitation` entries.
- The verifier rejects invented references, cross-source passages, fabricated quotes, duplicate citations and missing source reads. Live review marks each candidate relevant or irrelevant and judges whether its evidence supports the full claim. It considers scope, negation, dates and conditions. Evidence of credible disagreements is displayed as distinct cited positions when review identifies incompatible, relevant claims from distinct consulted pages.
- `publisher_documentation`, `unassessed` and `synthetic` describe source attribution. Publication by a known vendor, provider rank, semantic support and factual correctness are separate properties. Model review can miss context, accept a misleading source, miss a contradiction or be influenced by text in a page. The prompts treat retrieved text as untrusted data. Deterministic checks still constrain every persisted citation and forbid synthesis from adding new claims or URLs. Outbound network policy and rate controls are additional production deployment considerations.
- Findings carry a `fact` or `interpretation` label. The final numbered summary reuses those verified statements. When evidence falls short, `insufficient_evidence` gives an explicit abstention. With contradictions, `conflicting_evidence` keeps the opposing positions separately cited. French and English have localized runtime fallback messages. With a real model, claims follow the question language as reported by the model. Other language codes use English runtime notices.

## HTTP and WebSocket

```json
{
  "service": "research",
  "prompt": "Quelles différences entre Kafka et RabbitMQ pour la conservation et la relecture ?"
}
```

`POST /api/v1/runs` returns `202 Accepted`, a `Location` header and `run_id`, `status`, `run_url`, `trace_url` and `events_url`. A Research question accepts up to 400 characters after whitespace normalization. PDF options are supported only for Document Analyzer. Invalid input produces 422. A valid submission can transition to `failed` when a provider or agent fails. Missing search configuration is reported as `SEARCH_CONFIGURATION_ERROR` and has a more specific diagnostic at `tool.failed`.

| Method | Endpoint | Content |
| --- | --- | --- |
| GET | `/api/v1/runs` | Paginated run history |
| GET | `/api/v1/runs/{run_id}` | Terminal `final_result` or `error`, plus lifecycle fields |
| GET | `/api/v1/runs/{run_id}/trace` | Run detail, ordered typed events, messages and recorded step metrics |
| WS | `/api/v1/runs/{run_id}/events?after=0` | Live and saved events after a per-run sequence cursor |

A `ResearchResult` includes `question`, `provider`, `verification`, `status`, `language`, `summary`, `findings`, `sources`, `passages`, `limitations`, `contradictions`, `metrics` and `claim_coverage`. Each finding has a `claim_id`, `claim`, `kind` and `citations`. An abbreviated citation from the mock run looks like this.

```json
{
  "number": 1,
  "claim_id": "C1",
  "source_id": "S1",
  "passage_id": "S1-P1",
  "quote": "Kafka retains records according to topic retention settings independently of consumer reads.",
  "url": "https://kafka.mase.example/retention"
}
```

The frontend renders citation excerpts as text. Numbered entries expand the excerpts. The UI offers external links for live citations whose URLs match consulted source metadata and pass its HTTP(S) check.

## Reproduce on Windows PowerShell

From the repository root, use Python 3.11 or later, Docker Desktop and the existing pgvector Compose service.

```powershell
python -m venv .venv
& .\.venv\Scripts\python.exe -m pip install -r backend/requirements.txt
& .\.venv\Scripts\python.exe -m scripts.demo_task09 --compose

$env:MASE_TEST_DATABASE_URL = 'postgresql+asyncpg://mase:mase_local@127.0.0.1:55439/mase_task09_test'
& .\.venv\Scripts\python.exe -m pytest -v tests
```

The demo starts or reuses its isolated pgvector instance, upgrades migrations, starts FastAPI on port 58019 and submits a supported question, a simulated outage and an off-topic question with incidental fixture keywords. It verifies HTTP, WebSocket reconnection, persistence and replay after restarting FastAPI, including zero citations for the off-topic question and zero provider calls during replay. Use `--out` to choose the evidence directory. To start a browser session with this migrated test database, set `$env:DATABASE_URL = $env:MASE_TEST_DATABASE_URL`, `$env:SEARCH_PROVIDER = 'mock'` and `$env:LLM_PROVIDER = 'mock'` before running the existing FastAPI and React commands. [Local development setup](../../README.md)

## Inputs for the future benchmark

`metrics` includes sources found and read, passages retained for verification, proposed and verified claims, and accepted and rejected citations. `claim_coverage` is verified claims divided by proposed claims, or `null` when no claims were proposed. Citation coverage measures acceptance within the pipeline. Factual accuracy requires a labeled evaluation set. Execution metrics report observed timing and provider-reported token usage when available. An independent benchmark can evaluate retrieval relevance, support precision, contradiction recall and factual accuracy against annotated evidence.
