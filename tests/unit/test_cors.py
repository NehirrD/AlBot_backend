from uuid import uuid4

from fastapi.testclient import TestClient

from features.agent.registration import get_agent_facade
from features.auth.dependencies import CurrentUser, get_current_user
from main import app

FRONTEND = "http://localhost:5173"
client = TestClient(app)


def preflight(origin: str):
    return client.options(
        "/agent/runs",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type,last-event-id",
        },
    )


def test_preflight_from_the_frontend_is_allowed():
    response = preflight(FRONTEND)

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == FRONTEND


def test_preflight_from_another_origin_is_refused():
    response = preflight("http://evil.test")

    assert response.status_code == 400
    assert "access-control-allow-origin" not in response.headers


def test_unauthorized_response_carries_the_cors_header():
    # Without the header the browser hides the 401 and the frontend cannot react to it.
    response = client.get("/me", headers={"Origin": FRONTEND})

    assert response.status_code == 401
    assert response.headers["access-control-allow-origin"] == FRONTEND


def test_sse_response_carries_the_cors_header():
    class FakeFacade:
        async def open_run_events(self, run_id, user_sub, last_event_id):
            async def events():
                yield None

            return events()

    app.dependency_overrides[get_agent_facade] = FakeFacade
    app.dependency_overrides[get_current_user] = lambda: CurrentUser("sub", None, {"user"})
    try:
        response = client.get(f"/agent/runs/{uuid4()}/events", headers={"Origin": FRONTEND})
    finally:
        app.dependency_overrides.clear()

    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["access-control-allow-origin"] == FRONTEND
    assert response.text == ": ping\n\n"
