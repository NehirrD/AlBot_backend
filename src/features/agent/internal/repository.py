# DB ile konuşan tek yer. Orchestrator ve router SQL yazmaz, bu sınıfı çağırır.
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import UUID
from sqlalchemy import Update, and_, delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert  # upsert için Postgres'e özel insert
from core.database import SessionLocal
from features.agent.internal.context_dossier import ContextDossier
from features.agent.models import ContextLog, JobStatus, Recommendation, SearchJob
from features.auth.models import User
from features.catalog.models import Product
from features.chat.models import ChatSession


class AgentRepository:

    async def create_job(self, session_id: UUID) -> UUID:
        async with SessionLocal() as db:
            job = SearchJob(session_id=session_id)
            db.add(job)
            await db.flush()
            job_id = job.id
            await db.commit()
            return job_id

    async def create_queued_job(self, session_id: UUID, user_message: str) -> UUID:
        """Creates a job with status ``queued`` plus its first journal row, in one transaction.

        The worker rebuilds the run from the database (``load_dossier``), and
        ``load_dossier`` reads the user's query from the ``user_message`` event.
        So that event must exist before the run id is published.
        """
        async with SessionLocal() as db:
            job = SearchJob(session_id=session_id, status=JobStatus.QUEUED)
            db.add(job)
            await db.flush()  # sends the INSERT so job.id is known
            db.add(ContextLog(
                session_id=session_id, job_id=job.id, seq=1, kind="user_message",
                actor="user", step=None, replan_round=1, summary=user_message,
                public_message=None, data={},
            ))
            job_id = job.id
            await db.commit()
            return job_id

    @staticmethod
    def claim_statement(job_id: UUID, worker_id: str, lease_seconds: int) -> Update:
        """The atomic claim as a SQLAlchemy statement (separate so tests can inspect it).

        Renders as::

            UPDATE search_jobs
            SET status='running', claimed_by=:worker_id, lease_until=now() + :lease
            WHERE id = :job_id
              AND (status = 'queued' OR (status = 'running' AND lease_until < now()))
            RETURNING id

        A job can be claimed when nobody has started it yet (``queued``), or when
        the worker that started it stopped renewing its lease (it crashed).
        A completed, failed or cancelled job never matches.
        """
        return (
            update(SearchJob)
            .where(
                SearchJob.id == job_id,
                or_(
                    SearchJob.status == JobStatus.QUEUED,
                    and_(SearchJob.status == JobStatus.RUNNING, SearchJob.lease_until < func.now()),
                ),
            )
            .values(
                status=JobStatus.RUNNING,
                claimed_by=worker_id,
                lease_until=func.now() + timedelta(seconds=lease_seconds),
            )
            .returning(SearchJob.id)
            # Nothing is loaded in this session, so there is nothing for the ORM to sync.
            .execution_options(synchronize_session=False)
        )

    async def claim_job(self, job_id: UUID, worker_id: str, lease_seconds: int) -> bool:
        """Atomically claims a job for one worker. True = this worker may run it.

        One UPDATE ... RETURNING is atomic in PostgreSQL: if two workers race for
        the same job, the row lock makes the second UPDATE re-check the WHERE
        clause after the first commits, and it then matches nothing.
        """
        async with SessionLocal() as db:
            result = await db.execute(self.claim_statement(job_id, worker_id, lease_seconds))
            claimed = result.scalar_one_or_none() is not None
            await db.commit()
            return claimed

    async def release_claim(self, job_id: UUID, worker_id: str) -> None:
        """Ends this worker's lease now, so a redelivered message can claim the job again.

        Called before a transient error sends the message back to the queue.
        Without it, the redelivery would find our still-valid lease and skip the run.
        """
        async with SessionLocal() as db:
            await db.execute(
                update(SearchJob)
                .where(SearchJob.id == job_id, SearchJob.claimed_by == worker_id,
                       SearchJob.status == JobStatus.RUNNING)
                .values(lease_until=func.now())
                .execution_options(synchronize_session=False)
            )
            await db.commit()

    async def fail_job(self, job_id: UUID, error: str) -> bool:
        """Marks a job ``failed`` unless it already finished. True = a row was changed.

        A finished job (completed, failed, cancelled) is never overwritten: a late
        duplicate message must not turn a completed run into a failed one.
        """
        async with SessionLocal() as db:
            result = await db.execute(
                update(SearchJob)
                .where(SearchJob.id == job_id,
                       SearchJob.status.in_([JobStatus.QUEUED, JobStatus.RUNNING]))
                .values(status=JobStatus.FAILED, last_error=error, finished_at=func.now())
                .returning(SearchJob.id)
                .execution_options(synchronize_session=False)
            )
            changed = result.scalar_one_or_none() is not None
            await db.commit()
            return changed

    async def flush_events(self, dossier: ContextDossier) -> None:
        new_events = dossier.events[dossier.saved:]
        if not new_events:
            return
        async with SessionLocal() as db:
            for e in new_events:
                llm_metrics = e.get("data", {}) if e["kind"] == "llm_call" else {}
                db.add(ContextLog(
                    session_id=dossier.session_id, job_id=dossier.job_id,
                    seq=e["seq"], kind=e["kind"], actor=e["actor"], step=e["step"],
                    replan_round=e["replan_round"], summary=e["summary"],
                    public_message=e["public_message"], data=e["data"],
                    model=llm_metrics.get("model"),
                    prompt_tokens=llm_metrics.get("prompt_tokens"),
                    completion_tokens=llm_metrics.get("completion_tokens"),
                    latency_ms=llm_metrics.get("duration_ms"),
                    cost_usd=(
                        Decimal(str(llm_metrics["cost_usd"]))
                        if llm_metrics.get("cost_usd") is not None
                        else None
                    ),
                ))
            await db.commit()
        dossier.saved = len(dossier.events)

    async def update_job(self, job_id: UUID, *, current_step: str | None = None,
                         status: JobStatus | None = None, last_error: str | None = None,
                         finished: bool = False) -> None:
        values: dict = {}
        if current_step is not None:
            values["current_step"] = current_step
        if status is not None:
            values["status"] = status
        if last_error is not None:
            values["last_error"] = last_error
        if finished:
            values["finished_at"] = func.now()
        if not values:
            return
        async with SessionLocal() as db:
            await db.execute(update(SearchJob).where(SearchJob.id == job_id).values(**values))
            await db.commit()

    async def get_job(self, job_id: UUID) -> SearchJob | None:
        async with SessionLocal() as db:
            return await db.get(SearchJob, job_id)

    async def job_belongs_to(self, job_id: UUID, user_sub: str) -> bool:
        """True when the job exists and its chat session belongs to the user with this token ``sub``."""
        async with SessionLocal() as db:
            found = (await db.execute(
                select(SearchJob.id)
                .join(ChatSession, ChatSession.id == SearchJob.session_id)
                .join(User, User.id == ChatSession.user_id)
                .where(SearchJob.id == job_id, User.external_auth_id == user_sub)
            )).scalar_one_or_none()
            return found is not None

    async def events_after(self, job_id: UUID, seq: int) -> list[dict]:
        """Journal events with ``seq`` greater than the given one, oldest first (for SSE replay)."""
        async with SessionLocal() as db:
            rows = (await db.execute(
                select(ContextLog)
                .where(ContextLog.job_id == job_id, ContextLog.seq > seq)
                .order_by(ContextLog.seq)
            )).scalars().all()
        return [{"seq": r.seq, "kind": r.kind, "step": r.step, "public_message": r.public_message}
                for r in rows]

    async def public_events(self, job_id: UUID) -> list[ContextLog]:
        async with SessionLocal() as db:
            result = await db.execute(
                select(ContextLog)
                .where(ContextLog.job_id == job_id, ContextLog.public_message.is_not(None))
                .order_by(ContextLog.seq)
            )
            return list(result.scalars())


    async def save_recommendations(self, job_id: UUID, recs: list[dict]) -> None:
        async with SessionLocal() as db:
            await db.execute(delete(Recommendation).where(Recommendation.job_id == job_id))
            for r in recs:
                product_id = await self._upsert_product(db, r["product"])
                db.add(Recommendation(
                    job_id=job_id,
                    product_id=product_id,
                    rank=r["rank"],
                    score=Decimal(str(r["score"])) if r.get("score") is not None else None,
                    reason=r.get("reason"),
                ))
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
            scraped_at=datetime.now(timezone.utc),
        )
        stmt = insert(Product).values(**values)
        stmt = stmt.on_conflict_do_update(
            index_elements=[Product.source, Product.external_id],
            set_={
                "title": stmt.excluded.title, "price": stmt.excluded.price,
                "url": stmt.excluded.url, "specs": stmt.excluded.specs,
                "raw_data": stmt.excluded.raw_data, "scraped_at": stmt.excluded.scraped_at,
                "updated_at": func.now(),
            },
        ).returning(Product.id)
        return (await db.execute(stmt)).scalar_one()

    async def get_recommendations(self, job_id: UUID) -> list[tuple[Recommendation, Product]]:
        async with SessionLocal() as db:
            result = await db.execute(
                select(Recommendation, Product)
                .join(Product, Product.id == Recommendation.product_id)
                .where(Recommendation.job_id == job_id)
                .order_by(Recommendation.rank)
            )
            return list(result.all())

    async def load_dossier(self, job_id: UUID) -> ContextDossier | None:
        async with SessionLocal() as db:
            job = await db.get(SearchJob, job_id)
            if job is None:
                return None
            rows = (await db.execute(
                select(ContextLog).where(ContextLog.job_id == job_id).order_by(ContextLog.seq)
            )).scalars().all()

        query = next((r.summary for r in rows if r.kind == "user_message"), "")
        dossier = ContextDossier(
            job_id=job.id, session_id=job.session_id, user_query=query,
            round=max((r.replan_round for r in rows), default=1),
        )
        dossier.events = [
            {"seq": r.seq, "kind": r.kind, "actor": r.actor, "step": r.step,
             "replan_round": r.replan_round, "summary": r.summary,
             "public_message": r.public_message, "data": r.data}
            for r in rows
        ]
        dossier.saved = len(dossier.events)
        return dossier
