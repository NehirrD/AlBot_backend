"""AgentFacade: the single entry point into the agent feature.

The router (and later the queue worker) call only this class. It knows nothing
about HTTP: it raises errors from ``core/exceptions.py`` and ``main.py`` turns
them into status codes. Build it with ``registration.build_agent_facade()``.
"""
from uuid import UUID

from core.exceptions import ConflictError, NotFoundError, ValidationError
from features.agent.dtos import JobResponse, JobResultResponse, RecommendationResponse
from features.agent.internal.context_dossier import ContextDossier
from features.agent.internal.fsm import Step
from features.agent.internal.orchestrator import Orchestrator
from features.agent.internal.repository import AgentRepository
from features.agent.internal.session_setup import ensure_session
from features.agent.models import ContextLog, JobStatus, SearchJob
from features.agent.pipelines.base import GuardPayload
from features.agent.pipelines.egress import EgressPipeline
from features.agent.pipelines.ingress import IngressPipeline
from features.catalog.dtos import ProductResponse


class AgentFacade:
    def __init__(self, repository: AgentRepository, orchestrator: Orchestrator,
                 ingress: IngressPipeline, egress: EgressPipeline):
        self.repository = repository
        self.orchestrator = orchestrator
        self.ingress = ingress
        # Not wired yet: the SSE work will pass progress messages and the final result through it.
        self.egress = egress

    async def start_run(self, query: str, user_sub: str, user_email: str | None) -> UUID:
        """Creates a job and publishes its id to RabbitMQ so a worker runs it.

        Not implemented yet: the next step adds the queue. Until then use run_demo.
        """
        raise NotImplementedError("start_run will publish the job to RabbitMQ in the next step")

    async def run_demo(self, query: str, user_sub: str, user_email: str | None) -> dict:
        """Checks the message, creates a job and runs it to the end in this request."""
        checked = await self.ingress.run(GuardPayload(text=query, metadata={"user_sub": user_sub}))
        if not checked.passed:
            raise ValidationError(checked.reason)

        session_id = await ensure_session(user_sub, user_email)
        job_id = await self.repository.create_job(session_id)
        dossier = ContextDossier(job_id=job_id, session_id=session_id, user_query=checked.payload.text)
        final = await self.orchestrator.run(dossier)
        return {
            "job_id": job_id,
            "final_step": final,
            "recommendations": (dossier.get(Step.RANK) or {}).get("recommendations", []),
            "events": dossier.events,
        }

    async def get_job(self, job_id: UUID) -> SearchJob:
        job = await self.repository.get_job(job_id)
        if job is None:
            raise NotFoundError("Job not found")
        return job

    async def get_job_events(self, job_id: UUID) -> list[ContextLog]:
        return await self.repository.public_events(job_id)

    async def resume_job(self, job_id: UUID) -> dict:
        """Rebuilds a crashed or failed job from the database and continues from its last step."""
        dossier = await self.repository.load_dossier(job_id)
        if dossier is None:
            raise NotFoundError("Job not found")
        job = await self.repository.get_job(job_id)
        if job.status == JobStatus.COMPLETED:  # never run a finished job again
            raise ConflictError("Job already completed")
        final = await self.orchestrator.run(dossier)
        return {"job_id": job_id, "resumed_from": dossier.events[0]["seq"], "final_step": final}

    async def get_job_result(self, job_id: UUID) -> JobResultResponse:
        """The job plus its recommendations, read from the database with real product ids."""
        job = await self.get_job(job_id)
        rows = await self.repository.get_recommendations(job_id)
        recs = [
            RecommendationResponse(
                rank=rec.rank, score=rec.score, reason=rec.reason,
                product=ProductResponse.model_validate(product),
            )
            for rec, product in rows
        ]
        return JobResultResponse(**JobResponse.model_validate(job).model_dump(), recommendations=recs)
