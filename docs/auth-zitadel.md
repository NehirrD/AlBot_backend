# Login with Zitadel

Zitadel handles accounts, passwords and roles. The backend only checks the token that Zitadel issues. This page covers the local setup.

## Setup (new clone)

1. `cp .env.example .env`. Keep or change the two test users (`ZITADEL_USER_*` and `ZITADEL_ADMIN_*`). Passwords need 8+ characters with an upper case letter, a lower case letter, a number and a symbol.
2. `docker compose up -d`
3. Open http://localhost:8000/docs, click **Authorize** (leave `client_secret` empty) and log in as one of the two users.
4. Call `GET /me`. It returns your user ID and roles.
5. Endpoints that use the database, such as `POST /agent/runs`, also need the tables: `docker compose exec backend alembic upgrade head`

There is nothing to click in the Zitadel console. The one-shot service `zitadel_seed` (`docker/zitadel/seed.py`) waits for Zitadel and creates what is missing:

- the project `albot` with the roles `user` and `admin`
- the login app `albot-spa` (public, PKCE, JWT access tokens)
- one user with the role `user` and one with the role `admin`

It runs on every `docker compose up`. It never changes something that already exists, so a password you changed stays changed. It refuses to run against a Zitadel that is not local.

### Where the project ID and client ID come from

Zitadel generates both IDs, so they are different on every machine. The seed writes them to `.zitadel/seed.env` (ignored by git), and the backend loads that file at startup:

- **In Docker**, the `entrypoint` in `docker-compose.yml` loads it before the service starts.
- **On your own machine** (`poetry run dev`), `core/config.py` reads it after `.env`.

In both cases old IDs in `.env` do no harm.

This is for development only. The Docker image contains no configuration: on a server everything comes from real environment variables, and the application never lets a file override them.

The frontend gets the same values from `GET /auth/config`.

## How login works

1. The frontend sends the browser to Zitadel (authorization code flow with PKCE).
2. The user logs in on Zitadel's page and returns to `http://localhost:5173/callback` with a code.
3. The frontend exchanges the code for an access token. The token is a JWT and is valid for 12 hours.
4. The frontend sends the token with every API request.
5. The backend checks the signature (with Zitadel's public keys), the issuer, the expiry date and the audience (our project ID), and reads the roles from the token.

## What the frontend must do

- Read `GET /auth/config` (no login needed): `{ "issuer": ..., "client_id": ..., "scope": ... }`.
- Give these values to an OIDC library such as `oidc-client-ts`, with the redirect URI `http://localhost:5173/callback` and the post-logout URI `http://localhost:5173`. There is no client secret.
- Request the whole `scope` string. The `...:aud` scope makes the token valid for our API, and the `...:roles` scope adds the roles. Add `offline_access` if you want a refresh token.
- Send `Authorization: Bearer <access_token>` with every request, including the SSE stream. Send the **access token**, not the ID token.

## Existing installation

Zitadel creates the seed's admin token only on its very first start. If your Zitadel is older than the seed, the seed prints "Zitadel seed skipped" and changes nothing.

### Option 1: add a token (keeps all data)

1. Open http://localhost:8080/ui/console and log in as `zitadel-admin@zitadel.localhost`.
2. Open http://localhost:8080/ui/console/users/create-machine: user name `albot-seed`, any name, **Create**.
3. **Organization**: click **+** at the top right, choose `albot-seed`, tick **Org Owner**, **Add**.
4. Back on the `albot-seed` user: **Personal Access Tokens > New > Add**. Copy the token.
5. Run this, paste the token and press Enter. The command prints nothing while it waits.

   ```
   docker compose run --rm zitadel_seed sh -c 'read token; echo $token > /zitadel-data/admin.pat'
   ```

6. Run the seed and restart the backend so it reads the new IDs:

   ```
   docker compose up -d
   docker compose restart backend
   ```

If you already have a project called `albot`, or users with the names from `.env`, the seed uses them as they are. Those users keep their current passwords.

### Option 2: start Zitadel again from zero

**This deletes all Zitadel users, projects and settings. It cannot be undone.** The Albot database is kept, but the new users have new IDs, so they do not see chats made by the old ones.

```
docker compose rm -sf zitadel zitadel_login zitadel_seed
docker compose exec db psql -U albot -d postgres -c "DROP DATABASE zitadel"
docker volume rm albot_backend_zitadel_data
docker compose up -d
docker compose restart backend
```

Use your own `POSTGRES_USER` instead of `albot` if you changed it. The volume name starts with your project folder's name; check it with `docker volume ls`.

## Troubleshooting

Start with `docker compose logs zitadel_seed`.

| Problem | Solution |
|---|---|
| The backend does not start, `zitadel_seed` exited with 1 | Read the seed's log. Usually a user name or password is missing in `.env`, or the password is too weak |
| `Zitadel seed skipped` | See "Existing installation" |
| `failed (401)` in the seed's log | The token in `admin.pat` is wrong or expired. Repeat Option 1 from step 4 |
| Zitadel shows `Errors.App.NotFound` | The backend uses an old client ID. Run the seed, then `docker compose restart backend` |
| 401 `Audience doesn't match` | The token is from an old project, or the `...:aud` scope is missing. Log in again with the scopes from `/auth/config` |
| 401 `Invalid issuer` | `ZITADEL_ISSUER` must be the address the browser uses: `http://localhost:8080` |
| 401 `Fail to fetch data from the url` | The API cannot reach Zitadel. In Docker, compose sets `ZITADEL_JWKS_URL`. On your own machine use `http://localhost:8080/oauth/v2/keys` |
| 401 `Not enough segments` | The token is not a JWT. Send the access token of the `albot-spa` app |
| `WARNING: user ... exists without the role` in the seed's log | The user already had other roles, and the seed does not change them. Add the role in the console under **Role Assignments** |
| An admin gets 403 | The role is missing in the token. Check the `...:roles` scope and the user's role assignment |
| `redirect_uri is missing` | The URI must match exactly. Use `localhost`, not `127.0.0.1` |
