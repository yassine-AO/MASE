# MASE V2 — Multi-Agent Simulation Engine

> **Task 07 — Brainstorm workspace and replay**
>
> React displays live agent activity, structured results and historical playback. FastAPI accepts Brainstorm runs, streams typed events, and stores execution traces in PostgreSQL. See the [API and trace storage guide](docs/architecture/fastapi-and-trace-storage.md), the [Brainstorm guide](docs/architecture/brainstorm-service.md), and the [runtime guide](docs/architecture/orchestration-and-message-bus.md).
>
> **Task 09 — Research Engine.** Search, source reading, evidence verification and synthesis use the existing orchestration and replay stack. See the [Research service guide](docs/architecture/research-service.md).
>
> **Task 10 — Trace Replay & Execution Limits.** Ordered zero-execution trace replay (`GET /api/v1/runs/{run_id}/replay`, `WS /api/v1/runs/{run_id}/events`), per-run execution limits (`ExecutionPolicy`), centralized budget/timeout enforcement, and cost observability. See the [Trace Replay and Execution Limits guide](docs/architecture/trace-replay-and-execution-limits.md).

---

## A. Project Introduction

**MASE V2 (Multi-Agent Simulation Engine)** is an AI engineering final-year project developed by a team of three students. It is a multi-agent AI orchestration engine that receives user requests and intelligently selects specialized AI agents to accomplish tasks.

### What Problem It Solves

Many LLM-based applications rely on either a single general-purpose prompt or a fixed, hardcoded chain of agents. Both approaches have clear limitations:

- **Fixed heavy pipelines** waste tokens, money, and time by running multiple expensive agents on simple requests.
- **Single-agent setups** struggle on complex tasks that benefit from structured division of labor, critique, source verification, or document grounding.
- **Lack of observability** makes it difficult to inspect why an agent pipeline succeeded or failed, or to compare alternative agent configurations objectively.

### Why Multi-Agent Orchestration & Learned Routing

Multi-agent orchestration breaks complex requests into focused roles—such as generating ideas, critiquing weaknesses, verifying facts, or extracting citations—coordinated through a shared architecture.

The core innovation of MASE V2 is its **Learned Router**. Instead of relying solely on static `if/else` rules or always invoking the maximum number of agents, the Learned Router predicts which valid agent configuration will best balance three competing objectives for a given request:

- **Response quality**
- **Execution cost**
- **Latency**

### Academic Objective

The main academic objective of MASE V2 is to design, implement, and empirically evaluate an observable multi-agent orchestration engine where routing decisions are informed by offline machine learning trained on structured execution traces and benchmark evaluations.

---

## B. Target Workflow

A typical request flows through MASE V2 as follows:

1. **User Request:** The user submits a request (and optionally uploads a document) through the React frontend.
2. **API Reception:** FastAPI receives the request, validates its schema, and forwards it to the engine.
3. **Routing Decision:** The **Learned Router** selects a valid configuration of agents suited to the request.
4. **Orchestration:** The **Orchestrator** takes the selected configuration and manages execution order, agent dependencies, and workflow completion.
5. **Agent Communication:** Specialized agents exchange structured messages through the **Message Bus** and read/write intermediate context in **Shared Memory**.
6. **External Capabilities:** Agents access external tools and capabilities (such as LLM APIs, web search, or PDF parsing) through the **Adapter Layer**.
7. **Response Synthesis:** The system combines the agents' outputs into a final structured response returned to the user.
8. **Trace Capture:** Execution events, messages, timings, and costs are saved in the **Trace Store** for **Simulation Replay** and **Evaluation**.
9. **Offline Router Training:** An offline ML pipeline uses benchmark results and historical traces to train and improve future routing decisions.

### Router vs. Orchestrator

- **Learned Router (Selection):** Decides *which* valid agent configuration should handle a request, optimizing for quality, cost, and latency.
- **Orchestrator (Execution):** Executes the chosen configuration—managing step ordering, dependencies, parallel or sequential execution, and state transitions.

> **Note on Training:** Model training does **not** occur automatically after every user request. Routing models are trained and evaluated **offline** using curated datasets, execution traces, and benchmark runs.

---

## C. Target Architecture

