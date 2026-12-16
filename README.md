# AlBot Backend

AlBot helps people find the right product. The user writes a request, for example "I want an affordable laptop for rendering". The system finds the minimum requirements for that job, searches the web, collects many products, and recommends the best 3-5.

**Status: early development.** Login with Zitadel and role checks (user and admin) are working. The search agent exists as a skeleton: a state machine (PLAN, COLLECT, VALIDATE, RANK) that runs with a fake LLM and fake product data. The real LLM, web search, crawler, queue and database writes are not built yet.

## Tech stack

- API: FastAPI
- Database: PostgreSQL (SQLAlchemy, Alembic)
- Login and roles: Zitadel (JWT)
- Later: RabbitMQ, Redis, SearXNG, Crawl4AI, LLM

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

The Zitadel values (`ZITADEL_CLIENT_ID` and `ZITADEL_PROJECT_ID`) come from step 4 below.

Never commit `.env`. It contains passwords.

### 3. Start Zitadel

Start only the services we need. Do not run `docker compose up` without names, because it will try to download every image.

```
docker compose up -d db zitadel zitadel_login
docker compose ps
```

Wait until `zitadel` is healthy (1-2 minutes on the first start).

### 4. Set up Zitadel (one time)

Open the console: http://localhost:8080/ui/console

Login: `zitadel-admin@zitadel.localhost` with the password `ZITADEL_ADMIN_PASSWORD` from your `.env` (the default is `Password1!`).

Then:

1. Create a project named `albot`. Turn on **Return user roles during authentication**.
2. Add two roles to the project: `admin` and `user`.
3. Create an application named `albot-web`: type **Web**, authentication method **PKCE**.
4. Turn on **Development Mode**.
5. Redirect URIs:
   - `http://localhost:8000/docs/oauth2-redirect`
   - `http://127.0.0.1:8000/docs/oauth2-redirect`
6. In the token settings, set **Auth Token Type** to **JWT** and add the user roles to the access token.
7. Create a test user (turn on "email verified") and give roles in **Role Assignments**: `admin` for the admin user, `user` for the test user.
8. Copy the **Client ID** (from the application) and the **Project ID** (from the project) into your `.env`.

### 5. Run the API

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

## Try the agent skeleton

The agent runs one search job as a state machine: PLAN, COLLECT, VALIDATE, RANK. For now it uses a fake LLM and 6 fake laptops, so it needs no internet, no Docker and no login.

### In Swagger

Start the API (step 5), open http://localhost:8000/docs and call `POST /agent/run-demo`:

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
| `redirect_uri is missing` | Add the exact redirect URI in the Zitadel application |
| Roles are empty or the token is not a JWT | Check the application's token settings (JWT, add roles) |
| `Invalid audience` or `Invalid issuer` | Check `ZITADEL_PROJECT_ID` and `ZITADEL_ISSUER` in `.env`, then restart the API |
| Settings change has no effect | Restart uvicorn (the `.env` file is read only at startup) |
| `ModuleNotFoundError: features` when running a script or test | Run scripts with `PYTHONPATH=src`. For tests, `pyproject.toml` needs `pythonpath = ["src"]` under `[tool.pytest.ini_options]` |
| `cannot import name ...` pointing at an `__init__.py` | Package `__init__.py` files must be empty; remove old imports from them |
