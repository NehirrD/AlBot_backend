"""HTTP endpoints of the chat history. Read only: messages are written with the runs."""

from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from core.database import get_db
from features.auth.dependencies import CurrentUser, get_current_user
from features.chat import repository
from features.chat.dtos import ChatMessageResponse, ChatSessionResponse

router = APIRouter(prefix="/sessions", tags=["chat"])


@router.get("", response_model=list[ChatSessionResponse])
async def list_sessions(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """The caller's chats, last used first."""
    return await repository.list_sessions(db, user.sub, limit, offset)


@router.get("/{session_id}/messages", response_model=list[ChatMessageResponse])
async def list_messages(
    session_id: UUID,
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """The messages of one chat, oldest first. Owner only, 404 otherwise."""
    return await repository.list_messages(db, session_id, user.sub)
