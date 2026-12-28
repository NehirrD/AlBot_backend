# Architecture

This document describes how the Albot backend is organized and why. Table details live in `database.md`. The HTTP contract for the frontend lives in `api-contract.md`.

Albot is a Turkish-speaking shopping advisor. The user describes a need. The agent turns it into measurable filters, finds products on the web, filters them with code rules, and ranks and explains the best 3.

**How to read this document.** Many decisions below are agreed but not built yet. Every section says which parts exist:

- **Implemented**: the code does this today on `refactor/architecture-foundation`.
- **Planned**: agreed design. The code does not do this yet.

## 1. Tech stack

| Concern | Tool | Status |
|---|---|---|
| API | FastAPI, Uvicorn (Python 3.12) | Implemented |
| Database | PostgreSQL 16 (SQLAlchemy async, Alembic) | Implemented |
| Task queue | RabbitMQ 4.3+ through **FastStream** `>=0.7.9,<0.8` | Implemented (`agent_worker`; compose runs `rabbitmq:4.3-management`) |
| Live progress | Redis pub/sub (`redis` Python client) + SSE | Implemented (section 10, "Live progress") |
| Authentication and roles | Zitadel (JWT, role-based) | Implemented |
| Web search | SearXNG | Partly (`SearxngAdapter` and the `web_search` tool are implemented and tested; no step calls them yet) |
| Scraping | Crawl4AI | Planned (`src/adapters/crawl4ai/` holds only an empty `__init__.py`) |
| LLM | LiteLLM proxy, aliases `albot-cheap` and `albot-strong` | Implemented (provider priority and router settings are in `docker/litellm/config.yaml`) |
| Admin panel | Refine (separate frontend, talks to `/admin` endpoints) | Planned |
| Dependencies and tasks | Poetry, Poe the Poet | Implemented |

## 2. Vocabulary

| Word | Meaning |
|---|---|
| **Run** | One execution of the agent for one user message. Table `agent_runs`, class `AgentRun`, enum `RunStatus`, id `run_id`. |
| **Step** | One stage of a run: PLAN, COLLECT, VALIDATE, RESEARCH, RANK. One file per step. |
| **Journal** | `context_log`. Append-only rows. "The film" of a run. |
| **Snapshot** | `agent_runs.context_snapshot`. The current state of a run. "The photo". Python class `RunState`. |
| **Adapter** | A technical client for one external service. No prompts, no business logic. |
| **Tool** | A capability the LLM can choose and call, e.g. `web_search`. |
| **Guard** | One check in the ingress or egress pipeline, e.g. max length or PII masking. |
| **Category profile** | Everything category-specific: filter schema, spec schema, prompt text, code rules. |
| **ctx** | The object passed to every step. Class `StepContext`: it carries what a step needs to do its work (the LLM client, the data source). |

### Why "run" and not "search job"

The record used to be called `SearchJob` / `search_jobs`. It is now `AgentRun` / `agent_runs`, with `RunStatus` and `run_id`.

- "Search" already means something else here: SearXNG searches the web and Crawl4AI crawls search results. Three different "searches" caused confusion.
- Agent frameworks and LLM APIs call one execution of an agent a "run". Using the same word makes docs and tutorials easier to map to our code.

**Status:** done. The code uses `AgentRun`, `agent_runs`, `RunStatus`, `run_id` and `/agent/runs/...` (migration `b7d3f19c4a28`).

## 3. Processes

There are exactly two process types (implemented):

| Process | What it does | Replicas |
|---|---|---|
| `backend` (API) | Stateless FastAPI. Checks auth, runs the ingress pipeline, creates the `agent_runs` row, publishes `{run_id}`, serves results and SSE. | 1..N |
| `agent_worker` | FastStream RabbitMQ consumer. One message = one run. Runs the orchestrator for that run. | N |

- The message on the queue carries **only** `{"run_id": "<uuid>"}`. Everything else is read from PostgreSQL.
- There are **no** separate crawl or LLM workers and **no** saga. One worker executes the whole run, step by step. This is simpler to debug and good enough for our load.

### RabbitMQ rules (implemented in `core/rabbitmq.py` and `workers/agent_worker.py`)

- Library: **FastStream**, pinned `>=0.7.9,<0.8`.
- Queue type: **quorum queue** with `x-delivery-limit` 5.
- We declare the **dead-letter exchange and queue ourselves** in code. A message that hits the delivery limit goes there, and the run is marked `failed`.
- When the database is unavailable, the worker pauses 5 seconds and **acks**. The run row still says there is work, so the sweep (below) publishes the run again. Sending the message back instead would use up its 5 deliveries in milliseconds.
- The dead-letter consumer has no such safety net, so it retries with `RejectMessage(requeue=True)`. **Never nack.** Since RabbitMQ 4.3, `basic.nack` does not increase the delivery count, so a nacked poison message would loop forever and never reach the dead-letter queue.
- Do **not** use FastStream's FastAPI router integration (it is deprecated). Create the broker normally and connect/close it in the FastAPI `lifespan` function. The API only publishes, and gives up after 5 seconds if RabbitMQ does not answer.

### At-least-once delivery

RabbitMQ may deliver the same message twice (worker crash, network drop, requeue). We accept that and design for it:

1. **Claim before work.** A worker atomically claims the run before executing it:

   ```sql
   UPDATE agent_runs
   SET status = 'running', claimed_by = :claim_id, lease_until = now() + interval '90 seconds',
       attempt_count = attempt_count + 1
   WHERE id = :run_id
     AND (status = 'queued' OR (status = 'running' AND lease_until < now()))
   RETURNING attempt_count;
   ```

   If no row comes back, another worker owns the run (or it is finished). The worker acks the message and does nothing.

