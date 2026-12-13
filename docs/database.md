# Database

PostgreSQL, accessed through SQLAlchemy (async) with Alembic migrations. This document explains every table and why it exists. For the overall design see `architecture.md`.

## 1. Diagram

<img width="2270" height="1788" alt="albot_db_diagram" src="https://github.com/user-attachments/assets/ed0bfeba-650d-4e11-955e-bb86c8f01985" />


## 2. Overview

| Group | Tables |
|---|---|
| Users | `users` |
| Catalog | `categories`, `category_criteria`, `products`, `favorites` |
| Chat | `chat_sessions`, `chat_messages` |
| Agent | `agent_runs`, `context_log`, `crawled_pages`, `agent_steps`, `search_queries`, `recommendations` |
| Admin | `admin_audit_log` |

### Where each table is defined

Each table lives in the `models.py` of the feature that owns it. Foreign keys to other features use strings (`ForeignKey("users.id")`).


| File | Tables | Enums |
|---|---|---|
| `features/auth/models.py` | `users` | none |
| `features/catalog/models.py` | `categories`, `category_criteria`, `products`, `favorites` | `stock_status` |
| `features/chat/models.py` | `chat_sessions`, `chat_messages` | `message_role`, `session_status` |
| `features/agent/models.py` | `agent_runs`, `context_log`, `agent_steps`, `recommendations` | `run_status` |
| `features/search/models.py` | `search_queries`, `crawled_pages` | none |
| `features/admin/models.py` | `admin_audit_log` | none |

`crawled_pages` and `search_queries` may move to `agent/models.py`; this is still to be confirmed.

### Common columns

`id` is the unique identity of a row (UUID). `created_at` and `updated_at` record when a row was created and last changed. They are not repeated in every table below.

## 3. Users

### `users`
The application's copy of a Zitadel user. Login happens in Zitadel, but other tables (chats, favorites) need a local row to point to. Passwords are never stored here. Roles are read from the token, not from this table.

| Column | Purpose |
|---|---|
| `external_auth_id` | The Zitadel `sub` value. The user is found by this when a token arrives (unique) |
| `email` | Display and contact (unique) |
| `last_login_at` | Last login time, for statistics |

## 4. Catalog

### `categories`
Single source for product categories (laptop, phone...). Free text would produce "Laptop", "laptob" and "notebook" as different categories.

| Column | Purpose |
|---|---|
| `slug` | Short name used in code, e.g. `laptop` (unique) |
| `name` | Name shown in the UI |
| `is_active` | If false, no new searches run in this category |

### `category_criteria`
What to look at for a category. For laptops it is RAM and GPU, for phones camera and battery.

| Column | Purpose |
|---|---|
| `category_id` | Which category |
| `version` | A new version is created when the schema or prompt changes, so old searches stay explainable. `(category_id, version)` is unique |
| `criteria_schema` | List of properties to extract (JSON) |
| `prompt_template` | Category-specific part of the LLM prompt. General prompts stay in `prompts.py` |
| `is_active` | Which version is currently used |

### `products`
Products found by the crawler. Stored so the same product is not processed again and recommendations can point to it.

| Column | Purpose |
|---|---|
| `source` + `external_id` | Which site and the product's id on that site. Together unique, so a product is never inserted twice |
| `category_id` | Category link |
| `title` | Product name |
| `price` / `currency` | Price and currency (default `TRY`) |
| `url` | Product page, to link the user to it |
| `image_url` | Product picture |
| `specs` | Cleaned specifications, e.g. `{"ram_gb": 16}`. Rule filtering uses this |
| `raw_data` | Raw crawler output, so data can be re-parsed if the parser was wrong |
| `stock_status` | `in_stock`, `out_of_stock`, `unknown` |
| `content_hash` | Fingerprint of the content; if unchanged, no update is needed |
| `scraped_at` | When the product was last fetched |

### `favorites`
Products a user liked (many-to-many between users and products). `(user_id, product_id)` is unique, so a product cannot be added twice.

| Column | Purpose |
|---|---|
| `user_id` | Who added it |
| `product_id` | Which product |

## 5. Chat

### `chat_sessions`
One conversation. Messages belong to it.

| Column | Purpose |
|---|---|
| `user_id` | Owner |
| `category_id` | Topic of the chat, if known |
| `title` | Chat title |
| `summary` | Short summary of older messages. The LLM gets this instead of the full history |
| `summary_up_to_sequence` | Last message number covered by the summary. Later messages are added as they are |
| `status` | `active` or `archived` |

### `chat_messages`
Individual messages in a chat.

| Column | Purpose |
|---|---|
| `session_id` | Which chat |
| `role` | Who wrote it: `user`, `assistant`, `system`, `tool` |
| `content` | Message content (JSON: plain text or product cards) |
| `sequence` | Order inside the chat. `(session_id, sequence)` is unique |
| `token_count` | Size of the message, used to fit the context budget |
| `is_deleted` | Soft delete: hide instead of really deleting |
| `metadata` | Extra info, e.g. which run produced the message |

## 6. Agent

### `agent_runs`
The **checkpoint** of one agent run (one user message, one full pass of the agent). If a worker crashes, another worker reads this row and continues from the saved step.

| Column | Purpose |
|---|---|
| `session_id` | Which chat the request came from |
| `trigger_message_id` | Which message started the run |
| `current_step` | Where the run is: `plan`, `collect`, `validate`, `research`, `rank`, `done`, `failed` |
| `status` | Overall state: `queued`, `running`, `waiting_user`, `completed`, `failed`, `cancelled` |
| `context_snapshot` | Small summary of the run: filters, id lists, counters. Never raw HTML |
| `replan_count` | How many times the run was re-planned (max 2) |
| `tool_call_count` | How many tools were called (max 8) |
| `cost_usd` | LLM cost spent on this run |
| `last_error` | Last error message |
| `claimed_by` / `lease_until` | Which worker runs this run and until when its claim is valid |
| `started_at` / `finished_at` | When the run started and ended |

