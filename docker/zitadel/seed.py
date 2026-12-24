"""Prepares a local Zitadel for development. Runs as the `zitadel_seed` compose service.

Creates, only if missing: the `albot` project with its roles, the `albot-spa` login app,
and two users (a normal user and an admin). Things that already exist are never changed,
so it is safe to run on every `docker compose up`.

Zitadel generates the project ID and the client ID. The seed writes them to OUTPUT_FILE and
the local backend loads them from there, so nobody copies IDs by hand.
"""

import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

import httpx

PROJECT_NAME = "albot"
APP_NAME = "albot-spa"
ROLES = ["user", "admin"]
REDIRECT_URIS = [
    "http://localhost:5173/callback",
    "http://localhost:8000/docs/oauth2-redirect",
]
POST_LOGOUT_URIS = ["http://localhost:5173", "http://localhost:8000/docs"]

TOKEN_FILE = Path("/zitadel-data/admin.pat")
OUTPUT_FILE = Path("/app/.zitadel/seed.env")

# "zitadel" is the service name in docker-compose.yml.
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "zitadel"}

NO_TOKEN_HELP = f"""\
Zitadel seed skipped: {TOKEN_FILE} does not exist.
This Zitadel was installed before the seed existed. Nothing was changed.
See "Existing installation" in docs/auth-zitadel.md."""


class SeedError(Exception):
    """A problem the developer can fix. Printed without a traceback."""


def require_local(*urls: str) -> None:
    for url in urls:
        if urlsplit(url).hostname not in LOCAL_HOSTS:
            raise SeedError(f"Refusing to run: {url} is not a local Zitadel.")


class ZitadelSeeder:
    def __init__(self, client: httpx.Client):
        self._client = client

    def _call(self, method: str, body: dict) -> dict:
        """Calls one Zitadel v2 API method, e.g. `project.v2.ProjectService/ListProjects`."""
        response = self._client.post(f"/zitadel.{method}", json=body)
        if response.is_error:
            raise SeedError(f"{method} failed ({response.status_code}): {response.text}")
        return response.json()

    def default_org(self) -> str:
        body = {"queries": [{"defaultQuery": {}}]}
        orgs = self._call("org.v2.OrganizationService/ListOrganizations", body).get("result")
        if not orgs:
            raise SeedError("The token in admin.pat cannot see the default organization.")
        return orgs[0]["id"]

    def ensure_project(self, org_id: str) -> str:
        filters = [
            {"projectNameFilter": {"projectName": PROJECT_NAME}},
            {"organizationIdFilter": {"organizationId": org_id}},
        ]
        found = self._call("project.v2.ProjectService/ListProjects", {"filters": filters})
        if projects := found.get("projects"):
            return projects[0]["projectId"]

        body = {"organizationId": org_id, "name": PROJECT_NAME, "projectRoleAssertion": True}
        print(f"Creating project {PROJECT_NAME}")
        return self._call("project.v2.ProjectService/CreateProject", body)["projectId"]

    def ensure_roles(self, project_id: str) -> None:
        found = self._call("project.v2.ProjectService/ListProjectRoles", {"projectId": project_id})
        existing = {role["key"] for role in found.get("projectRoles", [])}
        for role in ROLES:
            if role not in existing:
                print(f"Creating role {role}")
                body = {"projectId": project_id, "roleKey": role, "displayName": role}
                self._call("project.v2.ProjectService/AddProjectRole", body)

    def ensure_app(self, project_id: str) -> str:
        """Returns the client ID of the login app."""
        filters = [
            {"projectIdFilter": {"projectId": project_id}},
            {"nameFilter": {"name": APP_NAME}},
        ]
        found = self._call(
            "application.v2.ApplicationService/ListApplications", {"filters": filters}
        )
        if apps := found.get("applications"):
            return apps[0]["oidcConfiguration"]["clientId"]

        print(f"Creating app {APP_NAME}")
        body = {
            "projectId": project_id,
            "name": APP_NAME,
            "oidcConfiguration": {
                # A public browser app: no client secret, PKCE instead.
                "applicationType": "OIDC_APP_TYPE_USER_AGENT",
                "authMethodType": "OIDC_AUTH_METHOD_TYPE_NONE",
                "responseTypes": ["OIDC_RESPONSE_TYPE_CODE"],
                "grantTypes": [
                    "OIDC_GRANT_TYPE_AUTHORIZATION_CODE",
                    "OIDC_GRANT_TYPE_REFRESH_TOKEN",
                ],
                "redirectUris": REDIRECT_URIS,
                "postLogoutRedirectUris": POST_LOGOUT_URIS,
                "developmentMode": True,  # allows http:// redirect URIs
                # The backend checks tokens itself, so it needs a JWT with the roles inside.
                "accessTokenType": "OIDC_TOKEN_TYPE_JWT",
                "accessTokenRoleAssertion": True,
            },
        }
        created = self._call("application.v2.ApplicationService/CreateApplication", body)
        return created["oidcConfiguration"]["clientId"]

    def ensure_user(self, org_id: str, username: str, password: str) -> str:
        queries = [
            {"userNameQuery": {"userName": username}},
            {"organizationIdQuery": {"organizationId": org_id}},
        ]
        found = self._call("user.v2.UserService/ListUsers", {"queries": queries})
        if users := found.get("result"):
            return users[0]["userId"]  # an existing user keeps their password

        print(f"Creating user {username}")
        body = {
            "organizationId": org_id,
            "username": username,
            "human": {
                "profile": {"givenName": username, "familyName": "Albot"},
                "email": {
                    "email": username if "@" in username else f"{username}@albot.localhost",
                    "isVerified": True,
                },
                "password": {"password": password, "changeRequired": False},
            },
        }
        return self._call("user.v2.UserService/CreateUser", body)["id"]

    def ensure_role_assignment(self, org_id: str, project_id: str, user_id: str, role: str) -> None:
        filters = [{"projectId": {"id": project_id}}, {"inUserIds": {"ids": [user_id]}}]
        service = "authorization.v2.AuthorizationService"
        found = self._call(f"{service}/ListAuthorizations", {"filters": filters})
        if existing := found.get("authorizations"):
            roles = {r["key"] for authorization in existing for r in authorization.get("roles", [])}
            if role not in roles:
                name = existing[0]["user"]["preferredLoginName"]
                print(f"WARNING: user {name} exists without the role {role}. Not changed.")
            return

        print(f"Assigning role {role}")
        body = {
            "organizationId": org_id,
            "projectId": project_id,
            "userId": user_id,
            "roleKeys": [role],
        }
        self._call(f"{service}/CreateAuthorization", body)


