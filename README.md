# AlBot Backend

AlBot helps people find the right product. The user writes a request, for example "I want an affordable laptop for rendering". The system finds the minimum requirements for that job, searches the web, collects many products, and recommends the best 3-5.

**Status: early development.** Login with Zitadel and role checks (user and admin) are working. The search agent is a state machine (PLAN, COLLECT, VALIDATE, RANK). Runs go through a RabbitMQ queue to background workers, use a real LLM and are stored in PostgreSQL; a run whose worker crashes is continued by another worker. The product data is still fake: web search and the crawler are not connected to the steps yet.

## Tech stack

- API: FastAPI
- Database: PostgreSQL (SQLAlchemy, Alembic)
- Login and roles: Zitadel (JWT)
- Queue and workers: RabbitMQ (FastStream)
- Live progress: Redis + SSE
- LLM: LiteLLM proxy
- Later: SearXNG, Crawl4AI

More details are in `docs/architecture.md` and `docs/database.md`.

## Requirements

- Python 3.12
- Poetry
- Docker Desktop (it must be running)

## Setup

### 1. Install the packages

```
poetry install
```

### 2. Create your `.env` file

Copy the example file and fill in the values:

```
cp .env.example .env
```

Never commit `.env`. It contains passwords.

### 3. Start Zitadel

Start only the services we need. Do not run `docker compose up` without names, because it will try to download every image.

```
docker compose up -d db redis rabbitmq zitadel zitadel_login zitadel_seed
docker compose ps
```

Wait until `zitadel` is healthy (1-2 minutes on the first start). `zitadel_seed` then creates the project, the login app, the roles and two test users, and exits. You do not need to open the Zitadel console. The test users are the `ZITADEL_USER_*` and `ZITADEL_ADMIN_*` values in your `.env`.

If your Zitadel is older than `zitadel_seed`, see "Existing installation" in `docs/auth-zitadel.md`.

### 4. Run the API

With the virtual environment active, start the API with:

```
dev
```

Or, without activating the environment:

```
poetry run dev
```
The `dev` command runs `uvicorn main:app --reload --app-dir src`. It is created by `poetry install` (step 1).

Open http://localhost:8000/docs, click **Authorize**, and log in.

To check your login, call `GET /me`. It returns your user id and roles. `GET /admin-only` works only for admins (others get 403).

To test two users at the same time, use a normal browser window for one user and a private window for the other.

### 5. Update the database and run a worker

After every `git pull` that adds a migration:

```
poetry run alembic upgrade head
```

`POST /agent/runs` only queues a run. A worker executes it:

```
docker compose up -d agent_worker
```

Several workers can run at once. How they share the work, and what happens when one crashes, is explained in `docs/architecture.md`, "Lost runs".

## Try the agent skeleton

The agent runs one search job as a state machine: PLAN, COLLECT, VALIDATE, RANK. For now it uses a fake LLM and 6 fake laptops, so it needs no internet, no Docker and no login.

### In Swagger

Start the API (step 4), open http://localhost:8000/docs and call `POST /agent/run-demo`:

```json
{ "query": "render alabilen uygun fiyatlı laptop" }
```

The response has `final_step` (`done` when everything worked), `recommendations` and `events` (the journal of the job, nine rows for this query). This endpoint has no authentication on purpose. Remove or protect it before deployment.

Try `render laptop` too: without "uygun fiyat" there is no price limit, so three laptops pass the filter.

## Code style

We use [Ruff](https://docs.astral.sh/ruff/) as the linter and the formatter. It replaces flake8, isort, pyupgrade and black with one fast tool. The settings are in `pyproject.toml` under `[tool.ruff]` (Python 3.12, line length 100).

| Command | What it does |
|---|---|
| `poetry run poe lint` | Check the code for problems |
| `poetry run poe lint-fix` | Fix the problems Ruff can fix by itself |
| `poetry run poe format` | Format the code |
| `poetry run poe format-check` | Show which files would be formatted, change nothing |

In VS Code, install the recommended Ruff extension (`.vscode/extensions.json`). It formats and sorts imports when you save a file.

Format on save is on in `.vscode/settings.json`, so files are formatted and their imports sorted when you save them. Run `poetry run poe lint` before you push.

The one-time Ruff reformat commits are listed in `.git-blame-ignore-revs`. To make `git blame` skip them, run once in your clone:

```bash
git config blame.ignoreRevsFile .git-blame-ignore-revs
```

## Project layout (short)

```
src/core/                  Settings, database, shared helpers
src/features/auth/         Zitadel login and roles
src/features/agent/        The search agent (fsm, orchestrator, steps, dossier, gateways)
docs/                      architecture.md, database.md
```

## Common problems

| Problem | Solution |
|---|---|
| `docker` cannot connect to the engine | Start Docker Desktop and wait until it is running |
| Login fails, or every request returns 401 | See the troubleshooting table in `docs/auth-zitadel.md` |
| Settings change has no effect | Restart uvicorn (the `.env` file is read only at startup) |
| `ModuleNotFoundError: features` when running a script or test | Run scripts with `PYTHONPATH=src`. For tests, `pyproject.toml` needs `pythonpath = ["src"]` under `[tool.pytest.ini_options]` |
| `cannot import name ...` pointing at an `__init__.py` | Package `__init__.py` files must be empty; remove old imports from them |
