# The only place that talks to the database.
# The orchestrator and router write no SQL; they call this class.
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

from sqlalchemy import Update, and_, delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert

from core.database import SessionLocal
from core.exceptions import ConflictError
from features.agent.internal.context_dossier import ContextDossier
from features.agent.internal.progress import DEFAULT_FAILED_REASON, RUN_FAILED, RUN_RESUMED
from features.agent.internal.run_state import RunState
from features.agent.models import AgentRun, ContextLog, Recommendation, RunStatus
from features.auth.models import User
from features.catalog.models import Product
from features.chat.domain import trim_history
from features.chat.models import ChatSession, MessageRole
from features.chat.repository import add_message, history_before, lock_session

# Statuses of a run that still has work to do.
ACTIVE_STATUSES = (RunStatus.QUEUED, RunStatus.RUNNING)
# Shown to the user (409).
CHAT_BUSY = "Bu sohbette devam eden bir arama var. Lütfen bitmesini bekle."


class CheckpointError(Exception):
    """A checkpoint could not be saved. Says nothing about the step itself."""


class ClaimLostError(CheckpointError):
    """This worker no longer owns the run, so it must not write anything."""


class AgentRepository:
    async def create_run(self, session_id: UUID) -> UUID:
        async with SessionLocal() as db:
            # Runs inside the request: never queued, and no lease, so the sweep ignores it.
            job = AgentRun(session_id=session_id, status=RunStatus.RUNNING)
            db.add(job)
            await db.flush()
            run_id = job.id
            await db.commit()
            return run_id

    async def create_queued_run(
        self, session_id: UUID, user_message: str, queue_seconds: int
    ) -> UUID:
        """Saves the user's chat message, a ``queued`` run and its first journal row together.

        The worker rebuilds the run from the database (``load_dossier``), and
        ``load_dossier`` reads the user's query from the ``user_message`` event.
        So that event must exist before the run id is published.
        If no worker claims the run within ``queue_seconds``, the sweep publishes it again.
        Raises ConflictError if the chat already has an active run.
        """
        async with SessionLocal() as db, db.begin():
            chat = await self._lock_idle_session(db, session_id)
            job = AgentRun(
                session_id=session_id,
                status=RunStatus.QUEUED,
                lease_until=func.now() + timedelta(seconds=queue_seconds),
            )
            db.add(job)
            await db.flush()  # sends the INSERT so job.id is known
            job.trigger_message_id = await add_message(
                db, chat, MessageRole.USER, user_message, job.id
            )
            db.add(
                ContextLog(
                    session_id=session_id,
                    run_id=job.id,
                    seq=1,
                    kind="user_message",
                    actor="user",
                    step=None,
                    replan_round=1,
                    summary=user_message,
                    public_message=None,
                    data={},
                )
            )
            return job.id

    @staticmethod
    async def _lock_idle_session(db, session_id: UUID) -> ChatSession:
        """Locks the session, or raises ConflictError if one of its runs is active.

        A run only becomes active under this lock, so a chat never has two active runs.
        """
        chat = await lock_session(db, session_id)
        active = await db.scalar(
            select(AgentRun.id)
            .where(AgentRun.session_id == session_id, AgentRun.status.in_(ACTIVE_STATUSES))
            .limit(1)
        )
        if active is not None:
            raise ConflictError(CHAT_BUSY)
        return chat

    @staticmethod
    def claim_statement(run_id: UUID, claim_id: str, lease_seconds: int) -> Update:
        """The atomic claim as a SQLAlchemy statement (separate so tests can inspect it).

        Renders as::

            UPDATE agent_runs
            SET status='running', claimed_by=:claim_id, lease_until=now() + :lease,
                attempt_count = attempt_count + 1
            WHERE id = :run_id
              AND (status = 'queued' OR (status = 'running' AND lease_until < now()))
            RETURNING attempt_count

        A job can be claimed when nobody has started it yet (``queued``), or when
        the worker that started it stopped renewing its lease (it crashed).
        A completed, failed or cancelled job never matches.
        """
        return (
            update(AgentRun)
            .where(
                AgentRun.id == run_id,
                or_(
                    AgentRun.status == RunStatus.QUEUED,
                    and_(AgentRun.status == RunStatus.RUNNING, AgentRun.lease_until < func.now()),
                ),
            )
            .values(
                status=RunStatus.RUNNING,
                claimed_by=claim_id,
                lease_until=func.now() + timedelta(seconds=lease_seconds),
                attempt_count=AgentRun.attempt_count + 1,
            )
            .returning(AgentRun.attempt_count)
            # Nothing is loaded in this session, so there is nothing for the ORM to sync.
            .execution_options(synchronize_session=False)
        )

    async def claim_run(self, run_id: UUID, claim_id: str, lease_seconds: int) -> int | None:
        """Atomically claims a job for one attempt. Returns the attempt number, None = not claimed.

        One UPDATE ... RETURNING is atomic in PostgreSQL: if two workers race for
        the same job, the row lock makes the second UPDATE re-check the WHERE
        clause after the first commits, and it then matches nothing.
        """
        async with SessionLocal() as db:
            result = await db.execute(self.claim_statement(run_id, claim_id, lease_seconds))
            attempt = result.scalar_one_or_none()
            await db.commit()
            return attempt

    @staticmethod
    def renew_statement(run_id: UUID, claim_id: str, lease_seconds: int) -> Update:
        # No status check: the heartbeat may tick just after the run finished, and that must
        # not look like a lost claim. Whoever takes a run away changes claimed_by.
        return (
            update(AgentRun)
            .where(AgentRun.id == run_id, AgentRun.claimed_by == claim_id)
            .values(lease_until=func.now() + timedelta(seconds=lease_seconds))
            .returning(AgentRun.id)
            .execution_options(synchronize_session=False)
        )

    async def renew_lease(self, run_id: UUID, claim_id: str, lease_seconds: int) -> bool:
        """Extends the lease to lease_seconds from now. False = the claim was lost."""
        async with SessionLocal() as db:
            result = await db.execute(self.renew_statement(run_id, claim_id, lease_seconds))
            renewed = result.scalar_one_or_none() is not None
            await db.commit()
            return renewed

    async def release_claim(self, run_id: UUID, claim_id: str | None) -> None:
        """Ends the lease now, so the next sweep pass publishes the run again.

        ``claim_id`` None releases a queued run nobody has claimed (its publish failed).
        """
        async with SessionLocal() as db:
            await db.execute(
                update(AgentRun)
                .where(
                    AgentRun.id == run_id,
                    AgentRun.claimed_by == claim_id,
                    AgentRun.status.in_(ACTIVE_STATUSES),
                )
                .values(lease_until=func.now())
                .execution_options(synchronize_session=False)
            )
            await db.commit()

    @staticmethod
    def sweep_statement(queue_seconds: int, limit: int = 100) -> Update:
        """Puts lost runs back to ``queued``, with ``queue_seconds`` to be claimed.

        Lost = the lease ran out: the worker of a running run died, or the message of a
        queued run never arrived. A NULL lease (run-demo) never matches.
        SKIP LOCKED: workers sweeping at the same moment take different runs.
        """
        lost = (
            select(AgentRun.id)
            .where(AgentRun.status.in_(ACTIVE_STATUSES), AgentRun.lease_until < func.now())
            .order_by(AgentRun.lease_until)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        return (
            update(AgentRun)
            .where(AgentRun.id.in_(lost))
            .values(
                status=RunStatus.QUEUED,
                claimed_by=None,
                lease_until=func.now() + timedelta(seconds=queue_seconds),
            )
            .returning(AgentRun.id)
            .execution_options(synchronize_session=False)
        )

    async def requeue_lost_runs(
        self, queue_seconds: int, publish: Callable[[UUID], Awaitable[None]]
    ) -> list[UUID]:
        """Publishes every lost run again and returns their ids.

        Publishes BEFORE the commit: if RabbitMQ is down, the rollback leaves the runs
        lost and the next pass tries again. A worker that gets the message early waits
        for this row lock in its claim.
        """
        async with SessionLocal() as db, db.begin():
            run_ids = list((await db.execute(self.sweep_statement(queue_seconds))).scalars())
            for run_id in run_ids:
                await publish(run_id)
        return run_ids

    @staticmethod
    async def _add_event(db, run: AgentRun, kind: str, summary: str, public_message: str) -> dict:
        """Appends one journal row outside a checkpoint. The caller holds the run's row lock."""
        last_seq = await db.scalar(
            select(func.coalesce(func.max(ContextLog.seq), 0)).where(ContextLog.run_id == run.id)
        )
        event = {
            "seq": last_seq + 1,
            "kind": kind,
            "step": run.current_step,
            "public_message": public_message,
        }
        db.add(
            ContextLog(
                session_id=run.session_id,
                run_id=run.id,
                actor="orchestrator",
                summary=summary,
                data={},
                **event,
            )
        )
        return event

    async def fail_run(self, run_id: UUID, error: str) -> dict | None:
        """Marks a job ``failed`` and journals it. Returns the journal event to publish.

        None = nothing changed: the run does not exist or already finished. A late
        duplicate message must not turn a completed run into a failed one.
        """
        async with SessionLocal() as db, db.begin():
            run = await db.get(AgentRun, run_id, with_for_update=True)
            if run is None or run.status not in ACTIVE_STATUSES:
                return None
            run.status = RunStatus.FAILED
            run.claimed_by = None  # a worker still busy with it notices and stops
            run.last_error = error
            run.finished_at = func.now()
            return await self._add_event(db, run, RUN_FAILED, error, DEFAULT_FAILED_REASON)

    async def requeue_stopped_run(
        self, run_id: UUID, public_message: str, queue_seconds: int
    ) -> dict | None:
        """Puts a failed run back to ``queued`` with fresh attempts, and journals it.

        Returns the journal event to publish. None = the run is active or completed.
        Raises ConflictError if another run of the chat is active.
        """
        async with SessionLocal() as db, db.begin():
            run = await db.get(AgentRun, run_id, with_for_update=True)
            if run is None or run.status in (*ACTIVE_STATUSES, RunStatus.COMPLETED):
                return None
            await self._lock_idle_session(db, run.session_id)
            run.status = RunStatus.QUEUED
            run.claimed_by = None
            run.lease_until = func.now() + timedelta(seconds=queue_seconds)
            run.attempt_count = 0
            run.last_error = None
            run.finished_at = None
            return await self._add_event(db, run, RUN_RESUMED, "", public_message)

    @staticmethod
    def _run_values(
        *,
        current_step: str | None,
        status: RunStatus | None,
        last_error: str | None,
        finished: bool,
        snapshot: dict | None,
    ) -> dict:
        values: dict = {}
        if current_step is not None:
            values["current_step"] = current_step
        if status is not None:
            values["status"] = status
        if last_error is not None:
            values["last_error"] = last_error
        if finished:
            values["finished_at"] = func.now()
        if status == RunStatus.RUNNING:
            # A running run has no error and no end time (clears an earlier failure on resume).
            values["last_error"] = None
            values["finished_at"] = None
        if snapshot is not None:
            values["context_snapshot"] = snapshot
            # the agent_runs counters are updated from the snapshot at every checkpoint
            values["replan_count"] = snapshot.get("replan_count", 0)
            values["tool_call_count"] = snapshot.get("tool_call_count", 0)
            values["cost_usd"] = Decimal(str(snapshot.get("cost_usd", 0)))
        return values

    @staticmethod
    def _llm_call_columns(event: dict) -> dict:
        """Telemetry columns of a ``kind="llm_call"`` journal row (empty for other kinds)."""
        if event["kind"] != "llm_call":
            return {}
        metrics = event.get("data") or {}
        cost = metrics.get("cost_usd")
        model = metrics.get("model")
        return {
            "model": model[:64] if model else None,  # column is String(64)
            "prompt_tokens": metrics.get("prompt_tokens"),
            "completion_tokens": metrics.get("completion_tokens"),
            "latency_ms": metrics.get("duration_ms"),
            "cost_usd": Decimal(str(cost)) if cost is not None else None,
        }

    async def save_checkpoint(
        self,
        dossier: ContextDossier,
        *,
        current_step: str | None = None,
        status: RunStatus | None = None,
        last_error: str | None = None,
        finished: bool = False,
        recommendations: list[dict] | None = None,
    ) -> None:
        """Writes the new journal events and the run row in ONE transaction and ONE commit.
        If it crashes halfway, either both are written or neither.
        The final checkpoint also carries the recommendations and writes the assistant's chat
        message, so they always match the status. A run completes only once, so there is
        exactly one such message. A failed run gets none: a resume may still complete it.
        Raises ClaimLostError and writes nothing if this claim no longer owns the run.
        dossier.saved only moves forward after the commit succeeded.
        """
        new_events = dossier.events[dossier.saved :]
        values = self._run_values(
            current_step=current_step,
            status=status,
            last_error=last_error,
            finished=finished,
            snapshot=dossier.state.to_dict(),
        )
        async with SessionLocal() as db:
            async with db.begin():
                # The run row goes first: it checks the ownership and locks the row, so
                # nobody can take the run over before this transaction commits.
                owned = await db.execute(
                    update(AgentRun)
                    .where(
                        AgentRun.id == dossier.run_id,
                        AgentRun.status == RunStatus.RUNNING,
                        # claim_id None (run-demo) renders as "claimed_by IS NULL"
                        AgentRun.claimed_by == dossier.claim_id,
                    )
                    .values(**values)
                    .returning(AgentRun.id, AgentRun.trigger_message_id)
                    .execution_options(synchronize_session=False)
                )
                run = owned.one_or_none()
                if run is None:
                    raise ClaimLostError(f"run {dossier.run_id} is owned by another claim")
                # A run without a user message (run-demo) gets no answer in the chat either.
                if status == RunStatus.COMPLETED and run.trigger_message_id is not None:
                    chat = await lock_session(db, dossier.session_id)
                    await add_message(
                        db, chat, MessageRole.ASSISTANT, dossier.answer, dossier.run_id
                    )
                for e in new_events:
                    db.add(
                        ContextLog(
                            session_id=dossier.session_id,
                            run_id=dossier.run_id,
                            seq=e["seq"],
                            kind=e["kind"],
                            actor=e["actor"],
                            step=e["step"],
                            replan_round=e["replan_round"],
                            summary=e["summary"],
                            public_message=e["public_message"],
                            data=e["data"],
                            **self._llm_call_columns(e),
                        )
                    )
                if recommendations is not None:
                    await self._replace_recommendations(db, dossier.run_id, recommendations)
        dossier.saved = len(dossier.events)

    async def get_run(self, run_id: UUID) -> AgentRun | None:
        async with SessionLocal() as db:
            return await db.get(AgentRun, run_id)

    async def run_belongs_to(self, run_id: UUID, user_sub: str) -> bool:
        """True when the job exists and its chat session belongs to the user with this
        token ``sub``.
        """
        async with SessionLocal() as db:
            found = (
                await db.execute(
                    select(AgentRun.id)
                    .join(ChatSession, ChatSession.id == AgentRun.session_id)
                    .join(User, User.id == ChatSession.user_id)
                    .where(AgentRun.id == run_id, User.external_auth_id == user_sub)
                )
            ).scalar_one_or_none()
            return found is not None

    async def events_after(self, run_id: UUID, seq: int) -> list[dict]:
        """Journal events with ``seq`` greater than the given one, oldest first (for SSE replay)."""
        async with SessionLocal() as db:
            rows = (
                (
                    await db.execute(
                        select(ContextLog)
                        .where(ContextLog.run_id == run_id, ContextLog.seq > seq)
                        .order_by(ContextLog.seq)
                    )
                )
                .scalars()
                .all()
            )
        return [
            {"seq": r.seq, "kind": r.kind, "step": r.step, "public_message": r.public_message}
            for r in rows
        ]

    async def public_events(self, run_id: UUID) -> list[ContextLog]:
        async with SessionLocal() as db:
            result = await db.execute(
                select(ContextLog)
                .where(ContextLog.run_id == run_id, ContextLog.public_message.is_not(None))
                .order_by(ContextLog.seq)
            )
            return list(result.scalars())

    async def _replace_recommendations(self, db, run_id: UUID, recs: list[dict]) -> None:
        await db.execute(delete(Recommendation).where(Recommendation.run_id == run_id))
        # Same product order in every transaction, so two runs saving at once cannot deadlock.
        for r in sorted(recs, key=lambda r: str(r["product"]["id"])):
            product_id = await self._upsert_product(db, r["product"])
            db.add(
                Recommendation(
                    run_id=run_id,
                    product_id=product_id,
                    rank=r["rank"],
                    score=Decimal(str(r["score"])) if r.get("score") is not None else None,
                    reason=r.get("reason"),
                )
            )

    @staticmethod
    async def _upsert_product(db, p: dict) -> UUID:
        values = dict(
            source="demo",
            external_id=str(p["id"]),
            title=p["title"],
            price=Decimal(str(p["price"])) if p.get("price") is not None else None,
            currency="TRY",
            url=p.get("url") or f"demo://{p['id']}",
            specs={k: v for k, v in p.items() if k not in ("id", "title", "price", "url")},
            raw_data=p,
            scraped_at=datetime.now(UTC),
        )
        stmt = insert(Product).values(**values)
        stmt = stmt.on_conflict_do_update(
            index_elements=[Product.source, Product.external_id],
            set_={
                "title": stmt.excluded.title,
                "price": stmt.excluded.price,
                "url": stmt.excluded.url,
                "specs": stmt.excluded.specs,
                "raw_data": stmt.excluded.raw_data,
                "scraped_at": stmt.excluded.scraped_at,
                "updated_at": func.now(),
            },
        ).returning(Product.id)
        return (await db.execute(stmt)).scalar_one()

    async def get_recommendations(self, run_id: UUID) -> list[tuple[Recommendation, Product]]:
        async with SessionLocal() as db:
            result = await db.execute(
                select(Recommendation, Product)
                .join(Product, Product.id == Recommendation.product_id)
                .where(Recommendation.run_id == run_id)
                .order_by(Recommendation.rank)
            )
            return list(result.all())

    async def load_dossier(self, run_id: UUID) -> ContextDossier | None:
        async with SessionLocal() as db:
            job = await db.get(AgentRun, run_id)
            if job is None:
                return None
            rows = (
                (
                    await db.execute(
                        select(ContextLog)
                        .where(ContextLog.run_id == run_id)
                        .order_by(ContextLog.seq)
                    )
                )
                .scalars()
                .all()
            )

            # A run without a chat message (run-demo) has no history.
            history = []
            if job.trigger_message_id is not None:
                history = await history_before(db, job.session_id, job.trigger_message_id)

        query = next((r.summary for r in rows if r.kind == "user_message"), "")
        dossier = ContextDossier(
            run_id=job.id,
            session_id=job.session_id,
            user_query=query,
            state=RunState.from_dict(job.context_snapshot),
        )
        dossier.events = [
            {
                "seq": r.seq,
                "kind": r.kind,
                "actor": r.actor,
                "step": r.step,
                "replan_round": r.replan_round,
                "summary": r.summary,
                "public_message": r.public_message,
                "data": r.data,
            }
            for r in rows
        ]
        dossier.saved = len(dossier.events)
        dossier.history = trim_history(history)  # apply the size limit
        return dossier
