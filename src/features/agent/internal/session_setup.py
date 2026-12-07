from uuid import UUID
from sqlalchemy import select
from core.database import SessionLocal
from features.auth.models import User
from features.chat.models import ChatSession


async def ensure_session(sub: str, email: str | None) -> UUID:
    async with SessionLocal() as db:

        user = (await db.execute(
            select(User).where(User.external_auth_id == sub)
        )).scalar_one_or_none()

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