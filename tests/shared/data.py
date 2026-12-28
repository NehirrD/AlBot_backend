"""Test data with sensible defaults. A test passes only the fields it is about.

``make_*`` builds an object in memory, ``save_*`` writes to the database of the test.
"""

from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import func

from core.database import SessionLocal
from features.agent.internal.context_dossier import ContextDossier
from features.agent.internal.repository import AgentRepository
from features.agent.internal.run_state import RunState
from features.agent.models import AgentRun, RunStatus
from features.auth.dependencies import CurrentUser
from features.auth.models import User
from features.chat.models import ChatSession
from tests.shared.auth import make_user


def make_dossier(
    query: str = "gaming laptop under 50000 TL",
    *,
    run_id: UUID | None = None,
    session_id: UUID | None = None,
    state: RunState | None = None,
) -> ContextDossier:
    """The in-memory state of a run that has not started yet."""
    return ContextDossier(
        run_id=run_id or uuid4(),
        session_id=session_id or uuid4(),
        user_query=query,
        state=state or RunState(),
    )


async def save_chat(user: CurrentUser | None = None) -> UUID:
    """An empty chat of a user who has no other data. Returns the session id."""
    user = user or make_user()
    async with SessionLocal() as db, db.begin():
        owner = User(external_auth_id=user.sub, email=user.email)
        db.add(owner)
        await db.flush()
        chat = ChatSession(user_id=owner.id, title="Demo sohbet")
        db.add(chat)
        await db.flush()
        return chat.id


async def save_queued_run(message: str = "oyun laptopu") -> UUID:
    """A run in its own chat, stored with its user message the way the API stores it."""
    return await AgentRepository().create_queued_run(await save_chat(), message, queue_seconds=300)


async def save_run(status: RunStatus, lease: timedelta | None) -> UUID:
    """A bare run in its own chat. ``lease``: from now, negative = expired, None = no lease."""
    session_id = await save_chat()
    async with SessionLocal() as db, db.begin():
        run = AgentRun(
            session_id=session_id,
            status=status,
            claimed_by="old-worker" if status == RunStatus.RUNNING else None,
            lease_until=None if lease is None else func.now() + lease,
        )
        db.add(run)
        await db.flush()
        return run.id
