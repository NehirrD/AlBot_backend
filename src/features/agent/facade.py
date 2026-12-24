"""AgentFacade: the single entry point into the agent feature.

The router and the queue worker call only this class. It knows nothing about
HTTP or RabbitMQ acks: it raises errors from ``core/exceptions.py``; ``main.py``
turns them into status codes and ``workers/agent_worker.py`` turns them into
ack / reject decisions. Build it with ``registration.build_agent_facade()``.
"""

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from time import monotonic
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from core.exceptions import ConflictError, NotFoundError, ValidationError
from features.agent.dtos import RecommendationResponse, RunResponse, RunResultResponse
from features.agent.internal.context_dossier import ContextDossier
from features.agent.internal.fsm import Step
from features.agent.internal.orchestrator import Orchestrator
from features.agent.internal.progress import replay_then_live, to_public_event
from features.agent.internal.repository import AgentRepository, ClaimLostError
from features.agent.internal.run_output import RunOutput
from features.agent.internal.session_setup import ensure_session
from features.agent.models import AgentRun, ContextLog, RunStatus
from features.agent.pipelines.base import GuardPayload
from features.agent.pipelines.egress import EgressPipeline
from features.agent.pipelines.ingress import IngressPipeline
from features.catalog.dtos import ProductResponse

if TYPE_CHECKING:
    from core.rabbitmq import RunPublisher
    from features.auth.dependencies import CurrentUser

logger = logging.getLogger(__name__)

