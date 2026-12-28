"""Reads and writes chat sessions and messages.

Every function takes the caller's ``db`` session and never commits. So the agent
repository can save a message in the same transaction as the run it belongs to.
"""

from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.ext.asyncio import AsyncSession

from core.exceptions import NotFoundError
from features.agent.dtos import RecommendationResponse
from features.agent.models import AgentRun, Recommendation
from features.auth.models import User
from features.catalog.models import Product
from features.chat.domain import title_from
from features.chat.dtos import ChatMessageResponse, TextContent
from features.chat.models import ChatMessage, ChatSession, MessageRole


async def lock_session(db: AsyncSession, session_id: UUID) -> ChatSession:
    """Locks the session row until the caller's transaction ends.

    Lock order everywhere: run row first, then session row. A transaction that locks the
    session must do it before it inserts journal rows: their foreign key takes a weak lock
    on the same row, and two transactions that both upgrade it would deadlock.
    """
    return await db.get_one(ChatSession, session_id, with_for_update=True)


async def add_message(
    db: AsyncSession, chat: ChatSession, role: MessageRole, text: str, run_id: UUID
) -> UUID:
    """Appends a message to the chat and returns its id.

    ``chat`` comes from ``lock_session``: the lock keeps ``sequence`` unique.
    """
    last = await db.scalar(
        select(func.coalesce(func.max(ChatMessage.sequence), 0)).where(
            ChatMessage.session_id == chat.id
        )
    )
    message = ChatMessage(
        session_id=chat.id,
        role=role,
        content=TextContent(text=text).model_dump(),
        sequence=last + 1,
        meta={"run_id": str(run_id)},
    )
    db.add(message)
    if last == 0:
        chat.title = title_from(text)
    chat.updated_at = func.now()
    await db.flush()  # sends the INSERT so message.id is known
    return message.id


async def check_session_owner(db: AsyncSession, session_id: UUID, user_sub: str) -> None:
    """Raises NotFoundError (404, never 403) unless the session belongs to the user."""
    owned = await db.scalar(
        select(ChatSession.id)
        .join(User, User.id == ChatSession.user_id)
        .where(ChatSession.id == session_id, User.external_auth_id == user_sub)
    )
    if owned is None:
        raise NotFoundError("Session not found")


async def list_sessions(
    db: AsyncSession, user_sub: str, limit: int, offset: int
) -> list[ChatSession]:
    """The user's sessions that have at least one message, last used first."""
    has_message = (
        select(ChatMessage.id)
        .where(ChatMessage.session_id == ChatSession.id, ChatMessage.is_deleted.is_(False))
        .exists()
    )
    rows = await db.scalars(
        select(ChatSession)
        .join(User, User.id == ChatSession.user_id)
        .where(User.external_auth_id == user_sub, has_message)
        .order_by(ChatSession.updated_at.desc(), ChatSession.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return list(rows)


async def list_messages(
    db: AsyncSession, session_id: UUID, user_sub: str
) -> list[ChatMessageResponse]:
    """The messages of one session, oldest first. Three queries, however long the chat is."""
    await check_session_owner(db, session_id, user_sub)
    # One query for messages and run statuses, so they always match: with two queries a run
    # could finish in between and look completed without its assistant message.
    rows = (
        await db.execute(
            select(ChatMessage, AgentRun.id, AgentRun.status)
            .outerjoin(AgentRun, AgentRun.id == ChatMessage.meta["run_id"].astext.cast(PG_UUID))
            .where(ChatMessage.session_id == session_id, ChatMessage.is_deleted.is_(False))
            .order_by(ChatMessage.sequence)
        )
    ).all()
    recommendations = await _recommendations_by_run(
        db, [run_id for message, run_id, _ in rows if message.role == MessageRole.ASSISTANT]
    )
    return [
        ChatMessageResponse(
            id=message.id,
            role=message.role,
            content=message.content["text"],
            run_id=run_id,
            run_status=run_status,
            recommendations=(
                recommendations.get(run_id, []) if message.role == MessageRole.ASSISTANT else []
            ),
            created_at=message.created_at,
        )
        for message, run_id, run_status in rows
    ]


async def _recommendations_by_run(
    db: AsyncSession, run_ids: list[UUID]
) -> dict[UUID, list[RecommendationResponse]]:
    rows = await db.execute(
        select(Recommendation, Product)
        .join(Product, Product.id == Recommendation.product_id)
        .where(Recommendation.run_id.in_(run_ids))
        .order_by(Recommendation.rank)
    )
    by_run: dict[UUID, list[RecommendationResponse]] = {}
    for rec, product in rows.all():
        by_run.setdefault(rec.run_id, []).append(RecommendationResponse.from_rows(rec, product))
    return by_run


# We never read more than this number of old messages from the database.
HISTORY_MAX_MESSAGES = 30


async def history_before(db: AsyncSession, session_id: UUID, message_id: UUID) -> list[dict]:
    """Messages that came before ``message_id``, oldest first.
    Only user messages and final answers are here. Agent steps are not chat messages.
    """
    # The position of the current user message in the chat.
    current = select(ChatMessage.sequence).where(ChatMessage.id == message_id).scalar_subquery()
    messages = list(
        await db.scalars(
            select(ChatMessage)
            .where(
                ChatMessage.session_id == session_id,
                ChatMessage.sequence < current,
                ChatMessage.is_deleted.is_(False),
                ChatMessage.role.in_([MessageRole.USER, MessageRole.ASSISTANT]),
            )
            .order_by(ChatMessage.sequence.desc())  # newest first, due to the limit
            .limit(HISTORY_MAX_MESSAGES)
        )
    )
    messages.reverse()  # oldest first

    # Find the products that each answer recommended.
    run_ids = [
        UUID(m.meta["run_id"])
        for m in messages
        if m.role == MessageRole.ASSISTANT and m.meta and m.meta.get("run_id")
    ]
    products: dict[str, list[dict]] = {}
    if run_ids:
        rows = await db.execute(
            select(Recommendation.run_id, Product.title, Product.price)
            .join(Product, Product.id == Recommendation.product_id)
            .where(Recommendation.run_id.in_(run_ids))
            .order_by(Recommendation.rank)
        )
        for run_id, title, price in rows.all():
            products.setdefault(str(run_id), []).append(
                {"title": title, "price": float(price) if price is not None else None}
            )

    history = []
    for m in messages:
        item = {"role": m.role.value, "text": m.content["text"]}
        if m.role == MessageRole.ASSISTANT and m.meta:
            item["products"] = products.get(m.meta.get("run_id"), [])
        history.append(item)
    return history