2. **Steps are safe to run twice.** A step may crash halfway and run again. Running it again must not create duplicates or wrong totals.

3. **One shared solution for idempotency.** Do not invent a fix per step. The shared rule is:
   - every write that belongs to a step goes into the **same transaction** as that step's checkpoint (section 4), so a step is either fully saved or not saved at all;
   - the final checkpoint writes the recommendations, the assistant's chat message, the `completed` status and the `run_completed` event together, so they never disagree;
   - rows shared between runs (products) use a natural unique key and `INSERT ... ON CONFLICT` (`(source, external_id)`);
   - journal rows are keyed by `(run_id, seq)`, which is already unique.

   If a new case does not fit this rule, discuss it with the team before writing special code.

### Lost runs: heartbeat, sweep and attempts (implemented)

A message can disappear while its run is not finished: the worker is killed, or RabbitMQ is down when we publish. So the message is only a wake-up call. **The `agent_runs` row is the truth**, and `lease_until` says until when somebody is expected to take care of the run.

| Part | What it does | Where |
|---|---|---|
| **Claim** | Gives the run to one attempt. `claimed_by` is `host:pid:random`, new for every attempt. | `AgentRepository.claim_run` |
| **Heartbeat** | While a run executes, a second task renews the 90-second lease every 20 seconds, however long a step takes. If the claim is gone, the run is stopped. | `AgentFacade._keep_lease` |
| **Sweep** | Every 30 seconds each worker looks for `queued` or `running` runs whose lease has passed, sets them to `queued` and publishes their id again. | `AgentRepository.requeue_lost_runs` |
| **Attempts** | Each claim adds 1 to `attempt_count`. After 3 attempts the next claim does not run anything, it marks the run `failed` (so such a run shows 4). | `AgentFacade.execute_run` |

Example: a worker is killed during RANK. Nobody renews the lease, so it runs out after at most 90 seconds. The next sweep pass publishes the run, another worker claims it, loads the snapshot and starts RANK again.

Good to know:

- **A step interrupted by a crash runs again from its beginning.** PLAN or RANK may therefore send (and pay for) the same LLM call twice. Steps that already finished are not repeated.
- **A worker that lost its claim cannot write.** Every checkpoint first updates the run row `WHERE claimed_by = <my claim id>`. If a frozen worker wakes up after another one took over, no row matches and the whole transaction is rolled back (`ClaimLostError`).
- **Waiting in a busy queue is not "lost".** A queued run gets a lease of 5 minutes, so it is published again at most once per 5 minutes. The extra message is harmless: only one claim succeeds. `FOR UPDATE SKIP LOCKED` keeps two sweeping workers from taking the same run.
- **A step must not block the event loop** (long CPU work, blocking I/O): the heartbeat runs in the same loop and would stop too.
- **Shutdown:** on `docker stop` the worker takes no new message and waits up to 30 seconds for its run (`GRACEFUL_TIMEOUT_SECONDS`). Then it releases the claim and exits, and the sweep of another worker continues the run. Docker must wait longer than that (`stop_grace_period: 45s`); its default of 10 seconds kills the worker.
- **One active run per chat.** Starting and resuming a run lock the `chat_sessions` row and refuse (`409`) if another run of the chat is `queued` or `running`. Lock order everywhere: run row first, then session row, then journal rows.
- **Resume** (`POST /agent/runs/{id}/resume`) puts a failed run back in the queue with `attempt_count` 0. It does not run anything itself.
- `POST /agent/run-demo` runs the whole agent **inside the HTTP request**, without queue or claim. Its lease is NULL, so the sweep ignores it. If the API process dies, a demo run stays `running`.

## 4. Journal vs snapshot

Two places hold the state of a run. They have different jobs.

| | Journal: `context_log` | Snapshot: `agent_runs.context_snapshot` |
|---|---|---|
| Picture | "The film" | "The photo" |
| Writes | Append only. Rows are never updated. | Overwritten after every step. |
| Holds | History, user-facing progress messages (`public_message`), admin trace, LLM call traces (`kind="llm_call"` with model, tokens, cost, latency). | Current state only: current step, filters, product **ids**, counters (replan rounds, tool calls, cost). Never product bodies, never HTML. |
| Read by | Admin panel, SSE replay, debugging, cost reports. | The worker on resume. |
| Python | `ContextDossier` (today) | `RunState` (planned) |

Rules (planned):

- **Resume reads the snapshot**, not the whole log. A worker that takes over a run loads `RunState` from `context_snapshot` and continues at `current_step`.
- **One checkpoint = one transaction.** After a step, the new journal rows and the updated `agent_runs` row (snapshot, `current_step`, counters, lease) are written in a single database transaction. There is never a state where the log says "step finished" but the snapshot does not, or the reverse.
- The **`agent_steps` table was removed.** Its content (input, output, model, tokens, latency, error) is covered by `context_log` rows with `kind="llm_call"` and `kind="error"`.

**Today (implemented):**

- `ContextDossier` holds the in-memory journal events and the `RunState` snapshot (`internal/run_state.py`). Steps read and write `dossier.state`.
- `AgentRepository.save_checkpoint()` writes the new journal rows and the `agent_runs` row (snapshot, `current_step`, counters) in **one transaction**.
- Resume loads `RunState` from `context_snapshot` (`load_dossier()`) and continues at `state.current_step`.
- **`llm_call` rows:** a step returns its LLM call metrics in `StepResult.llm_calls`. The orchestrator turns each one into a `kind="llm_call"` journal row (actor `llm_cheap` / `llm_strong` from the alias, `data` = the metrics) and adds its cost to `state.cost_usd` (a missing cost counts as 0). The rows are saved by the step's checkpoint, in the same transaction as `step_finished` and the snapshot; `save_checkpoint` copies model, tokens, latency and cost into the `context_log` telemetry columns. A failed step's calls are journaled too (from `LLMCallFailed.calls`), before its `error` row. They have no `public_message`, so they are never published to Redis.

