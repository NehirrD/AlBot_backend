"""Writing chat messages and the two history endpoints, with a fake database session."""

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from core.database import get_db
from features.agent.models import Recommendation, RunStatus
from features.auth.dependencies import CurrentUser, get_current_user
from features.catalog.models import Product, StockStatus
from features.chat.models import ChatMessage, ChatSession, MessageRole
from features.chat.repository import add_message

NOW = datetime(2026, 12, 8, 10, 15, tzinfo=UTC)


class FakeDb:
    """Returns the scripted answers in order and counts the queries."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.statements = []
        self.added = []

    async def scalar(self, statement):
        self.statements.append(statement)
        return self.answers.pop(0)

    async def scalars(self, statement):
        return await self.scalar(statement)

    async def execute(self, statement):
        rows = await self.scalar(statement)
        return SimpleNamespace(all=lambda: rows)

    def add(self, row):
        self.added.append(row)

    async def flush(self):
        pass


def get(path: str, db: FakeDb):
    import main

    main.app.dependency_overrides[get_current_user] = lambda: CurrentUser("u1", None, {"user"})
    main.app.dependency_overrides[get_db] = lambda: db
    try:
        return TestClient(main.app).get(path)
    finally:
        main.app.dependency_overrides.clear()


# ---- writing ----


def test_first_message_names_the_chat():
    chat, run_id = ChatSession(id=uuid4(), title="Demo sohbet"), uuid4()
    db = FakeDb(0)  # the last sequence

    asyncio.run(add_message(db, chat, MessageRole.USER, "oyun  laptopu", run_id))

    [message] = db.added
    assert message.sequence == 1
    assert message.content == {"type": "text", "text": "oyun  laptopu"}
    assert message.meta == {"run_id": str(run_id)}
    assert chat.title == "oyun laptopu"
    assert chat.updated_at is not None


def test_later_messages_keep_the_title():
    chat = ChatSession(id=uuid4(), title="oyun laptopu")
    db = FakeDb(4)

    asyncio.run(add_message(db, chat, MessageRole.USER, "daha ucuz olsun", uuid4()))

    assert db.added[0].sequence == 5
    assert chat.title == "oyun laptopu"


# ---- GET /sessions ----


def test_sessions_are_a_bare_array():
    chat = ChatSession(id=uuid4(), title="oyun laptopu", updated_at=NOW)

    response = get("/sessions", FakeDb([chat]))

    assert response.status_code == 200
    assert response.json() == [
        {"id": str(chat.id), "title": "oyun laptopu", "updated_at": "2026-12-08T10:15:00Z"}
    ]


@pytest.mark.parametrize("query", ["limit=101", "limit=0", "offset=-1"])
def test_page_limits_are_checked(query):
    assert get(f"/sessions?{query}", FakeDb()).status_code == 422


# ---- GET /sessions/{id}/messages ----


def chat_message(role: MessageRole, text: str) -> ChatMessage:
    return ChatMessage(
        id=uuid4(), role=role, content={"type": "text", "text": text}, created_at=NOW
    )


def recommendation(run_id, rank: int) -> tuple[Recommendation, Product]:
    product = Product(
        id=uuid4(),
        source="demo",
        title=f"Laptop {rank}",
        currency="TRY",
        url="https://example.com",
        stock_status=StockStatus.UNKNOWN,
        scraped_at=NOW,
    )
    return Recommendation(run_id=run_id, rank=rank, score=90, reason="iyi"), product


def test_messages_carry_run_status_and_recommendations():
    done, failed = uuid4(), uuid4()
    db = FakeDb(
        "session id",
        [
            (chat_message(MessageRole.USER, "laptop"), done, RunStatus.COMPLETED),
            (chat_message(MessageRole.ASSISTANT, "İşte"), done, RunStatus.COMPLETED),
            (chat_message(MessageRole.USER, "daha ucuz"), failed, RunStatus.FAILED),
        ],
        [recommendation(done, 1), recommendation(done, 2)],
    )

    response = get(f"/sessions/{uuid4()}/messages", db)

    assert response.status_code == 200
    question, answer, retry = response.json()
    assert (question["role"], question["content"]) == ("user", "laptop")
    assert question["recommendations"] == []  # only the answer carries the cards
    assert (answer["role"], answer["run_id"]) == ("assistant", str(done))
    assert [r["product"]["title"] for r in answer["recommendations"]] == ["Laptop 1", "Laptop 2"]
    assert (retry["run_id"], retry["run_status"]) == (str(failed), "failed")
    assert len(db.statements) == 3  # does not grow with the number of messages


def test_messages_of_an_unknown_or_foreign_session_are_not_found():
    response = get(f"/sessions/{uuid4()}/messages", FakeDb(None))

    assert response.status_code == 404
