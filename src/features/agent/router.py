"""HTTP endpoints of the agent feature. Thin: every endpoint only calls AgentFacade."""
from uuid import UUID

from fastapi import APIRouter, Depends

from features.agent.dtos import JobEventResponse, JobResponse, JobResultResponse, RunRequest
from features.agent.facade import AgentFacade
from features.agent.registration import get_agent_facade
from features.auth.dependencies import CurrentUser, get_current_user

router = APIRouter(prefix="/agent", tags=["agent"])


@router.post("/run-demo")
async def run_demo(body: RunRequest, user: CurrentUser = Depends(get_current_user),
                   facade: AgentFacade = Depends(get_agent_facade)):
    return await facade.run_demo(body.query, user.sub, user.email)


@router.get("/jobs/{job_id}", response_model=JobResponse)
async def get_job(job_id: UUID, user: CurrentUser = Depends(get_current_user),
                  facade: AgentFacade = Depends(get_agent_facade)):
    return await facade.get_job(job_id)


@router.get("/jobs/{job_id}/events", response_model=list[JobEventResponse])
async def get_job_events(job_id: UUID, user: CurrentUser = Depends(get_current_user),
                         facade: AgentFacade = Depends(get_agent_facade)):
    return await facade.get_job_events(job_id)


@router.post("/jobs/{job_id}/resume")
async def resume_job(job_id: UUID, user: CurrentUser = Depends(get_current_user),
                     facade: AgentFacade = Depends(get_agent_facade)):
    """Rebuilds a crashed or failed job from the database and continues from its last step."""
    return await facade.resume_job(job_id)


@router.get("/jobs/{job_id}/result", response_model=JobResultResponse)
async def get_job_result(job_id: UUID, user: CurrentUser = Depends(get_current_user),
                         facade: AgentFacade = Depends(get_agent_facade)):
    return await facade.get_job_result(job_id)
