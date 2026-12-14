import asyncio
from contextlib import asynccontextmanager
from decimal import Decimal
from uuid import uuid4

from features.agent.internal.context_dossier import ContextDossier
from features.agent.internal.repository import AgentRepository
from features.agent.models import ContextLog


class FakeSession:
    def __init__(self):
        self.rows = []
        self.commits = 0

    def add(self, row):
        self.rows.append(row)

    async def commit(self):
        self.commits += 1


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


def run_flush(monkeypatch, dossier):
    session = FakeSession()

    @asynccontextmanager
    async def session_context():
        yield session

    monkeypatch.setattr(
        "features.agent.internal.repository.SessionLocal", session_context
    )
    asyncio.run(AgentRepository().flush_events(dossier))
    return session


def test_flush_maps_llm_call_data_to_context_log_fields(monkeypatch):
    dossier = make_dossier([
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
    ])

    session = run_flush(monkeypatch, dossier)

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
    dossier = make_dossier([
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
    ])

    session = run_flush(monkeypatch, dossier)

    assert len(session.rows) == 2
    assert [row.seq for row in session.rows] == [1, 2]
    assert [row.model for row in session.rows] == ["albot-strong", "albot-strong"]
    assert [row.prompt_tokens for row in session.rows] == [80, 96]
    assert [row.latency_ms for row in session.rows] == [100, 140]


def test_missing_llm_usage_stays_none_and_cost_is_converted_to_decimal(monkeypatch):
    dossier = make_dossier([
        {
            "kind": "llm_call",
            "data": {
                "model": "albot-cheap",
                "duration_ms": 8,
                "cost_usd": 0.012345,
            },
        }
    ])

    session = run_flush(monkeypatch, dossier)

    row = session.rows[0]
    assert row.prompt_tokens is None
    assert row.completion_tokens is None
    assert row.cost_usd == Decimal("0.012345")


def test_non_llm_events_keep_existing_persistence_behavior(monkeypatch):
    event_data = {"filters": {"max_price": 50000}}
    dossier = make_dossier([{"kind": "step_finished", "data": event_data}])

    session = run_flush(monkeypatch, dossier)

    row = session.rows[0]
    assert row.kind == "step_finished"
    assert row.data == event_data
    assert row.model is None
    assert row.prompt_tokens is None
    assert row.completion_tokens is None
    assert row.latency_ms is None
    assert row.cost_usd is None


def test_flush_events_does_not_insert_saved_events_twice(monkeypatch):
    dossier = make_dossier([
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
    ])
    session = FakeSession()

    @asynccontextmanager
    async def session_context():
        yield session

    monkeypatch.setattr(
        "features.agent.internal.repository.SessionLocal", session_context
    )
    repository = AgentRepository()

    async def flush_twice():
        await repository.flush_events(dossier)
        await repository.flush_events(dossier)

    asyncio.run(flush_twice())

    assert len(session.rows) == 1
    assert session.commits == 1
    assert dossier.saved == len(dossier.events) == 1