## 5. Agent boundary: single entry, single exit

Every user input passes one gate on the way in. Every output passes one gate on the way out.

### IngressPipeline (API process, planned)

Runs on the user's message **in the API, before a run is queued**. It can reject a request. A rejected request never costs worker time or LLM tokens. The API returns `422` with a reason (see `api-contract.md`).

Example checks: message length, banned content, plan/quota limits, remaining budget, prompt injection patterns.

### EgressPipeline (worker process, implemented)

Runs in the worker on **everything** sent to the user, **before** it is written to Redis or the database:

- every SSE progress message,
- the final result (recommendation reasons, product data shown to the user).

Because the checked version is what gets stored, a user who reconnects 10 minutes later from another device sees exactly the same checked data. Nothing is checked "on the way out of the HTTP response".

### Guards

- Each check is a **guard**: one class in one file under `pipelines/guards/`.
- Guards run in an **explicit ordered list** in `registration.py`. Order matters (e.g. cheap length check before an expensive LLM-based check).
- A guard either passes the text on (maybe modified, e.g. masked) or rejects it with a reason.
- PII masking is one guard among many. It is not special.

**Today (implemented in part):**

- `pipelines/base.py` defines `Guard`, `GuardPayload`, `GuardResult` and `Pipeline`. `Guard.check(payload)` is **async** and returns `GuardResult.ok(...)` or `GuardResult.block(reason)`. `Pipeline.run()` runs the guards in list order and stops at the first block.
- Three guards exist: `MaxLengthGuard` (`pipelines/guards/max_length.py`, ingress, 2000 characters), and two **placeholder** egress guards, in this order: `PiiMaskingGuard` (`pipelines/guards/pii_masking.py`, regex masking of e-mail addresses and Turkish phone numbers; not a complete PII filter) and `BannedWordsGuard` (`pipelines/guards/banned_words.py`, masks a tiny hard-coded word list).
- The guard lists `INGRESS_GUARDS` and `EGRESS_GUARDS` are in `registration.py`.
- **Ingress is wired:** `AgentFacade.run_demo()` runs the `IngressPipeline` before the run is created. A block raises `core.exceptions.ValidationError`, which `main.py` maps to `422`. `AgentFacade.start_run()` (`POST /agent/runs`) runs it before the run is stored and published.
- **Egress is wired:** the orchestrator's `RunOutput` (`internal/run_output.py`) runs it on every `public_message` before the journal rows are written, and on every recommendation `reason` before the recommendations are saved. A blocked progress message is stored as `None` (not shown); a blocked reason is stored as `None`. See section 10, "Live progress".

## 6. Layers

```mermaid
flowchart LR
    Step["Step<br/>(plan, rank, ...)<br/>owns prompts"] --> LLM["LLMClient<br/>ask_json / ask_text"]
    Step --> TB["ToolBox"]
    TB --> Tool["Tool<br/>(web_search, ...)<br/>name + description + args schema"]
    Tool --> AD["Adapter<br/>(searxng, crawl4ai)"]
    LLM --> LAD["Adapter<br/>(llm: LiteLLM client)"]
    AD --> EXT1["SearXNG / Crawl4AI"]
    LAD --> EXT2["LiteLLM proxy<br/>→ model providers"]
    Step --> CAT["Category profile<br/>(laptop, ...)"]
```

| Layer | Job | Knows about | Location |
|---|---|---|---|
| **Step** | One stage of the run. Owns its prompt. Reads and writes `RunState`. | `ctx`, category profile | `features/agent/steps/` |
| **LLMClient** | Generic LLM access: `ask_json(...)`, `ask_text(...)`, model alias, JSON schema validation with one retry, per-call metrics. No prompts, no database access (the orchestrator writes the `llm_call` rows). | LLM adapter | `features/agent/internal/llm_client.py` |
| **Tool** | A capability the LLM chooses and calls. Has a `name`, an LLM-facing `description` and an `args` schema. Composes adapters. | Adapters | `features/agent/tools/` |
| **Adapter** | Technical client for one external service. No prompts, no business logic. Swapping a provider changes one adapter. | HTTP / SDK | `src/adapters/` |

Tools: `web_search` first. Later `search_reviews`, `youtube_transcript`.

### LLMClient (replaces the old gateway)

The old step-specific **gateway** (`LLMGateway.plan()` / `replan()` / `rank()`, class `RealLLM`) put prompt operations inside the LLM layer, so every new step needed a new gateway method. It was removed. Steps now own their LLM calls:

- `ask_json(model, system, user, schema, temperature=0.2)` sends the request with `response_format={"type": "json_object"}`, validates the answer against the pydantic `schema` and, if validation fails, retries once with the validation error in the prompt. It returns `LLMResult(value, calls)`, where `calls` is a list of `LLMCallMetrics` (one per request, retries included).
- `ask_text(model, system, user, temperature=0.7)` returns plain text the same way.
- `LLMCallMetrics` holds `alias` (what we asked for), `model` (the model that actually answered, from the response; `None` if the request failed), prompt / completion / reasoning tokens, `duration_ms` and `cost_usd`. The cost comes from LiteLLM Proxy's `x-litellm-response-cost` response header (the adapter reads it); `None` when the proxy does not send it.
- Errors: an adapter error is raised as `LLMCallFailed` (the original error is its `__cause__`); a response that fails validation twice raises `LLMValidationError`, a subclass. Both carry `calls`, so the metrics of failed calls are still journaled.
- PLAN (`PLAN_SYSTEM_PROMPT`, schema `SearchFilters`, temperature 0.2), its re-plan path (`REPLAN_SYSTEM_PROMPT`, same schema and temperature) and RANK (`RANK_SYSTEM_PROMPT`, schema `RankResponse`, temperature 0.3) call `ask_json` and return the metrics in `StepResult.llm_calls` (section 4).
- `instructor` is no longer a dependency: pydantic validation plus one retry inside `LLMClient` covers what it was used for.