- **Learned Router:** Selects an appropriate agent configuration for an incoming request based on learned trade-offs between quality, cost, and latency.
- **Orchestrator:** Coordinates the execution lifecycle of the selected agents, enforcing dependencies and execution order.
- **Agent Registry:** Maintains metadata about available agents, their capabilities, input/output contracts, and valid configurations.
- **Message Bus:** Provides structured, traceable message passing between agents during a simulation run.
- **Shared Memory:** Stores shared session context, intermediate artifacts, and state accessible to collaborating agents.
- **Adapter Layer:** Abstracts external integrations (e.g., LLM providers, search tools, PDF extraction) behind clean interfaces so core logic stays decoupled.
- **Trace Store & Simulation Replay:** Persists step-by-step execution events, messages, and metrics so past runs can be replayed, inspected, and debugged.
- **Evaluation Framework:** Benchmarks agent configurations and routing strategies against quality, cost, and latency metrics.

---

### Core Contracts (Task 02)

All shared data contracts and the abstract agent interface are implemented in `backend/agents/base.py` and `backend/schemas/` using Pydantic V2:

- **Agent Contract** (`backend/agents/base.py`, `backend/schemas/agent.py`): `BaseAgent`, `AgentDefinition`, `AgentContext`, `AgentResult` (with status/output/error consistency), `ExecutionMetrics` (finite floats and token consistency)
- **Message Contract** (`backend/schemas/message.py`): `Message` (JSON-compatible `JsonValue` payload)
- **RunState Contract** (`backend/schemas/run.py`): `RunState` (lifecycle invariants and timestamp ordering) and `VALID_RUN_TRANSITIONS`
- **Execution Plan Contract** (`backend/schemas/plan.py`): `ExecutionPlan`, `ExecutionStep` (DAG/cycle validation, unique dependencies, terminal `final_step_id`)
- **Typed Event Contracts** (`backend/schemas/events.py`): `BaseEvent`, 13 frozen typed event/payload pairs (with replayable agent/message/tool outputs), `TraceEvent`, `TraceEventAdapter`
- **Statuses & Errors** (`backend/schemas/enums.py`, `backend/schemas/errors.py`): Standardized enums, `NonEmptyStr`, `UtcDatetime`, and `ErrorResponse`

See [docs/architecture/core-contracts.md](docs/architecture/core-contracts.md) for full technical documentation and [docs/architecture/MASE_Core_Contracts_Guide.pdf](docs/architecture/MASE_Core_Contracts_Guide.pdf) for the team developer guide.

---

## D. Main Services

MASE V2 organizes its specialized agents around three primary user-facing services:

### 1. Brainstorm Engine

Generates, evaluates, critiques, and improves ideas through structured multi-agent collaboration (e.g., ideator, critic, refiner).

- **Example request:** *"Propose 5 monetization ideas for a campus carpooling app and critique the feasibility of each."*
- **Expected result:** A structured list of ideas accompanied by feasibility critiques, identified risks, and refined recommendations.

### 2. Research Engine

Searches for information, analyzes sources, verifies facts, and produces structured research reports.

Select **Research** in the workspace or send `service: "research"` to `POST /api/v1/runs`. The offline default uses labeled synthetic fixtures. Use the [Research service guide](docs/architecture/research-service.md) for provider configuration and validation limits.

- **Example request:** *"Compare the main consensus mechanisms used in modern Layer-1 blockchains with recent trade-offs."*
- **Expected result:** A synthesized research report comparing the mechanisms, highlighting verified facts, and citing the analyzed sources.

### 3. Document Analyzer

Processes PDF documents, extracts information, analyzes content, verifies claims, and produces summaries with page references.

- **Example request:** *"Summarize the methodology and key experimental limitations of this uploaded PDF paper."*
- **Expected result:** A structured summary of the methodology and limitations with explicit page references (e.g., `p. 4`, `pp. 7–8`) grounded in the document.

---

## E. Repository Structure