`current_step` is *where* the run is; `status` is *how* it is doing. For example, a run asking the user a question is in `plan` with status `waiting_user`.

### `context_log`

Append-only journal of a run: one row per event (user message, step start/finish, LLM call, tool call, decision, assistant message, error). Rows are never updated. Before each LLM call, the agent reads the events it needs from here and builds a short prompt, so the whole history is never sent. Token and cost totals can be calculated with `SUM` over the rows.

This table has no `updated_at` on purpose, because rows never change. It is the exception to the common columns rule.

| Column | Purpose |
|---|---|
| `session_id` | Which chat. Makes session-level queries possible ("how many tokens did this chat use?") |
| `run_id` | Which run. Events are deleted with the run (`ON DELETE CASCADE`) |
| `message_id` | Related chat message, nullable. The message text is not copied here, so the same information never lives in two places |
| `seq` | Order inside the run (1, 2, 3...). Used instead of a timestamp because two events can happen in the same millisecond. `(run_id, seq)` is unique |
| `kind` | Event type: user_message, step_started, step_finished, llm_call, tool_call, decision, assistant_message, error |
| `actor` | Who did it: user, orchestrator, llm_cheap, llm_strong, tool |
| `step` | Agent step (plan, collect...). Empty for events like user messages |
| `replan_round` | Re-plan round (1, 2, 3), so two PLAN runs do not get mixed |
| `summary` | Short internal note, e.g. "31 products removed by price" |
| `public_message` | Sentence shown to the user. If empty, nothing is shown |
| `data` | Structured data for machines: criteria, filters, id lists, counters. Never raw HTML or full product bodies |
| `model` | LLM model used (llm_call rows only) |
| `prompt_tokens` / `completion_tokens` | Tokens sent and received (llm_call rows only) |
| `cost_usd` | Cost of this call, 6 decimals (llm_call rows only) |
| `latency_ms` | How long the call took (llm_call rows only) |
| `created_at` | When the event happened |

Indexes: `(run_id, seq)` unique, `(session_id, created_at)` for session-level queries.

`seq` is assigned in one place only: the orchestrator's journal append function. A run is processed by one worker at a time, so "last seq + 1" is enough. If two writers collide, the unique constraint catches it.

### `crawled_pages`
Raw HTML pages fetched by the crawler. They are large, so they live in their own table; `agent_runs` only points to them by id. This also prevents raw HTML from being sent to the LLM by accident.

| Column | Purpose |
|---|---|
| `run_id` | Which run fetched it. `(run_id, url)` is unique |
| `source` | Which site |
| `url` | Page address |
| `http_status` | Whether the page loaded (200) or failed (404, 403) |
| `html` | Raw page content |
| `fetched_at` | When it was fetched |

Old runs' pages will need a cleanup job later (for example after 7 days).

### `agent_steps`
A trace of every step. It answers "why did the agent recommend this?" and "why was this run so expensive?". Very useful for debugging. (Planned for removal: its content moves to `context_log` rows with `kind="llm_call"`.)

| Column | Purpose |
|---|---|
| `run_id` / `step_number` | Which run, which step in order (unique together) |
| `step` | Which step: `plan`, `collect`, `validate`, `research`, `rank` |
| `input_context` | What the LLM was shown in this step |
| `output` | What the LLM answered |
| `model` | Which model was used (cheap or strong) |
| `prompt_tokens` / `completion_tokens` | Tokens sent and received (cost calculation) |
| `latency_ms` | How long the step took |
| `error` | Error, if the step failed |

### `search_queries`
The user's request turned into a search. Keeps what filters "affordable laptop for rendering" became.

| Column | Purpose |
|---|---|
| `session_id` / `run_id` / `message_id` | Which chat, run and message |
| `raw_query` | The text that was searched |
| `extracted_filters` | Extracted filters, e.g. `{"max_price": 40000, "min_ram": 16}` |
| `search_round` | 1 for the first search, 2 or 3 when the run was re-planned |
| `status` | `pending`, `done`, `failed` |

### `recommendations`
The 3-5 products shown to the user. Without this table the information "which product was recommended and why" is lost.

| Column | Purpose |
|---|---|
| `run_id` | Which run recommended it. `(run_id, product_id)` is unique |
| `product_id` | Which product |
| `rank` | Position (1 is best) |
| `score` | Suitability score |
| `reason` | The LLM's explanation, shown to the user as "why this one" |

## 7. Admin

### `admin_audit_log`
A record of every change made in the Refine admin panel: who did what and when. For security and debugging.

| Column | Purpose |
|---|---|
| `admin_user_id` | The admin who did it |
| `action` | `create`, `update`, `delete` |
| `target_type` | What was changed: `product`, `category_criteria`... |
| `target_id` | Id of the changed item |
| `details` | Before and after values |

## 8. Enums

An enum limits a column to a fixed list of values, which prevents typos.

| Enum | Values | Used in |
|---|---|---|
| `message_role` | `user`, `assistant`, `system`, `tool` | `chat_messages.role` |
| `session_status` | `active`, `archived` | `chat_sessions.status` |
| `run_status` | `queued`, `running`, `waiting_user`, `completed`, `failed`, `cancelled` | `agent_runs.status` |
| `stock_status` | `in_stock`, `out_of_stock`, `unknown` | `products.stock_status` |

`agent_runs.current_step` and `agent_steps.step` are plain `varchar` on purpose: the steps are defined as an enum in code (`internal/fsm.py`), so adding a step does not need a migration.