Still planned: prompts move from `internal/prompts.py` into the step files, and category-specific prompt parts into category profiles.

### ctx

`ctx` is the object every step receives. It is an instance of `StepContext` (defined in `internal/gateways.py`) and carries everything a step needs to do its work, the way `HttpContext` carries everything the code needs to handle one request. Today it has two fields: `llm` (`LLMClient`) and `dataset` (`FakeDataset`, six hard-coded laptops). The name `StepContext` was chosen because the object holds services, not tools: tools are what the LLM calls.

The tool side exists separately: `internal/tool_box.py` has `ToolBox`, which looks up a tool by name, validates the LLM's arguments against the tool's `Args` model, and runs it with a timeout (default 30 s). It raises `UnknownToolError`, `InvalidToolArgsError` or `ToolTimeoutError`. `build_tool_box()` in `registration.py` creates it, but it is **not in `ctx` yet** and no step calls a tool. Tools reach adapters only through `ToolContext` (today one field: `searxng`).

## 7. LLM

- All LLM calls go through the **LiteLLM proxy** (container `litellm`, port 4000). The code never talks to a model provider directly.
- The code uses only two **aliases**:
  - `albot-cheap`: fast and cheap. Many small calls: understanding, extraction, validation.
  - `albot-strong`: ranking and tool use.
- Which real model sits behind each alias, and the provider priority, lives **only** in the LiteLLM config (`docker/litellm/config.yaml`). Changing a model must not change Python code.
- Providers are tried in `order` order (lower `order` wins):
  - `albot-cheap`: 1. Claude `claude-haiku-5-5`, 2. Cloudflare `gpt-oss-20b`, 3. Z.ai `glm-4.5-flash` (thinking off), 4. OpenRouter `nemotron-3.5-super-vl:free`.
  - `albot-strong`: 1. Claude `claude-haiku-5-5`, 2. Cloudflare `gpt-oss-120b`, 3. Z.ai `glm-4.5-flash` (thinking off), 4. OpenRouter `nemotron-3.5-super-vl:free`.
- LiteLLM reads provider API keys from environment variables (`ANTHROPIC_API_KEY`, `CLOUDFLARE_API_KEY` with `CLOUDFLARE_ACCOUNT_ID`, `ZAI_API_KEY`, `OPENROUTER_API_KEY`).
- Router settings: `routing_strategy: simple-shuffle`, `num_retries: 0`, `allowed_fails: 0`, `cooldown_time: 30` (seconds): a provider that fails is skipped for 30 seconds and the same request moves on to the next one. The last provider is never cooled down, so the alias always has something to try. Every deployment has its own `timeout`.
- `general_settings` stores models in the `litellm` database (`store_model_in_db: true`) using `LITELLM_MASTER_KEY`.

**Current state:** the active config has `albot-cheap` and `albot-strong`; the `albot-default` alias is gone. Each step picks the alias it passes to `LLMClient` (PLAN `albot-cheap`, RANK `albot-strong`); `LITELLM_MODEL` remains the adapter's default. `adapters/llm/llm_adapter.py` is an OpenAI-compatible client to the proxy.

**Historical note:** earlier versions used one alias, `albot-default`, pointing to an NVIDIA NIM model. That alias and that provider are gone.

## 8. Module layout

### Principle

- **Extension folders** are where you add things: `steps/`, `tools/`, `categories/`, `pipelines/guards/`. Adding a new one means **one new file plus one line** in an explicit ordered list in `registration.py`. There is **no auto-discovery** (no scanning folders, no decorators that register themselves). You can read `registration.py` and see everything that runs, in order.
- **`internal/`** is the engine: orchestrator, FSM, dossier/state, repository, tool box, policy. Feature code outside `agent` never imports from `internal/`.
- **A small public root**: `registration.py`, `facade.py` (what other features may call), `router.py`, `dtos.py`, `models.py`.

### Target tree

```
src/features/agent/
├── __init__.py  registration.py  facade.py  router.py  dtos.py  models.py
├── steps/       base.py plan.py collect.py validate.py rank.py (research.py later)
├── tools/       base.py web_search.py
├── categories/  base.py laptop.py (furniture.py, clothing.py later)
├── pipelines/   base.py ingress.py egress.py guards/{max_length.py, pii_masking.py, banned_words.py}
└── internal/    orchestrator.py fsm.py context_dossier.py repository.py tool_box.py policy.py run_output.py progress.py progress_bus.py llm_client.py (gateways.py, prompts.py: legacy, to be removed)
src/adapters/    llm/ (LiteLLM client)  searxng/  crawl4ai/
src/workers/     agent_worker.py (planned)
```

### Today

The target tree above **exists in code** (except `steps/research.py`). What each part does today:

| Path | State |
|---|---|
| `registration.py` | Real. Composition root. Holds the explicit lists `STEPS`, `TOOLS`, `CATEGORIES`, `INGRESS_GUARDS`, `EGRESS_GUARDS`. |
| `facade.py` | Real. `AgentFacade` is the only thing `router.py` calls. `start_run()` raises `NotImplementedError` until the queue exists; `run_demo()` is the working path. |
| `router.py` | Real and thin. Gets the facade through `Depends(get_agent_facade)`. Under `/agent/...` with `run_id`. |
| `steps/` | Real. `base.py` holds `BaseStep` and `StepResult`; `plan.py`, `collect.py`, `validate.py`, `rank.py`. No `research.py`. |
| `tools/` | Real. `base.py` holds `BaseTool`, `ToolContext`, `ToolResult`; `web_search.py` holds `WebSearchTool`. Not called by any step yet. |
| `categories/` | Real, **not wired**. `base.py` holds `CategoryProfile`, `Verdict`, `BaseRequirements`, `BaseSpecs`, `price_within_budget`; `laptop.py` holds `LaptopProfile`. Steps do not read categories yet. |
| `pipelines/` | Real. `base.py`, `ingress.py`, `egress.py`, `guards/max_length.py`, `guards/pii_masking.py`, `guards/banned_words.py`. Ingress and egress are wired (section 5). |
| `internal/orchestrator.py`, `fsm.py`, `context_dossier.py`, `repository.py`, `session_setup.py` | Real. The engine. |
| `internal/run_output.py`, `progress.py`, `progress_bus.py` | Real. Live progress: egress + publish, replay/live merge, Redis pub/sub (section 10). |
| `internal/tool_box.py` | Real. Not in `ctx` yet (section 6). |
| `internal/policy.py` | Real. `RunPolicy`: re-plan limit (2), tool-call limit (8), cost cap. The orchestrator applies it on VALIDATE -> PLAN. |
| `internal/llm_client.py` | Real. `LLMClient`: generic `ask_json` / `ask_text`, JSON schema validation with one retry, per-call metrics (section 6). |
| `internal/gateways.py`, `internal/prompts.py` | **Legacy.** `StepContext`, `DatasetGateway`, `FakeDataset` and the laptop prompts. Prompts move into steps and category profiles later. |
| `src/adapters/searxng/searxng_adapter.py` | Real. `SearxngAdapter.search(query, limit)` returns `SearchHit` models and raises `SearxngError`. |
| `src/adapters/crawl4ai/` | Empty package. |
| `src/workers/agent_worker.py` | Real. FastStream consumer for `agent_runs` and the dead-letter queue. |

The old flat files, `core/agent/base.py`, the empty `llm.py` and `features/search/clients/` are gone. `features/search/` now holds only `dtos.py` and `models.py`.

How `registration.py` works:

- The lists hold **classes**, not instances. Nothing is created at import time.
- `build_*` functions create the instances: `build_steps()`, `build_tool_context()`, `build_tool_box()`, `build_ingress_pipeline()`, `build_egress_pipeline()`, `build_orchestrator(repository)`, `build_agent_facade()`. `get_category(slug)` returns a profile class by slug.
- `get_agent_facade()` is cached and is the FastAPI dependency.
- There is **no auto-discovery**: a class that is not in a list does not run.
- The order of `STEPS` is for readers only; the FSM in `internal/fsm.py` decides the real order. The order of `TOOLS` is the order offered to the LLM. The order of the guard lists is the order they run in.

### How to add a step / tool / category / guard

Each base file also explains this in its docstring.

**A step** (`steps/base.py`)

1. Add a member to `Step` in `internal/fsm.py` and its allowed transitions to `TRANSITIONS` (and `DEFAULT_NEXT` if it has a default next step).
2. Create `steps/<name>.py` with a class that subclasses `BaseStep`, sets `name = Step.<NAME>` and implements `async def run(self, context_dossier, ctx) -> StepResult`.
3. Reach the outside world only through `ctx`. Keep `data` small and make the step safe to run twice.
4. Add the class to `STEPS` in `registration.py` and add a test under `tests/unit/agent/`.

**A tool** (`tools/base.py`)

1. If it needs a new external service, add an adapter under `src/adapters/`, a field on `ToolContext` in `tools/base.py`, and fill it in `build_tool_context()` in `registration.py`.
2. Create `tools/<name>.py` with a `BaseTool` subclass: a unique snake_case `name`, an LLM-facing `description`, an inner pydantic `Args` model, and `async def run(self, args, ctx) -> ToolResult`.
3. Do not validate arguments or handle timeouts yourself; `internal/tool_box.py` does that.
4. Add the class to `TOOLS` in `registration.py` (order = order offered to the LLM) and add a test (see `tests/unit/agent/test_tool_box.py`).

**A category** (`categories/base.py`)

1. Create `categories/<slug>.py` with a `Requirements` model (subclass of `BaseRequirements`) and a `Specs` model (subclass of `BaseSpecs`; `None` = not found).
2. Write rules as plain functions `(requirements, specs) -> Verdict`, returning `UNKNOWN` when a spec is missing. Reuse `price_within_budget`.
3. Create a `CategoryProfile` subclass that sets `slug`, `display_name`, `description`, `Requirements`, `Specs`, `plan_guidance`, `rank_guidance` and the ordered `rules` list (see `categories/laptop.py`).
4. Add the class to `CATEGORIES` in `registration.py` and add a test (see `tests/unit/agent/test_categories.py`). Note: steps do not read categories yet.

**A guard** (`pipelines/base.py`)

1. Create `pipelines/guards/<name>.py` with a `Guard` subclass that sets `name`.
2. Implement `async def check(self, payload: GuardPayload) -> GuardResult`.
3. Return `GuardResult.ok()` to pass unchanged, `GuardResult.ok(GuardPayload(...))` to pass a changed payload, or `GuardResult.block(reason)` to stop.
4. Add the class to `INGRESS_GUARDS` or `EGRESS_GUARDS` in `registration.py` at the position it should run, and add a test (see `tests/unit/agent/test_pipelines.py`).

### Other features

