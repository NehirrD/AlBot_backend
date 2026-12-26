import asyncio
from contextlib import asynccontextmanager
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest

from features.agent.internal.context_dossier import DEFAULT_ANSWER, ContextDossier
from features.agent.internal.fsm import Step
from features.agent.internal.repository import AgentRepository, ClaimLostError
from features.agent.models import ContextLog, RunStatus
from features.chat.models import ChatMessage, ChatSession, MessageRole


class FakeSession:
    """Records the rows and statements of one save_checkpoint transaction."""

    def __init__(self, owned: bool = True, trigger_message_id=None):
        self.owned = owned  # False: the UPDATE of the run row matches nothing
        self.trigger_message_id = trigger_message_id  # None: the run has no user message
        self.chat = ChatSession(id=uuid4(), title="laptop")
        self.locked = []  # ids of the chat sessions locked with FOR UPDATE
        self.rows = []
        self.statements = []
        self.transactions = 0

    def add(self, row):
        self.rows.append(row)

    async def execute(self, statement):
        self.statements.append(statement)
        run = SimpleNamespace(id="run id", trigger_message_id=self.trigger_message_id)
        return SimpleNamespace(one_or_none=lambda: run if self.owned else None)

    async def get_one(self, model, row_id, with_for_update=False):
        assert model is ChatSession and with_for_update
        assert self.rows == []  # locked before any journal row (see lock_session)
        self.locked.append(row_id)
        return self.chat

    async def scalar(self, statement):
        return 1  # the last sequence: the user's message

    async def flush(self):
        pass

    @asynccontextmanager
    async def begin(self):
        yield
        self.transactions += 1


def make_dossier(events):
    dossier = ContextDossier(uuid4(), uuid4(), "test query")
    for event in events:
        dossier.add(
            event["kind"],
            event.get("actor", "llm_cheap"),
            summary=event.get("summary", ""),
            data=event.get("data", {}),
        )
    return dossier


def run_checkpoint(monkeypatch, dossier, session=None, **values):
    session = session or FakeSession()

    @asynccontextmanager
    async def session_context():
        yield session

    monkeypatch.setattr("features.agent.internal.repository.SessionLocal", session_context)
    asyncio.run(AgentRepository().save_checkpoint(dossier, **values))
    return session


def test_checkpoint_maps_llm_call_data_to_context_log_fields(monkeypatch):
    dossier = make_dossier(
        [
            {
                "kind": "llm_call",
                "data": {
                    "model": "albot-cheap",
                    "prompt_tokens": 120,
                    "completion_tokens": 35,
                    "duration_ms": 246,
                    "cost_usd": None,
                },
            }
        ]
    )

    session = run_checkpoint(monkeypatch, dossier)

    assert len(session.rows) == 1
    row = session.rows[0]
    assert isinstance(row, ContextLog)
    assert row.kind == "llm_call"
    assert row.model == "albot-cheap"
    assert row.prompt_tokens == 120
    assert row.completion_tokens == 35
    assert row.latency_ms == 246
    assert row.cost_usd is None
    assert row.data == dossier.events[0]["data"]


def test_retry_events_become_separate_context_log_rows(monkeypatch):
    dossier = make_dossier(
        [
            {
                "kind": "llm_call",
                "data": {
                    "model": "albot-strong",
                    "prompt_tokens": 80,
                    "completion_tokens": 12,
                    "duration_ms": 100,
                    "cost_usd": None,
                },
            },
            {
                "kind": "llm_call",
                "data": {
                    "model": "albot-strong",
                    "prompt_tokens": 96,
                    "completion_tokens": 10,
                    "duration_ms": 140,
                    "cost_usd": None,
                },
            },
        ]
    )

    session = run_checkpoint(monkeypatch, dossier)

    assert len(session.rows) == 2
    assert [row.seq for row in session.rows] == [1, 2]
    assert [row.model for row in session.rows] == ["albot-strong", "albot-strong"]
    assert [row.prompt_tokens for row in session.rows] == [80, 96]
    assert [row.latency_ms for row in session.rows] == [100, 140]


def test_missing_llm_usage_stays_none_and_cost_is_converted_to_decimal(monkeypatch):
    dossier = make_dossier(
        [
            {
                "kind": "llm_call",
                "data": {
                    "model": "albot-cheap",
                    "duration_ms": 8,
                    "cost_usd": 0.012345,
                },
            }
        ]
    )

    session = run_checkpoint(monkeypatch, dossier)

    row = session.rows[0]
    assert row.prompt_tokens is None
    assert row.completion_tokens is None
    assert row.cost_usd == Decimal("0.012345")


def test_non_llm_events_keep_existing_persistence_behavior(monkeypatch):
    event_data = {"filters": {"max_price": 50000}}
    dossier = make_dossier([{"kind": "step_finished", "data": event_data}])

    session = run_checkpoint(monkeypatch, dossier)

    row = session.rows[0]
    assert row.kind == "step_finished"
    assert row.data == event_data
    assert row.model is None
    assert row.prompt_tokens is None
    assert row.completion_tokens is None
    assert row.latency_ms is None
    assert row.cost_usd is None


