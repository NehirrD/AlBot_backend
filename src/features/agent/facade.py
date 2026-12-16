"""AgentFacade: the single entry point into the agent feature.

The router and the queue worker call only this class. It knows nothing about
HTTP or RabbitMQ acks: it raises errors from ``core/exceptions.py``; ``main.py``
turns them into status codes and ``workers/agent_worker.py`` turns them into
ack / reject decisions. Build it with ``registration.build_agent_facade()``.
"""

from collections.abc import AsyncIterator, Awaitable, Callable
from typing import TYPE_CHECKING
from uuid import UUID

from core.exceptions import ConflictError, NotFoundError, ValidationError
from features.agent.dtos import RecommendationResponse, RunResponse, RunResultResponse
from features.agent.internal.context_dossier import ContextDossier
from features.agent.internal.fsm import Step
from features.agent.internal.orchestrator import Orchestrator
from features.agent.internal.progress import replay_then_live, to_public_event
from features.agent.internal.repository import AgentRepository
from features.agent.internal.session_setup import ensure_session
from features.agent.models import AgentRun, ContextLog, RunStatus
from features.agent.pipelines.base import GuardPayload
from features.agent.pipelines.egress import EgressPipeline
from features.agent.pipelines.ingress import IngressPipeline
from features.catalog.dtos import ProductResponse

if TYPE_CHECKING:
    from core.rabbitmq import RunPublisher
    from features.auth.dependencies import CurrentUser

# How long a worker's claim on a run is valid. The worker renews it after every
# finished step, so it only has to cover the longest single step. If the worker
# dies, another worker may take the run over after this time.
LEASE_SECONDS = 5 * 60

# A run in one of these states will not write any more events.
FINISHED_STATUSES = {RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CANCELLED}

# (sub, email, session_id) -> session id. A parameter so tests can pass a fake.
SessionSetup = Callable[[str, str | None, UUID | None], Awaitable[UUID]]