```text
MASE/
│
├── backend/
│   ├── api/
│   ├── core/
│   │   ├── orchestrator/
│   │   ├── registry/
│   │   ├── message_bus/
│   │   └── memory/
│   ├── agents/
│   ├── services/
│   │   ├── brainstorm/
│   │   ├── research/
│   │   └── document_analyzer/
│   ├── adapters/
│   ├── router/
│   ├── database/
│   └── schemas/
│
├── frontend/
│   ├── components/
│   ├── pages/
│   ├── services/
│   ├── hooks/
│   ├── src/
│   ├── public/
│   ├── types/
│   └── tests/
│
├── ml/
│   ├── datasets/
│   ├── training/
│   ├── evaluation/
│   └── models/
│
├── tests/
│   ├── unit/
│   ├── integration/
│   └── e2e/
│
├── docs/
│   ├── architecture/
│   ├── conception/
│   └── diagrams/
│
├── scripts/
│
├── README.md
└── .gitignore
```

### Folder Descriptions

#### `backend/`
- `backend/api/` — Exposes health, runs, history, traces, uploads, and event streaming.
- `backend/core/` — Coordinates service-independent execution.
- `backend/core/orchestrator/` — Resolves agents, schedules steps and enforces execution policy, budgets, timeouts, and cost pricing.
- `backend/core/registry/` — Validates agent metadata and plans.
- `backend/core/trace/` — Reconstructs and verifies deterministic simulation replays from persisted trace events without re-executing agents or providers.
- `backend/core/message_bus/` — Delivers typed messages and streams ordered events.
- `backend/core/memory/` — Isolates per-run state and builds agent contexts.
- `backend/agents/` — Defines BaseAgent for service implementations.
- `backend/services/` — Will contain the high-level service workflows built on top of the core engine.
- `backend/services/brainstorm/` — Implements the Brainstorm Engine workflow (idea generation, critique, feasibility analysis, and synthesis).
- `backend/services/research/` — Runs the Research Engine plan and verifies quote provenance and evidence support.
- `backend/services/document_analyzer/` — Indexes PDF passages, retrieves evidence and validates quotes for page-referenced summaries and answers.
- `backend/adapters/` — Provides unified adapter interfaces to external APIs and tools (e.g., `BaseLLMAdapter`, `MockLLMAdapter`, `OpenAICompatibleLLMAdapter`).
- `backend/router/` — Selects a Brainstorm plan using deterministic rules.
- `backend/database/` — Will contain database models, connection setup, migrations, and trace storage persistence.
- `backend/schemas/` — Defines the shared Pydantic contracts.

#### `frontend/`
- `frontend/components/` — Structured recommendations, agent activity and replay timeline.
- `frontend/pages/` — Workspace, historical runs and simulation detail.
- `frontend/services/` — REST and WebSocket client for FastAPI.
- `frontend/hooks/` — Run loading, stream resumption, history and local playback.
- `frontend/types/` — REST, WebSocket and Brainstorm contracts.
- `frontend/src/` and `frontend/public/` — App shell, hash routes, shared styles and static assets.
- `frontend/tests/` — Playwright browser scenarios.

#### `ml/`
- `ml/datasets/` — Will store dataset preparation scripts and structured benchmark/trace datasets used for router training.
- `ml/training/` — Will contain scripts and experiments used to train the learned routing models.
- `ml/evaluation/` — Will contain evaluation scripts and metrics for comparing routing strategies on quality, cost, and latency.
- `ml/models/` — Will hold model loading/export utilities and local trained model artifacts (ignored by Git when large).

#### `tests/`
- `tests/unit/` — Contains isolated unit tests for core components, agents, adapters, and router utilities.
- `tests/integration/` — Exercises the router, orchestrator, bus and memory with offline mock agents.
- `tests/e2e/` — Will contain end-to-end tests simulating full user requests across the system.

#### `docs/`
- `docs/architecture/` — Will contain architecture decision records (ADRs) and system design documentation.
- `docs/conception/` — Will contain project conception documents, specifications, and academic reports.
- `docs/diagrams/` — Will contain technical diagrams explaining system architecture, workflows, and component interactions.

#### `scripts/`
- `scripts/` — Will contain developer utility scripts (e.g., data seeding, benchmark runners, local dev helpers).

---

## F. Planned Technical Stack

> **Note:** This table includes future components. See section I for implemented capabilities.