| Feature | Responsibility | Status |
|---|---|---|
| `auth` | Verifies Zitadel tokens, exposes the current user and role checks. Owns the `users` table. | Implemented |
| `agent` | Owns the lifecycle of one run: FSM, steps, tools, categories, pipelines, journal. | Partly |
| `chat` | Chat sessions and messages. `GET /sessions` and `GET /sessions/{id}/messages`. | History implemented; `sse.py` is an empty stub (SSE lives in `agent`) |
| `catalog` | Products, categories, favorites. | Models, partial repository |
| `search` | Search tables (`dtos.py`, `models.py`). The old clients are gone; SearXNG now lives in `src/adapters/searxng/`. | Being folded into `adapters/` and `agent` |
| `admin` | Endpoints for the Refine panel. | Stub |

## 9. Category profiles (planned)

Each product category has one profile file in `categories/`. Three categories are planned: **laptop** (first), **furniture**, and **one clothing category**.

A profile defines:

1. **`Requirements` schema**: the measurable filters PLAN must produce. For a laptop: `max_price`, `min_ram_gb`, `gpu`, `min_vram_gb`, ...
2. **`Specs` schema**: the specs we extract for each product. For a laptop: `ram_gb`, `gpu`, `vram_gb`, `cpu`, `screen_inch`, ...
3. **Prompt guidance text**: the category-specific part of the PLAN and RANK prompts.
4. **Ordered code rules**: each rule takes the requirements and one product's specs and returns `PASS`, `FAIL` or `UNKNOWN`.
   - `UNKNOWN` means the spec is missing for that product. Later this triggers the RESEARCH step to find the missing value.

Example of logic that belongs in a profile and nowhere else: the furniture profile converts the user's height into a suitable desk-height range.

**Today:** the profile machinery exists but is **not wired**. `categories/base.py` defines `CategoryProfile`, `Verdict` (`PASS`/`FAIL`/`UNKNOWN`), `BaseRequirements` (`min_price`, `max_price`), `BaseSpecs` (`price`) and the shared rule `price_within_budget`. `CategoryProfile.check()` combines the rules: any FAIL gives FAIL, otherwise any UNKNOWN gives UNKNOWN, otherwise PASS. `categories/laptop.py` defines `LaptopProfile` with laptop requirements, specs and rules, and it is listed in `CATEGORIES`. But the steps still use their own logic: laptop rules are hard-coded in `steps/validate.py` (price, RAM, dedicated GPU), the laptop prompts are in `internal/prompts.py`, and `SearchFilters` in `dtos.py` has a free-form `requirements: dict`. In the running code a missing spec is still treated as FAIL, not UNKNOWN.

## 10. Request flow

### Today (implemented)

```
Client  --POST /agent/run-demo {query}-->  FastAPI (JWT checked)
        AgentFacade.run_demo: IngressPipeline (block -> 422)
        ensure demo chat session (no chat messages), create agent_runs row
        Orchestrator runs PLAN -> COLLECT (FakeDataset) -> VALIDATE -> RANK  (inside the request)
        recommendations saved
Client  <--200 {run_id, final_step, recommendations, events}--
```

This is the demo endpoint; the client waits for the whole run. `POST /agent/runs` uses the queue (see "Queued runs" below).

### Live progress (implemented)

Every user-facing event of a run leaves the worker through one path, in this order:

```
worker (Orchestrator._save, after each step and at the end)
  1. EgressPipeline on each new public_message          internal/run_output.py
  2. journal rows -> context_log (gives each event a seq), run row updated
  3. public events -> Redis PUBLISH "run:{run_id}:events" internal/progress_bus.py
API  GET /agent/runs/{run_id}/events  (SSE, Bearer auth, owner only else 404)
  a. SUBSCRIBE to the run's channel (and wait for the confirmation)
  b. read the run status; read context_log rows with seq > Last-Event-ID (replay)
  c. send replay, then live events; drop any seq already sent      internal/progress.py
  d. close after "result" or "failed"; ": ping" after 15 s without events
```

- **The journal is the source of truth.** Redis pub/sub keeps nothing; a client that was offline gets everything from the replay. If Redis is down, the run still finishes (publish errors are logged), and clients see the events on their next (re)connect.
- **Subscribe before replay**, so an event is never missed; it may arrive twice (once in the replay, once live) and is dropped by seq.
- **One shape for both paths.** `progress.to_public_event()` turns a journal row into `{"seq", "event", "data"}`. The worker publishes exactly that and the replay builds exactly that, so they cannot drift.
- **Terminal events.** Every run ends with a `run_completed` or `run_failed` journal row. The orchestrator writes it; `AgentRepository.fail_run` does when the run is failed from outside (attempts used up, dead letter, permanent error). They become the SSE `result` / `failed` events. `run_failed` carries a fixed Turkish sentence, never the internal error text.
- If the run had already finished when the client connected, the stream sends the replay and closes without waiting for Redis.
- When nothing arrived for 15 seconds, the stream also looks into the journal. So a client still gets an event that was saved but never published (the worker died in between, or Redis was down).
- Event types and wire format: `api-contract.md`, section 5.

A resumed run keeps its old `run_failed` row; the replay skips it because a `run_resumed` row follows.

### Queued runs (implemented, under `/agent` instead of `/api`)

```mermaid
sequenceDiagram
    participant C as Client (Vue)
    participant A as API (FastAPI)
    participant P as PostgreSQL
    participant Q as RabbitMQ
    participant W as agent_worker
    participant R as Redis

    C->>A: POST /api/runs {message, session_id}
    A->>A: IngressPipeline (may reject with 422)
    A->>P: insert user message + agent_runs (status=queued)
    A->>Q: publish {run_id}
    A-->>C: 202 {run_id, session_id, status: queued}
    C->>A: GET /api/runs/{run_id}/events (SSE)
    Q->>W: deliver {run_id}
    W->>P: claim run (UPDATE ... RETURNING)
    loop each step
        W->>W: run step (LLMClient, tools)
        W->>W: EgressPipeline on public text
        W->>P: checkpoint: journal rows + run row (1 transaction)
        W->>R: publish progress event
        R-->>A: progress
        A-->>C: SSE progress
    end
    W->>P: save recommendations + assistant message, status=completed
    W->>R: publish result
    A-->>C: SSE result {run_id}
    C->>A: GET /api/runs/{run_id}/result
```