class AgentFacade:
    def __init__(
        self,
        repository: AgentRepository,
        orchestrator: Orchestrator,
        ingress: IngressPipeline,
        egress: EgressPipeline,
        publisher: "RunPublisher | None" = None,
        session_setup: SessionSetup = ensure_session,
        progress_bus=None,
    ):
        self.repository = repository
        self.orchestrator = orchestrator
        self.ingress = ingress
        # The worker runs it on every progress message and the final result
        # (the orchestrator's RunOutput holds the same pipeline object).
        self.egress = egress
        # Only the API process publishes. The worker's facade may leave it as None.
        self.publisher = publisher
        self.session_setup = session_setup
        # Redis pub/sub (RedisProgressBus) used by the SSE endpoint to follow a run live.
        self.progress_bus = progress_bus

    async def _check_message(self, message: str, user_sub: str) -> str:
        """Runs the ingress pipeline.

        Returns the (maybe cleaned) text or raises ValidationError (422).
        """
        checked = await self.ingress.run(
            GuardPayload(text=message, metadata={"user_sub": user_sub})
        )
        if not checked.passed:
            raise ValidationError(checked.reason)
        return checked.payload.text

    async def start_run(
        self, user: "CurrentUser", message: str, session_id: UUID | None = None
    ) -> dict:
        """Checks the message, stores a queued run and publishes its id. Does not wait for the run.

        Order matters: ingress first, so a blocked message creates nothing and
        publishes nothing.
        """
        text = await self._check_message(message, user.sub)
        session_id = await self.session_setup(user.sub, user.email, session_id)
        run_id = await self.repository.create_queued_run(session_id, text)
        try:
            await self.publisher.publish(run_id)
        except Exception as e:
            # The row exists but no worker will ever see it. Mark it failed so it
            # does not look "queued" forever, then let the API return 500.
            # (A transactional outbox would close this gap fully; not needed yet.)
            await self.repository.fail_run(run_id, f"could not queue run: {e}")
            raise
        return {"run_id": run_id, "session_id": session_id, "status": RunStatus.QUEUED.value}

    async def execute_run(self, run_id: UUID, worker_id: str) -> Step | None:
        """Claims a queued run and runs it to the end. Called by the queue worker.

        Returns the final step, or None when the run was not claimed (another
        worker holds a valid lease, or the run already finished). Raises
        NotFoundError when the run does not exist; that error is permanent.
        Any other exception is treated as transient by the worker; before it
        propagates, our lease is released so a redelivery can claim the run.
        """
        claimed = await self.repository.claim_run(run_id, worker_id, LEASE_SECONDS)
        if not claimed:
            if await self.repository.get_run(run_id) is None:
                raise NotFoundError(f"Run {run_id} not found")
            return None
        try:
            _, final = await self._run_from_database(
                run_id,
                after_step=lambda: self.repository.renew_lease(run_id, worker_id, LEASE_SECONDS),
            )
            return final
        except Exception:
            await self.repository.release_claim(run_id, worker_id)
            raise

    async def mark_run_failed(self, run_id: UUID, reason: str) -> bool:
        """Marks a run failed unless it already finished. True = the run was changed."""
        return await self.repository.fail_run(run_id, reason)

    async def _run_from_database(
        self, run_id: UUID, after_step=None
    ) -> tuple[ContextDossier, Step | None]:
        """Rebuilds the run from the journal and continues it. Shared by the worker and HTTP resume.
        ``after_step`` is called after every finished step (the worker uses it to renew its lease).
        Returns the dossier (for callers that report on it) and the final step
        (None when the lease was lost and another worker owns the run now).
        """
        dossier = await self.repository.load_dossier(run_id)
        if dossier is None:
            raise NotFoundError(f"Run {run_id} not found")
        return dossier, await self.orchestrator.run(dossier, after_step=after_step)

    async def run_demo(self, query: str, user_sub: str, user_email: str | None) -> dict:
        """Checks the message, creates a job and runs it to the end in this request."""
        text = await self._check_message(query, user_sub)

        session_id = await self.session_setup(user_sub, user_email, None)
        run_id = await self.repository.create_run(session_id)
        dossier = ContextDossier(run_id=run_id, session_id=session_id, user_query=text)
        final = await self.orchestrator.run(dossier)
        return {
            "run_id": run_id,
            "final_step": final,
            "recommendations": dossier.state.recommendations,
            "events": dossier.events,
        }

    async def _get_owned_run(self, run_id: UUID, user_sub: str) -> AgentRun:
        """Returns the job if it belongs to the user, else NotFoundError (404, never 403).

        Not found and not yours look the same, so run ids cannot be probed.
        """
        if not await self.repository.run_belongs_to(run_id, user_sub):
            raise NotFoundError("Run not found")
        job = await self.repository.get_run(run_id)
        if job is None:  # deleted between the two queries
            raise NotFoundError("Run not found")
        return job

    async def get_run(self, run_id: UUID, user_sub: str) -> AgentRun:
        return await self._get_owned_run(run_id, user_sub)

    async def get_run_events(self, run_id: UUID, user_sub: str) -> list[ContextLog]:
        await self._get_owned_run(run_id, user_sub)
        return await self.repository.public_events(run_id)

    async def open_run_events(
        self, run_id: UUID, user_sub: str, last_seq: int = 0
    ) -> AsyncIterator[dict | None]:
        """Checks that the run belongs to the user, then returns its event stream.

        The ownership check runs here, before the HTTP response starts, so the
        client gets a normal 404 (never 403: run ids cannot be probed).
        The returned iterator yields public events (see ``internal/progress.py``)
        and ``None`` when idle (the router turns that into a ping).
        """
        if not await self.repository.run_belongs_to(run_id, user_sub):
            raise NotFoundError("Run not found")
        return self._run_events(run_id, last_seq)

    async def _run_events(self, run_id: UUID, last_seq: int) -> AsyncIterator[dict | None]:
        # 1. Subscribe first: from now on no live event can be missed.
        async with self.progress_bus.subscribe(run_id) as live:
            # 2. Read the status BEFORE the replay. If the run had already ended,
            #    the journal holds every event, so we can stop after the replay.
            job = await self.repository.get_run(run_id)
            finished = job is not None and job.status in FINISHED_STATUSES
            # 3. Replay the journal after the client's last seq.
            rows = await self.repository.events_after(run_id, last_seq)
            replay = [e for e in (to_public_event(r, run_id) for r in rows) if e is not None]
            # 4. Replay, then live events; duplicates are dropped by seq.
            async for event in replay_then_live(replay, live, last_seq, finished):
                yield event

    async def resume_run(self, run_id: UUID, user_sub: str) -> dict:
        """Rebuilds a crashed or failed job from the database and continues from its last step.

        Owner only. The ownership check comes before the status check, so a
        stranger gets 404 and never learns whether the job is completed.
        Unlike execute_run this does not claim the job: it is a manual tool,
        and it may restart a failed job, which the claim never allows.
        """
        job = await self._get_owned_run(run_id, user_sub)
        if job.status == RunStatus.COMPLETED:  # never run a finished job again
            raise ConflictError("Run already completed")
        dossier = await self.repository.load_dossier(run_id)
        if dossier is None:
            raise NotFoundError("Run not found")
        # The journal no longer ends with the old "failed", so a newly connected SSE stays open.
        # The orchestrator's first save (status=running) writes this event through
        # egress, the database and Redis, and clears the old last_error / finished_at.
        dossier.add(
            "run_resumed",
            "orchestrator",
            dossier.state.current_step,
            public_message="Arama yeniden başlatıldı.",
        )
        final = await self.orchestrator.run(dossier)
        return {"run_id": run_id, "resumed_from": dossier.events[0]["seq"], "final_step": final}

    async def get_run_result(self, run_id: UUID, user_sub: str) -> RunResultResponse:
        """The job plus its recommendations, read from the database with real product ids.

        Owner only.
        """
        job = await self._get_owned_run(run_id, user_sub)
        rows = await self.repository.get_recommendations(run_id)
        recs = [
            RecommendationResponse(
                rank=rec.rank,
                score=rec.score,
                reason=rec.reason,
                product=ProductResponse.model_validate(product),
            )
            for rec, product in rows
        ]
        return RunResultResponse(
            **RunResponse.model_validate(job).model_dump(), recommendations=recs
        )