| Layer | Planned Technologies |
| :--- | :--- |
| **Backend & API** | Python, FastAPI, WebSockets |
| **Frontend** | React, TypeScript |
| **Database** | PostgreSQL |
| **LLM & Document Processing** | LLM APIs, PyMuPDF |
| **ML & Retrieval** | Sentence Transformers, scikit-learn, FAISS *(optional)*, PyTorch *(optional, for advanced router experiments)* |
| **Testing** | pytest |

---

## G. Team Responsibilities

The project is developed by a team of three engineering students with provisional ownership areas:

- **Student 1 — Backend & Architecture:** Responsible for the MASE Core, orchestrator, registry, message bus, APIs, database, and shared memory.
- **Student 2 — Agents & Services:** Responsible for Brainstorm, Research, Document Analyzer, and external adapters.
- **Student 3 — Machine Learning & Evaluation:** Responsible for routing strategies, benchmark datasets, model training, and performance evaluation.

**Shared Responsibilities:** Frontend integration, simulation replay, testing, and documentation.

---

## H. Development Phases

1. **Project Initialization** — Establish repository structure, conventions, `.gitignore`, and foundational documentation.
2. **Conception & Architecture** — Finalize system diagrams, data schemas, agent contracts, and database design.
3. **Core Engine Implementation** — Build the orchestrator, agent registry, message bus, shared memory, and FastAPI/WebSocket API.
4. **Agent Services Development** — Implement Brainstorm, Research, and Document Analyzer services along with required adapters.
5. **Replay & Observability** — Implement trace persistence, simulation replay, and frontend inspection views.
6. **Router Training & Evaluation** — Collect benchmark traces, train offline routing models, and evaluate quality/cost/latency trade-offs.
7. **Integration, Testing & Final Presentation** — Complete end-to-end testing, polish the UI, and finalize academic documentation and demo.

---

## I. Current Project Status

The Brainstorm engine supports the Simple, Standard, and Advanced plans. The API accepts concurrent runs and makes the PostgreSQL journal available through REST and WebSocket. Document Analyzer and Research use the same orchestration and trace APIs. Learned routing is future work.

After installing the backend dependencies, run the offline scenarios from the repository root.

```bash
python -m pytest -q tests/integration
```

---

## J. Local Development Setup

### Prerequisites

- **Python** 3.11+
- **Docker** with Compose for PostgreSQL
- **Node.js** 20+ (tested with 22) and **npm**

### 1. Environment Configuration

Copy `.env.example` to `.env` at the repository root and adjust values if needed:

```bash
cp .env.example .env
```

On Windows PowerShell:

```powershell
Copy-Item .env.example .env
```

### 2. Backend Setup (FastAPI)

Create a virtual environment, activate it, and install backend dependencies:

```bash
python -m venv .venv
# Linux / macOS:
source .venv/bin/activate
# Windows PowerShell:
# .\.venv\Scripts\Activate.ps1

pip install -r backend/requirements.txt
python scripts/download_embeddings.py  # once per user, about 500 MB
```

From the repository root, start PostgreSQL, apply the migration, and run the API:

```bash
docker compose up -d --wait postgres
python -m alembic upgrade head
uvicorn backend.api.main:app --host 127.0.0.1 --port 8000
```

Verify the health endpoint:

```bash
curl http://localhost:8000/health
```

Expected response:

```json
{"status":"ok","service":"mase-v2-backend","version":"0.1.0"}
```

### 3. Frontend Setup (React + TypeScript + Vite)

In a second terminal, start from the repository root.

```bash
cd frontend
npm ci
npm run dev -- --strictPort
```

Open `http://localhost:5173`. Use the exact origin in the backend's `FRONTEND_URL` for HTTP and WebSocket access. The connection indicator checks `/health`. Runs and uploads also require a migrated PostgreSQL database.

Vite reads client settings from `frontend/.env.local`. For custom settings, copy [frontend/.env.example](frontend/.env.example) there and restart Vite. The defaults are `VITE_API_BASE_URL=http://localhost:8000` and `VITE_MAX_UPLOAD_BYTES=10485760`. Keep the latter aligned with the server's `MASE_MAX_UPLOAD_BYTES`. Never put secrets in client settings.