# How long a worker's claim on a run is valid. The worker renews it every
# HEARTBEAT_SECONDS while it works, however long a step takes. If the worker dies,
# the sweep gives the run to another worker after this time.
LEASE_SECONDS = 90
HEARTBEAT_SECONDS = 20
# How long a published run may wait for a worker before the sweep publishes it again.
# Long, because a busy queue is normal and every extra message is a duplicate.
QUEUE_SECONDS = 5 * 60
# A run that was claimed this often without finishing is marked failed.
MAX_ATTEMPTS = 3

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
        # Publishes the events the facade writes itself (failed, resumed).
        self.output = RunOutput(egress, progress_bus)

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
        run_id = await self.repository.create_queued_run(session_id, text, QUEUE_SECONDS)
        await self._publish(run_id)
        return {"run_id": run_id, "session_id": session_id, "status": RunStatus.QUEUED.value}

    async def _publish(self, run_id: UUID) -> None:
        """Publishes a queued run. If RabbitMQ is down the run stays queued for the sweep."""
        try:
            await self.publisher.publish(run_id)
        except Exception:
            logger.exception("run=%s could not be published, the sweep will do it", run_id)
            await self.repository.release_claim(run_id, None)

    async def execute_run(self, run_id: UUID, worker_id: str) -> Step | None:
        """Claims a queued run and runs it to the end. Called by the queue worker.

        Returns the final step, or None when this worker does not own the run (another
        worker holds a valid lease or took the run over, or the run already finished).
        Raises NotFoundError when the run does not exist; that error is permanent.
        Any other exception is transient; our lease is released before it propagates,
        so the sweep publishes the run again.
        """
        # Unique per attempt: the same worker may lose a run and claim it again later.
        claim_id = f"{worker_id}:{uuid4()}"
        attempt = await self.repository.claim_run(run_id, claim_id, LEASE_SECONDS)
        if attempt is None:
            if await self.repository.get_run(run_id) is None:
                raise NotFoundError(f"Run {run_id} not found")
            return None
        if attempt > MAX_ATTEMPTS:
            await self.mark_run_failed(run_id, f"gave up after {MAX_ATTEMPTS} attempts")
            return Step.FAILED
        try:
            return await self._run_with_heartbeat(run_id, claim_id)
        except ClaimLostError:
            logger.warning("run=%s claim lost, stopping", run_id)
            return None
        except (Exception, asyncio.CancelledError):  # cancelled = the worker is shutting down
            await self.repository.release_claim(run_id, claim_id)
            raise

    async def _run_with_heartbeat(self, run_id: UUID, claim_id: str) -> Step:
        """Runs the run while a second task renews the lease; stops it if the lease is lost."""
        run = asyncio.create_task(self._run_from_database(run_id, claim_id))
        heartbeat = asyncio.create_task(self._keep_lease(run_id, claim_id))
        try:
            await asyncio.wait({run, heartbeat}, return_when=asyncio.FIRST_COMPLETED)
            if not run.done():
                raise ClaimLostError(f"run {run_id} lost its lease")
            return run.result()
        finally:
            run.cancel()
            heartbeat.cancel()
            await asyncio.gather(run, heartbeat, return_exceptions=True)

    async def _keep_lease(self, run_id: UUID, claim_id: str) -> None:
        """Renews the lease until it is lost, then returns.

        A failed renewal (short database problem) is only logged while the lease is still valid.
        """
        valid_until = monotonic() + LEASE_SECONDS
        while True:
            await asyncio.sleep(HEARTBEAT_SECONDS)
            started = monotonic()
            try:
                async with asyncio.timeout(HEARTBEAT_SECONDS):
                    renewed = await self.repository.renew_lease(run_id, claim_id, LEASE_SECONDS)
            except Exception as e:
                logger.warning("run=%s lease renewal failed: %r", run_id, e)
                if monotonic() >= valid_until:
                    return
                continue
            if not renewed:
                return
            valid_until = started + LEASE_SECONDS

    async def requeue_lost_runs(self) -> None:
        """One sweep pass: publishes again every run whose lease ran out (see architecture.md)."""
        run_ids = await self.repository.requeue_lost_runs(QUEUE_SECONDS, self.publisher.publish)
        if run_ids:
            logger.warning("sweep: published lost runs again: %s", ", ".join(map(str, run_ids)))

    async def mark_run_failed(self, run_id: UUID, reason: str) -> bool:
        """Marks a run failed unless it already finished, and tells its SSE clients.

        True = the run was changed.
        """
        event = await self.repository.fail_run(run_id, reason)
        if event is None:
            return False
        await self.output.publish(run_id, [event])
        return True

    async def _run_from_database(self, run_id: UUID, claim_id: str) -> Step:
        """Rebuilds the run from the database and continues it from its last checkpoint."""
        dossier = await self.repository.load_dossier(run_id)
        if dossier is None:
            raise NotFoundError(f"Run {run_id} not found")
        dossier.claim_id = claim_id
        return await self.orchestrator.run(dossier)

    async def run_demo(self, query: str, user_sub: str, user_email: str | None) -> dict:
        """Checks the message, creates a job and runs it to the end in this request."""
        text = await self._check_message(query, user_sub)

        session_id = await self.session_setup(user_sub, user_email, None)
        run_id = await self.repository.create_run(session_id)
        dossier = ContextDossier(run_id=run_id, session_id=session_id, user_query=text)
        try:
            final = await self.orchestrator.run(dossier)
        except Exception as e:
            # No worker and no sweep look after a demo run, so it must not stay "running".
            await self.mark_run_failed(run_id, str(e))
            raise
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
            seen = rows[-1]["seq"] if rows else last_seq
            live = self._live_or_journal(run_id, live, seen)
            async for event in replay_then_live(replay, live, last_seq, finished):
                yield event

    async def _live_or_journal(
        self, run_id: UUID, live: AsyncIterator[dict | None], seen: int
    ) -> AsyncIterator[dict | None]:
        """The live events, plus a look into the journal whenever Redis is quiet.

        A worker can die between saving an event and publishing it. Without this look the
        client would never hear about that event and get pings forever.
        """
        async for event in live:
            yield event
            if event is None:
                for row in await self.repository.events_after(run_id, seen):
                    seen = row["seq"]
                    if missed := to_public_event(row, run_id):
                        yield missed

    async def resume_run(self, run_id: UUID, user_sub: str) -> dict:
        """Puts a failed run back in the queue; a worker continues it from its last step.

        Owner only. The ownership check comes before the status check, so a
        stranger gets 404 and never learns whether the job is completed.
        """
        job = await self._get_owned_run(run_id, user_sub)
        event = await self.repository.requeue_stopped_run(
            run_id, "Arama yeniden başlatıldı.", QUEUE_SECONDS
        )
        if event is None:
            raise ConflictError("Run is already queued, running or completed")
        await self.output.publish(run_id, [event])
        await self._publish(run_id)
        return {"run_id": run_id, "session_id": job.session_id, "status": RunStatus.QUEUED.value}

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
