# Running the Docker image

The `Dockerfile` builds one image. The API, the worker and the database migrations all run from it. The image contains no configuration and no secrets: every setting comes from environment variables when the container starts, so the same image runs on any server.

`docker-compose.yml` is a development tool. It starts the app and the services it needs on one machine with local passwords. Servers do not use it.

## Commands

Build:

```
docker build -t albot-backend .
```

| Process | Command | Notes |
|---|---|---|
| API | `uvicorn main:app --host 0.0.0.0 --port 8000` | The image's default command. Listens on port 8000. |
| Worker | `faststream run workers.agent_worker:app` | Opens no port. Each replica handles one run at a time; add replicas for more. Set the stop timeout to 45 seconds (`docker run --stop-timeout 45`): the worker waits up to 30 seconds for its run, and Docker's default kills it after 10. |
| Migrations | `alembic upgrade head` | Run once per release, before the new API and worker start. Nothing runs it automatically. |

Example with the variables in a file on the server:

```
docker run --rm --env-file albot.env albot-backend alembic upgrade head
docker run -d --env-file albot.env -p 8000:8000 albot-backend
docker run -d --stop-timeout 45 --env-file albot.env albot-backend faststream run workers.agent_worker:app
```

`docker run --env-file` keeps quotes as part of the value, so write values without quotes. On a platform such as Coolify, enter the variables in its settings instead.

## Environment variables

All variables in this table are required by all three commands, because they load the same settings (`src/core/config.py`). If one is missing, the process stops at startup and the error names it. (`DATABASE_URL` appears there in lower case.)

| Name | Purpose | Secret |
|---|---|---|
| `DATABASE_URL` | PostgreSQL address. Must start with `postgresql+asyncpg://` | Yes (contains the password) |
| `RABBITMQ_URL` | RabbitMQ address (`amqp://...`) | Yes (contains the password) |
| `REDIS_URL` | Redis address (`redis://...`) | Yes, if it contains a password |
| `SEARXNG_URL` | SearXNG base URL | No |
| `CRAWL4AI_URL` | Crawl4AI base URL | No |
| `CRAWL4AI_API_TOKEN` | Crawl4AI access token | Yes |
| `LITELLM_PROXY_URL` | LiteLLM proxy base URL | No |
| `LITELLM_API_KEY` | Key the app sends to LiteLLM | Yes |
| `LITELLM_MODEL` | Default model alias, as defined in the LiteLLM config | No |
| `ZITADEL_ISSUER` | Issuer that login tokens must have; also the base of the login addresses in Swagger | No |
| `ZITADEL_JWKS_URL` | Where the API downloads Zitadel's public keys | No |
| `ZITADEL_CLIENT_ID` | Client ID used by the Swagger login | No |
| `ZITADEL_PROJECT_ID` | Audience that login tokens must have | No |

One variable is optional: `CORS_ORIGINS`, a JSON list of the browser origins that may call the API. The default is `["http://localhost:5173"]`, so set it to the frontend's real address on a server.

The other variables in `.env.example` configure the development containers, not this image.

## Services that must exist

| Service | Used for |
|---|---|
| PostgreSQL | All stored data. Development uses version 16. |
| RabbitMQ 4.3 or newer | Queue between the API and the worker. Both connect at startup. The retry rules depend on 4.3 behaviour. |
| Redis | Live run progress (pub/sub only, nothing is stored) |
| LiteLLM proxy | All LLM calls. Its config must define the alias in `LITELLM_MODEL`; ours is `docker/litellm/config.yaml`. |
| Zitadel | Login. The API checks tokens with its public keys. |
| SearXNG | Web search. JSON output must be enabled; ours is `docker/searxng/settings.yml`. The search tool exists, but no agent step uses it yet. |
| Crawl4AI | Page scraping. The settings exist, but no code calls it yet. |
