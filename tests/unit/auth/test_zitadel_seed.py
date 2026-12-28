import json
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import httpx
import pytest

# Loaded by path: `import docker` finds the Docker SDK (a dependency of testcontainers).
_spec = spec_from_file_location(
    "zitadel_seed", Path(__file__).parents[3] / "docker" / "zitadel" / "seed.py"
)
_seed = module_from_spec(_spec)
_spec.loader.exec_module(_seed)
SeedError, ZitadelSeeder, require_local = (
    _seed.SeedError,
    _seed.ZitadelSeeder,
    _seed.require_local,
)


def seeder_with(responses: dict[str, dict], calls: list[str]) -> ZitadelSeeder:
    """A seeder whose Zitadel answers from ``responses`` (method name -> JSON)."""

    def handle(request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[1]
        calls.append(method)
        return httpx.Response(200, text=json.dumps(responses[method]))

    transport = httpx.MockTransport(handle)
    return ZitadelSeeder(httpx.Client(transport=transport, base_url="http://zitadel:8080"))


@pytest.mark.parametrize("url", ["https://albot.zitadel.cloud", "http://localhost.evil.com"])
def test_refuses_a_zitadel_that_is_not_local(url):
    require_local("http://zitadel:8080", "http://localhost:8080")

    with pytest.raises(SeedError):
        require_local("http://zitadel:8080", url)


def test_existing_user_is_left_alone():
    calls = []
    seeder = seeder_with({"ListUsers": {"result": [{"userId": "u1"}]}}, calls)

    assert seeder.ensure_user("org", "user", "a-new-password") == "u1"
    assert calls == ["ListUsers"]


def test_missing_user_is_created():
    calls = []
    seeder = seeder_with({"ListUsers": {}, "CreateUser": {"id": "u2"}}, calls)

    assert seeder.ensure_user("org", "user", "password") == "u2"
    assert calls == ["ListUsers", "CreateUser"]


def test_only_missing_roles_are_added():
    calls = []
    existing = {"projectRoles": [{"key": "user"}]}
    seeder = seeder_with({"ListProjectRoles": existing, "AddProjectRole": {}}, calls)

    seeder.ensure_roles("p1")

    assert calls == ["ListProjectRoles", "AddProjectRole"]


def test_existing_assignment_without_the_role_is_reported_but_not_changed(capsys):
    calls = []
    user = {"preferredLoginName": "admin"}
    existing = {"authorizations": [{"user": user, "roles": [{"key": "user"}]}]}
    seeder = seeder_with({"ListAuthorizations": existing}, calls)

    seeder.ensure_role_assignment("org", "p1", "u1", "admin")

    assert calls == ["ListAuthorizations"]
    assert "user admin exists without the role admin" in capsys.readouterr().out
