# The only place that talks to the database.
# The orchestrator and router write no SQL; they call this class.
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

from sqlalchemy import Update, and_, delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert

from core.database import SessionLocal
from features.agent.internal.context_dossier import ContextDossier
from features.agent.internal.run_state import RunState
from features.agent.models import AgentRun, ContextLog, Recommendation, RunStatus
from features.auth.models import User
from features.catalog.models import Product
from features.chat.models import ChatSession


class AgentRepository:
    async def create_run(self, session_id: UUID) -> UUID:
        async with SessionLocal() as db:
            job = AgentRun(session_id=session_id)
            db.add(job)
            await db.flush()
            run_id = job.id
            await db.commit()
            return run_id

    async def create_queued_run(self, session_id: UUID, user_message: str) -> UUID:
        """Creates a job with status ``queued`` plus its first journal row, in one transaction.

        The worker rebuilds the run from the database (``load_dossier``), and
        ``load_dossier`` reads the user's query from the ``user_message`` event.
        So that event must exist before the run id is published.
        """
        async with SessionLocal() as db:
            job = AgentRun(session_id=session_id, status=RunStatus.QUEUED)
            db.add(job)
            await db.flush()  # sends the INSERT so job.id is known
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
            run_id = job.id
            await db.commit()
            return run_id

    @staticmethod
    def claim_statement(run_id: UUID, worker_id: str, lease_seconds: int) -> Update:
        """The atomic claim as a SQLAlchemy statement (separate so tests can inspect it).

        Renders as::

            UPDATE agent_runs
            SET status='running', claimed_by=:worker_id, lease_until=now() + :lease
            WHERE id = :run_id
              AND (status = 'queued' OR (status = 'running' AND lease_until < now()))
            RETURNING id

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
                claimed_by=worker_id,
                lease_until=func.now() + timedelta(seconds=lease_seconds),
            )
            .returning(AgentRun.id)
            # Nothing is loaded in this session, so there is nothing for the ORM to sync.
            .execution_options(synchronize_session=False)
        )

    async def claim_run(self, run_id: UUID, worker_id: str, lease_seconds: int) -> bool:
        """Atomically claims a job for one worker. True = this worker may run it.

        One UPDATE ... RETURNING is atomic in PostgreSQL: if two workers race for
        the same job, the row lock makes the second UPDATE re-check the WHERE
        clause after the first commits, and it then matches nothing.
        """
        async with SessionLocal() as db:
            result = await db.execute(self.claim_statement(run_id, worker_id, lease_seconds))
            claimed = result.scalar_one_or_none() is not None
            await db.commit()
            return claimed

    @staticmethod
    def renew_statement(run_id: UUID, worker_id: str, lease_seconds: int) -> Update:
        return (
            update(AgentRun)
            .where(
                AgentRun.id == run_id,
                AgentRun.claimed_by == worker_id,
                AgentRun.status == RunStatus.RUNNING,
            )
            .values(lease_until=func.now() + timedelta(seconds=lease_seconds))
            .returning(AgentRun.id)
            .execution_options(synchronize_session=False)
        )

    async def renew_lease(self, run_id: UUID, worker_id: str, lease_seconds: int) -> bool:
        """Extends the lease to lease_seconds from now. True = renewed (this worker owns it)."""
        async with SessionLocal() as db:
            result = await db.execute(self.renew_statement(run_id, worker_id, lease_seconds))
            renewed = result.scalar_one_or_none() is not None
            await db.commit()
            return renewed

    async def release_claim(self, run_id: UUID, worker_id: str) -> None:
        """Ends this worker's lease now, so a redelivered message can claim the job again.

        Called before a transient error sends the message back to the queue.
        Without it, the redelivery would find our still-valid lease and skip the run.
        """
        async with SessionLocal() as db:
            await db.execute(
                update(AgentRun)
                .where(
                    AgentRun.id == run_id,
                    AgentRun.claimed_by == worker_id,
                    AgentRun.status == RunStatus.RUNNING,
                )
                .values(lease_until=func.now())
                .execution_options(synchronize_session=False)
            )
            await db.commit()

    async def fail_run(self, run_id: UUID, error: str) -> bool:
        """Marks a job ``failed`` unless it already finished. True = a row was changed.

        A finished job (completed, failed, cancelled) is never overwritten: a late
        duplicate message must not turn a completed run into a failed one.
        """
        async with SessionLocal() as db:
            result = await db.execute(
                update(AgentRun)
                .where(
                    AgentRun.id == run_id,
                    AgentRun.status.in_([RunStatus.QUEUED, RunStatus.RUNNING]),
                )
                .values(status=RunStatus.FAILED, last_error=error, finished_at=func.now())
                .returning(AgentRun.id)
                .execution_options(synchronize_session=False)
            )
            changed = result.scalar_one_or_none() is not None
            await db.commit()
            return changed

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
    ) -> None:
        """Writes the new journal events and the run row in ONE transaction and ONE commit.
        If it crashes halfway, either both are written or neither.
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
                await db.execute(
                    update(AgentRun)
                    .where(AgentRun.id == dossier.run_id)
                    .values(**values)
                    .execution_options(synchronize_session=False)
                )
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

    async def save_recommendations(self, run_id: UUID, recs: list[dict]) -> None:
        async with SessionLocal() as db:
            await db.execute(delete(Recommendation).where(Recommendation.run_id == run_id))
            for r in recs:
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
            await db.commit()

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
        return dossier
