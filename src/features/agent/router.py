"""HTTP endpoints of the agent feature. Thin: every endpoint only calls AgentFacade."""

import json
from collections.abc import AsyncIterator
from uuid import UUID

from fastapi import APIRouter, Depends, Header, status
from fastapi.responses import StreamingResponse

from features.agent.dtos import (
    RunEventResponse,
    RunRequest,
    RunResponse,
    RunResultResponse,
    StartRunRequest,
    StartRunResponse,
)
from features.agent.facade import AgentFacade
from features.agent.registration import get_agent_facade
from features.auth.dependencies import CurrentUser, get_current_user

router = APIRouter(prefix="/agent", tags=["agent"])


@router.post("/runs", status_code=status.HTTP_202_ACCEPTED, response_model=StartRunResponse)
async def start_run(
    body: StartRunRequest,
    user: CurrentUser = Depends(get_current_user),
    facade: AgentFacade = Depends(get_agent_facade),
):
    """Queues a run and returns at once (202). A worker runs it in the background."""
    return await facade.start_run(user, body.message, body.session_id)


def parse_last_event_id(value: str | None) -> int:
    """``Last-Event-ID`` is the last seq the client saw.

    Missing or invalid = start from the beginning.
    """
    try:
        return max(int(value), 0) if value else 0
    except ValueError:
        return 0


def format_sse(event: dict | None) -> str:
    """One Server-Sent Events frame. ``None`` (idle) becomes a ping comment that clients ignore."""
    if event is None:
        return ": ping\n\n"
    data = json.dumps(event["data"], ensure_ascii=False)
    return f"id: {event['seq']}\nevent: {event['event']}\ndata: {data}\n\n"


async def _sse_frames(events: AsyncIterator[dict | None]) -> AsyncIterator[str]:
    async for event in events:
        yield format_sse(event)


@router.get("/runs/{run_id}/events")
async def stream_run_events(
    run_id: UUID,
    last_event_id: str | None = Header(default=None),
    user: CurrentUser = Depends(get_current_user),
    facade: AgentFacade = Depends(get_agent_facade),
):
    """Live progress of one run (SSE). Owner only, 404 otherwise.

    See docs/api-contract.md, section 5.

    Needs the normal Bearer header, so browsers must use a fetch-based SSE client
    (the built-in EventSource cannot send headers).
    """
    events = await facade.open_run_events(run_id, user.sub, parse_last_event_id(last_event_id))
    return StreamingResponse(
        _sse_frames(events),
        media_type="text/event-stream",
        # no-cache: never store the stream; X-Accel-Buffering: tell an nginx proxy not to buffer it.
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/run-demo")
async def run_demo(
    body: RunRequest,
    user: CurrentUser = Depends(get_current_user),
    facade: AgentFacade = Depends(get_agent_facade),
):
    return await facade.run_demo(body.query, user.sub, user.email)


@router.get("/runs/{run_id}", response_model=RunResponse)
async def get_run(
    run_id: UUID,
    user: CurrentUser = Depends(get_current_user),
    facade: AgentFacade = Depends(get_agent_facade),
):
    return await facade.get_run(run_id, user.sub)


@router.get("/runs/{run_id}/history", response_model=list[RunEventResponse])
async def get_run_events(
    run_id: UUID,
    user: CurrentUser = Depends(get_current_user),
    facade: AgentFacade = Depends(get_agent_facade),
):
    return await facade.get_run_events(run_id, user.sub)


@router.post(
    "/runs/{run_id}/resume",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=StartRunResponse,
)
async def resume_run(
    run_id: UUID,
    user: CurrentUser = Depends(get_current_user),
    facade: AgentFacade = Depends(get_agent_facade),
):
    """Queues a failed run again and returns at once (202).

    A worker continues it from its last step.

    Owner only. 409 if the run is queued, running or completed.
    """
    return await facade.resume_run(run_id, user.sub)


@router.get("/runs/{run_id}/result", response_model=RunResultResponse)
async def get_run_result(
    run_id: UUID,
    user: CurrentUser = Depends(get_current_user),
    facade: AgentFacade = Depends(get_agent_facade),
):
    return await facade.get_run_result(run_id, user.sub)