The result is stored in PostgreSQL, so the client can fetch it again at any time, from any device.

### Chat history (implemented)

- **User message:** saved in the same transaction as the run (`create_queued_run`), after the ingress pipeline.
- **Assistant message:** saved in the final checkpoint of a completed run, so there is exactly one, however often the run was retried. Its text is the public message of the last RANK step (already egress-checked).
- **A failed run has no assistant message**, because a resume may still complete it. The client sees `run_status: "failed"` on the user message.
- `run-demo` writes no messages.

## 11. Steps and transitions

The agent is a **finite state machine (FSM)** run by an **orchestrator**.

- **FSM (`fsm.py`)**: which steps exist and which transitions are allowed. Implemented.
- **Orchestrator (`orchestrator.py`)**: the only loop. Runs the current step, journals it, picks the next step. Implemented.
- Steps never call each other. Only the orchestrator calls them.

```
PLAN     -> COLLECT
COLLECT  -> VALIDATE
VALIDATE -> RANK | PLAN | RESEARCH
RESEARCH -> VALIDATE
RANK     -> DONE
any step -> FAILED   (on permanent error)
```

- `VALIDATE -> PLAN`: too few products passed. Re-plan, **at most 2 rounds**.
- `VALIDATE -> RESEARCH`: evidence is missing (rules returned UNKNOWN). A small tool loop reads reviews, forums or video transcripts, **at most 8 tool calls**.
- **Budget cap**: when the run's cost passes the cap, the orchestrator jumps to `RANK` and finishes with what it has.

A step may return `next=Step.X`. If it returns nothing, `DEFAULT_NEXT` is used. A transition that is not in the table raises an error.

For each step the orchestrator: writes `step_started`, runs the step, writes `step_finished` (summary, public message, data), picks and checks the next step, saves.

**Status:**

| Part | Status |
|---|---|
| PLAN, COLLECT, VALIDATE, RANK and the linear path | Implemented (COLLECT uses fake data) |
| `VALIDATE -> PLAN` re-planning | Implemented. `ValidateStep` asks for it when fewer than 2 products pass; `PlanStep` then calls `ctx.llm.ask_json` with `REPLAN_SYSTEM_PROMPT` to loosen the requirements (the budget is never changed) |
| Re-plan limit (2 rounds) | Implemented in the orchestrator (`RunPolicy`) |
| `RESEARCH` step, `Step.RESEARCH`, tool-call limit (8) | Planned (the limit exists in `RunPolicy.tool_call_blocked`; `Step.RESEARCH` is not in the enum; `steps/research.py` does not exist) |
| Budget cap and jump to RANK | Implemented for the re-plan loop. The orchestrator adds each LLM call's cost to `state.cost_usd` (a missing cost counts as 0) |

## 12. What the LLM sees

The LLM has no memory. It only sees what we send. Too much input lowers quality.

1. **Never send raw HTML.** Raw pages go to `crawled_pages`. The LLM sees each product in a short form (`id, title, price, ram_gb, gpu, ...`).
2. **Code first, LLM second.** Price and spec thresholds are filtered by category rules. The LLM only sees the survivors.
3. **Each step has its own small context.** PLAN sees the user request (and chat summary). RANK sees the filtered candidates and the requirements.
4. **Right model for the job.** `albot-cheap` for many small calls, `albot-strong` for ranking and tool use.
5. **Long chats are summarized.** `chat_sessions.summary` plus the latest messages, not the whole history.
6. **Cross-check output.** Prices and specs written by the LLM are compared with stored data before the user sees them. (RANK already ignores product ids the LLM invents.)

## 13. Authentication and authorization

- Zitadel handles registration, login and role assignment. The backend never sees passwords.
- The client sends `Authorization: Bearer <JWT>`. `auth/zitadel.py` verifies the token; `auth/dependencies.py` gives `get_current_user` and `require_role(...)`.
- Roles come from the token, not from a local table.
- Two roles: `user` (search and chat) and `admin` (everything, including `/admin`).
- Authorization is always enforced in the backend, regardless of what the admin panel hides.
- **Ownership:** a user may only read their own runs and sessions. For someone else's resource the API returns `404`, not `403`, so ids cannot be probed. **All `/agent/runs/...` endpoints check ownership** (`AgentFacade._get_owned_run`, `AgentRepository.run_belongs_to`). The ownership check runs before the status check, so a stranger cannot learn whether a run is completed.
- `admin` endpoints support pagination, sorting and filtering for Refine and return the total in `X-Total-Count`. Admin actions go to `admin_audit_log`.

## 14. Layering rules

Inside a feature, dependencies go in one direction only:

```
router.py  ->  facade.py / service  ->  domain logic
                     |
                     +-> repository.py   (database)
                     +-> src/adapters/   (external services)
```

- Domain logic imports no framework (no FastAPI, SQLAlchemy or httpx).
- Services and steps do not know HTTP. They raise errors from `core/exceptions.py`; `main.py` maps them to 401/403/404/409/422 in one place.
- `router.py` stays thin: check permissions, call the facade, return the result.
- External services live behind adapters. Replacing Crawl4AI or an LLM provider changes one adapter or the LiteLLM config, not the feature.

### Features do not import each other's internals

1. **Domain events** through `core/events.py` (planned), for reactions that may happen a moment later. Data that must be saved together does not use events: the agent repository calls the functions in `chat/repository.py` with its own `db` session, so a message and its run share one transaction.
2. **Facades.** A feature exposes what others may call in `facade.py`. Nobody imports another feature's `internal/`. Other features never import `agent`'s logic (`chat` reads its `models.py` and `dtos.py` for the history); `agent` reaches them through `ctx`. This prevents circular imports.

