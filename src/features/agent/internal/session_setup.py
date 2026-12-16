from uuid import UUID

from sqlalchemy import select

from core.database import SessionLocal
from core.exceptions import NotFoundError
from features.auth.models import User
from features.chat.models import ChatSession


async def ensure_session(sub: str, email: str | None, session_id: UUID | None = None) -> UUID:
    """Returns the chat session to attach a run to.

    - ``session_id`` given: reuse it, but only if it belongs to this user.
      Someone else's session gives ``NotFoundError`` (404, not 403), so ids
      cannot be probed.
    - ``session_id`` is None: create the user row if needed and a new session.
    """
    async with SessionLocal() as db:
        if session_id is not None:
            owned = (
                await db.execute(
                    select(ChatSession.id)
                    .join(User, User.id == ChatSession.user_id)
                    .where(ChatSession.id == session_id, User.external_auth_id == sub)
                )
            ).scalar_one_or_none()
            if owned is None:
                raise NotFoundError("Session not found")
            return owned

        user = (
            await db.execute(select(User).where(User.external_auth_id == sub))
        ).scalar_one_or_none()

        if user is None:
            user = User(external_auth_id=sub, email=email or f"{sub}@unknown.local")
            db.add(user)
            await db.flush()

        chat = ChatSession(user_id=user.id, title="Demo sohbet")
        db.add(chat)
        await db.flush()
        chat_id = chat.id
        await db.commit()
        return chat_id
