# DB ile konuşan tek yer. Orchestrator ve router SQL yazmaz, bu sınıfı çağırır.
from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert  # upsert için Postgres'e özel insert
from core.database import SessionLocal
from features.agent.internal.context_dossier import ContextDossier
from features.agent.models import ContextLog, JobStatus, Recommendation, SearchJob
from features.catalog.models import Product


class AgentRepository:

    async def create_job(self, session_id: UUID) -> UUID:
        async with SessionLocal() as db:
            job = SearchJob(session_id=session_id)
            db.add(job)
            await db.flush()
            job_id = job.id
            await db.commit()
            return job_id

    async def flush_events(self, dossier: ContextDossier) -> None:
        new_events = dossier.events[dossier.saved:]
        if not new_events:
            return
        async with SessionLocal() as db:
            for e in new_events:
                db.add(ContextLog(
                    session_id=dossier.session_id, job_id=dossier.job_id,
                    seq=e["seq"], kind=e["kind"], actor=e["actor"], step=e["step"],
                    replan_round=e["replan_round"], summary=e["summary"],
                    public_message=e["public_message"], data=e["data"],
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