### Checked by tests

`tests/architecture/rules.py` checks the import rules of `src`: `core` and adapters import only `core`, features do not import `main` or `workers`, `agent/internal` stays private, only `registration.py` imports concrete extensions, steps reach the outside only through `ctx`, FastAPI stays in the routers, `auth/dependencies.py` and `main.py`, only `core/config.py` reads the environment, `core.database` is used only by models and repositories, and features have no import cycle.

Known violations are in `EXCEPTIONS` in that file, each with its reason. The list only shrinks: an entry that is no longer needed fails the test.

## 15. Errors

Services raise framework-independent errors from `core/exceptions.py`. `main.py` maps them to HTTP responses in one place.

**Today (implemented):**

| Error | HTTP | Raised by |
|---|---|---|
| `UnauthorizedError` | 401 | `auth` (token missing or invalid) |
| `ForbiddenError` | 403 | `auth` (role insufficient) |
| `NotFoundError` | 404 | `AgentFacade.get_run`, `get_run_events`, `get_run_result`, `resume_run` (run missing or not yours), `open_run_events`; `chat` (session missing or not yours) |
| `ConflictError` | 409 | `AgentFacade.resume_run` on a queued, running or completed run; `start_run` and `resume_run` when another run of the chat is active |
| `ValidationError` | 422 | `AgentFacade.run_demo` and `start_run` when the ingress pipeline blocks |

`core.exceptions.ValidationError` is not the same class as `pydantic.ValidationError`. Every response body is `{"detail": "<message>"}`. The router never raises `HTTPException` itself.

The tool layer has its own errors (`ToolError` and subclasses in `internal/tool_box.py`, `SearxngError` in the adapter). They are not mapped to HTTP, because tools run inside a step, not in a request handler.

In the worker, an error inside a step marks the run `failed`. An error while saving a checkpoint (`CheckpointError`) does not: the sweep tries the run again (section 3, "Lost runs").

## 16. Conventions

- Import from the package root: `from core.config import settings`, `from features.agent.facade import ...`.
- Every directory under `src/` and `tests/` has an `__init__.py`.
- Unit tests mirror the feature layout; file names start with `test_`. See "Tests" below.
- Configuration comes only from `core/config.py`. Never call `os.getenv` elsewhere.
- Secrets live in `.env` (never committed). `.env.example` lists every variable.
- Create a new file only when you can describe its job in one sentence. Split a file when it passes about 150 lines.
- Logs include the run id (`run=<id> step=<step> ...`) so one user's journey can be filtered.
- Extensions are registered by hand in `registration.py`. No auto-discovery.

### Tests

| Group | Folder | Needs Docker | Command |
|---|---|---|---|
| Unit: fakes only | `tests/unit/` | No | `poe test` |
| Architecture: import rules, config files | `tests/architecture/` | No | `poe test` |
| Integration: real PostgreSQL | `tests/integration/` | Yes, otherwise skipped with the reason | `poe test-integration` |

`poe test-all` runs everything. The folder decides the group; `tests/conftest.py` sets the marker. No group runs in CI yet.

**Shared code lives in `tests/shared/`.** When something like authentication changes, one place in the tests changes:

| File | What it gives |
|---|---|
| `auth.py` | `signed_in_client(user, facade=..., db=...)`, `USER`, `STRANGER`, `make_user()` |
| `data.py` | `make_*` builds objects in memory, `save_*` writes rows to the test database |
| `fakes.py` | The fakes of the LLM, the publisher, Redis and the repository; `make_facade()`, `make_orchestrator()` |
| `containers.py`, `database.py` | The PostgreSQL container, migrations, a database per module, `run_overlapping()` |
| `database_guard.py` | Refuses every connection except to the container of this run |

How to write a test:

1. Pick the folder. Logic goes to `unit`. What only PostgreSQL can prove (locks, transactions, constraints) goes to `integration`.
2. Take users, clients, rows and fakes from `tests/shared/`. Do not build tokens, headers or user rows in a test. Only the tests of a part itself (e.g. `tests/unit/auth/test_zitadel.py`) use that part directly.
3. Add to `tests/shared/` only what a test needs now.
4. An integration test needs no setup: `SessionLocal` already points to the module's own copy of the migrated database. Tests of one module share that copy, so create your own rows and check only those.
5. To test a race, do not sleep. `run_overlapping(lock, call_a, call_b)` holds a lock until PostgreSQL reports that both calls wait for it.

## 17. Implementation order (suggested)

1. Rename `SearchJob` → `AgentRun`. **Done.**
2. Generic `LLMClient` (`ask_json`/`ask_text`), prompts into steps, remove `gateways.py`/`prompts.py`. LiteLLM aliases `albot-cheap`/`albot-strong`. **`LLMClient` done; prompts still in `prompts.py`.**
3. `RunState` snapshot, one-transaction checkpoint, resume from snapshot.
4. Module layout (`internal/`, `registration.py`, `facade.py`). **Done.**
5. `agent_worker` with FastStream, quorum queue, DLX, claim/lease, heartbeat and sweep. **Done.**
6. Ingress/egress pipelines with the first guards (`max_length`, `pii_masking`). **Done** (egress guards are placeholders).
7. Redis progress + SSE endpoint (**done**, under `/agent/runs/{id}/events`), remaining `/api/runs` endpoints per `api-contract.md`.
8. Laptop category profile, then the `web_search` tool and real COLLECT. **Profile and `web_search` built; wiring them into the steps and real COLLECT remain.**
9. Re-plan limit, budget cap, then RESEARCH with the 8-tool-call limit.
10. Furniture and clothing profiles.