def read_users() -> list[tuple[str, str, str]]:
    """Returns (username, password, role) for the two development users."""
    users = []
    for role, prefix in (("user", "ZITADEL_USER"), ("admin", "ZITADEL_ADMIN")):
        username = os.environ.get(f"{prefix}_USERNAME")
        password = os.environ.get(f"{prefix}_PASSWORD")
        if not username or not password:
            raise SeedError(f"Set {prefix}_USERNAME and {prefix}_PASSWORD in .env.")
        users.append((username, password, role))
    return users


def main() -> None:
    api_url = os.environ["ZITADEL_API_URL"]
    public_url = os.environ["ZITADEL_PUBLIC_URL"]
    require_local(api_url, public_url)

    if not TOKEN_FILE.exists():
        print(NO_TOKEN_HELP)
        return

    users = read_users()
    headers = {
        "Authorization": f"Bearer {TOKEN_FILE.read_text().strip()}",
        # Zitadel picks the instance by its public host name.
        "Host": urlsplit(public_url).netloc,
    }
    with httpx.Client(base_url=api_url, headers=headers, timeout=30) as client:
        seeder = ZitadelSeeder(client)
        org_id = seeder.default_org()
        project_id = seeder.ensure_project(org_id)
        seeder.ensure_roles(project_id)
        client_id = seeder.ensure_app(project_id)
        for username, password, role in users:
            user_id = seeder.ensure_user(org_id, username, password)
            seeder.ensure_role_assignment(org_id, project_id, user_id, role)

    OUTPUT_FILE.write_text(
        "# Written by the zitadel_seed service. Do not edit.\n"
        f"ZITADEL_PROJECT_ID={project_id}\n"
        f"ZITADEL_CLIENT_ID={client_id}\n"
    )
    print("Zitadel is ready.")


if __name__ == "__main__":
    try:
        main()
    except (SeedError, httpx.HTTPError) as error:
        sys.exit(f"Zitadel seed failed: {error}")