1. In **Atelier**, enter a request of up to 12,000 characters or choose an example. Select **Lancer la simulation** and follow agent activity. With `LLM_PROVIDER=mock`, results are deterministic and runs may finish almost instantly.
2. Inspect ranked ideas, risks, feasibility and action plans. **Références internes** shows matching agent contributions. Brainstorm supplies no external citations.
3. Use **Historique** to filter by status and reopen a run. **Rejouer** reconstructs agent states from the saved events. Select an event to inspect its data. Playback uses one event per second at 1× and preserves the original timestamps.
4. **Importer un PDF** stores a separate PDF. The latest receipt stays in the current tab's session storage. Use **Résumer le PDF** for a summary or enter a question and click **Interroger le PDF**. **Lancer la simulation** still sends only the prompt to Brainstorm.

#### Frontend verification

Run the following commands from `frontend/`. Playwright starts Vite on port 5173. If Vite is already running for this project, set `MASE_REUSE_VITE=1` for the test commands.

```bash
npm run build
npx playwright install chromium
npm test
```

The build type-checks the app and tests, then bundles the app. The default browser suite uses simulated HTTP and WebSocket traffic and skips the database scenario. Set `CHROME_CHANNEL=chrome` to use installed Google Chrome instead of downloading Chromium.

To include the integration scenario, start FastAPI with `LLM_PROVIDER=mock` and a dedicated development database. The integration tests create PDFs and simulations and need the local E5 model. Run one of the following commands.

```bash
MASE_E2E=1 npm test -- --workers=2
```

```powershell
$env:MASE_E2E = "1"
npm test -- --workers=2
```

Playwright writes screenshots to `frontend/test-results/` and replaces them on the next run. See the [Task 07 verification report](docs/task07/README.md) for evidence and review steps.

### 4. Running the Test Suite (Pytest)

From the repository root:

```bash
python -m pytest -v tests
```

Set `MASE_TEST_DATABASE_URL` to a dedicated PostgreSQL database ending in `_test` to include the PostgreSQL integration tests. See the [PowerShell setup and end-to-end demo](docs/architecture/fastapi-and-trace-storage.md#validation-sur-un-postgresql-isolé).

## Task 08 · Document Analyzer

Run the setup above with PostgreSQL 15 and pgvector. Compose provides the extension.
The migration needs permission to create the vector extension. Keep existing volumes
and back up any older PostgreSQL installation before switching images.
The model cache is in ~/.cache/mase/e5-small. Inference runs locally on CPU.

1. Upload a text PDF using POST /api/v1/uploads (multipart field "file").
2. Send the receipt UUID in POST /api/v1/runs.

```json
{
  "service": "document_analyzer",
  "upload_id": "replace-with-upload-uuid",
  "mode": "qa",
  "prompt": "What does the report say about wind energy?"
}
```

For a summary use "mode": "summary" and a prompt such as "Summarize the main concepts."
Follow the standard run, trace and event URLs. Page numbers start at 1.
The extract step builds the index once per upload. Subsequent runs reuse it.
The retrieve step selects the six closest passages for Q&A, or all passages in
document order for summaries. The analyzer batches up to twelve passages per
LLM call. The verifier rejects unknown sources and mismatched quotes. It derives
page numbers from the index. Quote matching cannot establish semantic entailment.

- Limits are 10 MiB by default, 100 pages and 256 passages of up to 450 characters.
  Scanned pages need external OCR. Page gaps are returned in unreadable_pages.
- With LLM_PROVIDER=mock the service returns labeled excerpts for offline testing.
  A configured live provider receives the prompt and selected passages, potentially
  the full readable text for summaries. Use only authorized documents.
- Files, passages, embeddings and traces persist locally. This is a trusted local
  demo without per-user access controls. Keep it bound to loopback.
- Run python -m pytest tests with MASE_TEST_DATABASE_URL pointing to a separate
  database ending in _test. See the frontend integration instructions above.
- Model reference [multilingual-e5-small](https://huggingface.co/intfloat/multilingual-e5-small).
  [PyMuPDF extraction](https://pymupdf.readthedocs.io/en/latest/recipes-text.html)
  and [pgvector cosine search](https://github.com/pgvector/pgvector).