def test_checkpoint_does_not_insert_saved_events_twice(monkeypatch):
    dossier = make_dossier(
        [
            {
                "kind": "llm_call",
                "data": {
                    "model": "albot-cheap",
                    "prompt_tokens": 1,
                    "completion_tokens": 2,
                    "duration_ms": 3,
                    "cost_usd": None,
                },
            }
        ]
    )
    session = FakeSession()

    run_checkpoint(monkeypatch, dossier, session)
    run_checkpoint(monkeypatch, dossier, session)

    assert len(session.rows) == 1
    assert session.transactions == 2  # each checkpoint still updates the run row
    assert dossier.saved == len(dossier.events) == 1


def test_llm_call_rows_and_run_row_share_one_transaction(monkeypatch):
    dossier = make_dossier(
        [
            {"kind": "step_started", "actor": "orchestrator"},
            {
                "kind": "llm_call",
                "data": {"model": "albot-cheap", "duration_ms": 5, "cost_usd": 0.002},
            },
            {"kind": "step_finished", "actor": "orchestrator"},
        ]
    )
    dossier.state.cost_usd = 0.002

    session = run_checkpoint(monkeypatch, dossier)

    assert session.transactions == 1
    assert [row.kind for row in session.rows] == ["step_started", "llm_call", "step_finished"]
    [statement] = session.statements  # the agent_runs UPDATE, in the same transaction
    assert statement.compile().params["cost_usd"] == Decimal("0.002")


def test_llm_call_model_longer_than_the_column_is_cut(monkeypatch):
    long_model = "provider/" + "x" * 80
    dossier = make_dossier(
        [
            {
                "kind": "llm_call",
                "data": {"alias": "albot-cheap", "model": long_model, "duration_ms": 1},
            },
        ]
    )

    row = run_checkpoint(monkeypatch, dossier).rows[0]

    assert row.model == long_model[:64]
    assert row.data["model"] == long_model  # the journal data keeps the full name


def test_checkpoint_of_a_lost_claim_writes_nothing(monkeypatch):
    dossier = make_dossier([{"kind": "step_finished"}])
    dossier.claim_id = "host-a:1:old-attempt"
    session = FakeSession(owned=False)

    with pytest.raises(ClaimLostError):
        run_checkpoint(monkeypatch, dossier, session)

    assert session.rows == [] and session.transactions == 0
    [statement] = session.statements
    where = str(statement.whereclause)
    assert "claimed_by" in where and "status" in where
    assert dossier.saved == 0


# ---- the assistant's chat message ----


def ranked_dossier(public_message) -> ContextDossier:
    dossier = ContextDossier(uuid4(), uuid4(), "test query")
    dossier.add("step_finished", "orchestrator", Step.PLAN, public_message="plan bitti")
    dossier.add("step_finished", "orchestrator", Step.RANK, public_message=public_message)
    dossier.add("run_completed", "orchestrator", Step.DONE)
    return dossier


def chat_messages(session) -> list[ChatMessage]:
    return [row for row in session.rows if isinstance(row, ChatMessage)]


@pytest.mark.parametrize(
    "public_message,expected",
    [
        ("İşte sana en uygun 2 laptop:", "İşte sana en uygun 2 laptop:"),
        (None, DEFAULT_ANSWER),  # a guard blocked it
    ],
)
def test_completed_run_writes_the_assistant_message(monkeypatch, public_message, expected):
    dossier = ranked_dossier(public_message)
    session = FakeSession(trigger_message_id=uuid4())

    run_checkpoint(monkeypatch, dossier, session, status=RunStatus.COMPLETED)

    [message] = chat_messages(session)
    assert message.role == MessageRole.ASSISTANT
    assert message.content == {"type": "text", "text": expected}
    assert message.sequence == 2
    assert message.meta == {"run_id": str(dossier.run_id)}
    assert session.locked == [dossier.session_id]
    assert session.transactions == 1  # together with the status and the journal


def test_answer_of_a_run_without_a_rank_step_is_the_default():
    assert ContextDossier(uuid4(), uuid4(), "test query").answer == DEFAULT_ANSWER


@pytest.mark.parametrize(
    "status,trigger_message_id",
    [
        (RunStatus.FAILED, uuid4()),  # a resume may still complete it
        (RunStatus.RUNNING, uuid4()),
        (RunStatus.COMPLETED, None),  # run-demo
    ],
)
def test_other_checkpoints_write_no_chat_message(monkeypatch, status, trigger_message_id):
    session = FakeSession(trigger_message_id=trigger_message_id)

    run_checkpoint(monkeypatch, ranked_dossier("bitti"), session, status=status)

    assert chat_messages(session) == [] and session.locked == []
