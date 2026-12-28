import asyncio

from sqlalchemy import select, text

from core.database import SessionLocal
from core.exceptions import ConflictError
from features.agent.internal.repository import AgentRepository
from features.agent.internal.session_setup import ensure_session
from features.agent.models import AgentRun
from features.auth.models import User
from features.chat.models import ChatMessage, ChatSession, MessageRole
from tests.shared.auth import make_user
from tests.shared.data import save_chat
from tests.shared.database import run_overlapping
from tests.shared.fakes import FakePublisher, make_facade


def facade_with_database(publisher: FakePublisher):
    return make_facade(repository=AgentRepository(), sessions=ensure_session, publisher=publisher)


def test_two_messages_at_once_in_one_chat_start_one_run():
    user, publisher = make_user(), FakePublisher()
    facade = facade_with_database(publisher)

    async def scenario():
        chat_id = await save_chat(user)
        results = await run_overlapping(
            select(ChatSession.id).where(ChatSession.id == chat_id).with_for_update(),
            facade.start_run(user, "oyun laptopu", chat_id),
            facade.start_run(user, "daha ucuz olsun", chat_id),
        )
        async with SessionLocal() as db:
            runs = (await db.scalars(select(AgentRun).where(AgentRun.session_id == chat_id))).all()
            messages = (
                await db.scalars(select(ChatMessage).where(ChatMessage.session_id == chat_id))
            ).all()
        return results, runs, messages

    results, runs, messages = asyncio.run(scenario())

    [started] = [r for r in results if isinstance(r, dict)]
    [refused] = [r for r in results if not isinstance(r, dict)]
    assert isinstance(refused, ConflictError)
    assert [run.id for run in runs] == [started["run_id"]] == publisher.published
    [message] = messages
    assert message.role == MessageRole.USER
    assert runs[0].trigger_message_id == message.id


def test_the_first_two_requests_of_a_new_user_create_one_user():
    user, publisher = make_user(), FakePublisher()
    facade = facade_with_database(publisher)

    async def scenario():
        # The lock lets both requests read "no such user" and stops both before the INSERT.
        results = await run_overlapping(
            text("LOCK TABLE users IN SHARE MODE"),
            facade.start_run(user, "oyun laptopu"),
            facade.start_run(user, "ofis laptopu"),
        )
        async with SessionLocal() as db:
            users = (await db.scalars(select(User).where(User.external_auth_id == user.sub))).all()
            chats = (
                await db.scalars(
                    select(ChatSession.id)
                    .join(User, User.id == ChatSession.user_id)
                    .where(User.external_auth_id == user.sub)
                )
            ).all()
        return results, users, chats

    results, users, chats = asyncio.run(scenario())

    assert [r for r in results if isinstance(r, BaseException)] == []
    assert len(users) == 1
    assert {r["session_id"] for r in results} == set(chats)
    assert len(chats) == len(publisher.published) == 2
