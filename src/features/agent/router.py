from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException
from adapters.llm.llm_adapter import LLMAdapter
from features.agent.internal.context_dossier import ContextDossier
from features.agent.dtos import (
    JobEventResponse, JobResponse, JobResultResponse, RecommendationResponse, RunRequest,
)
from features.agent.internal.fsm import Step
from features.agent.internal.gateways import ContextToolBox, FakeDataset, RealLLM
from features.agent.internal.orchestrator import Orchestrator
from features.agent.internal.repository import AgentRepository
from features.agent.internal.session_setup import ensure_session
from features.agent.steps.collect import CollectStep
from features.agent.steps.plan import PlanStep
from features.agent.steps.rank import RankStep
from features.agent.steps.validate import ValidateStep
from features.auth.dependencies import CurrentUser, get_current_user
from features.catalog.dtos import ProductResponse
from features.agent.models import JobStatus

router = APIRouter(prefix="/agent", tags=["agent"])
llm_adapter = LLMAdapter()
real_llm = RealLLM(llm_adapter)
repository = AgentRepository()


@router.post("/run-demo")
async def run_demo(body: RunRequest, user: CurrentUser = Depends(get_current_user)):
    session_id = await ensure_session(user.sub, user.email)
    job_id = await repository.create_job(session_id)
    context_dossier = ContextDossier(job_id=job_id, session_id=session_id,
                                     user_query=body.query)
    context_tool_box = ContextToolBox(llm=real_llm, dataset=FakeDataset())
    steps = [PlanStep(), CollectStep(), ValidateStep(), RankStep()]
    final = await Orchestrator(steps, context_tool_box, repository).run(context_dossier)
    return {
        "job_id": job_id,
        "final_step": final,
        "recommendations": (context_dossier.get(Step.RANK) or {}).get("recommendations", []),
        "events": context_dossier.events,
    }


@router.get("/jobs/{job_id}", response_model=JobResponse)
async def get_job(job_id: UUID, user: CurrentUser = Depends(get_current_user)):
    job = await repository.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


@router.get("/jobs/{job_id}/events", response_model=list[JobEventResponse])
async def get_job_events(job_id: UUID, user: CurrentUser = Depends(get_current_user)):
    return await repository.public_events(job_id)

@router.post("/jobs/{job_id}/resume")
async def resume_job(job_id: UUID, user: CurrentUser = Depends(get_current_user)):
    """Çöken ya da hata veren job'ı DB'deki kayıttan kurup kaldığı adımdan devam ettirir."""
    dossier = await repository.load_dossier(job_id)
    if dossier is None:
        raise HTTPException(status_code=404, detail="Job not found")
    job = await repository.get_job(job_id)
    if job.status == JobStatus.COMPLETED:             # bitmiş job'ı tekrar çalıştırma
        raise HTTPException(status_code=409, detail="Job already completed")
    context_tool_box = ContextToolBox(llm=real_llm, dataset=FakeDataset())
    steps = [PlanStep(), CollectStep(), ValidateStep(), RankStep()]
    final = await Orchestrator(steps, context_tool_box, repository).run(dossier)
    return {"job_id": job_id, "resumed_from": dossier.events[0]["seq"], "final_step": final}

# YENİ: job'ın sonucu. Öneriler artık DB'den, gerçek ürün UUID'leriyle gelir
@router.get("/jobs/{job_id}/result", response_model=JobResultResponse)
async def get_job_result(job_id: UUID, user: CurrentUser = Depends(get_current_user)):
    job = await repository.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    rows = await repository.get_recommendations(job_id)
    recs = [
        RecommendationResponse(
            rank=rec.rank, score=rec.score, reason=rec.reason,
            product=ProductResponse.model_validate(product),
        )
        for rec, product in rows
    ]
    return JobResultResponse(**JobResponse.model_validate(job).model_dump(), recommendations=recs)

