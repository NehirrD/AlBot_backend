"""In-memory fakes for the outside world: no database, no RabbitMQ, no Redis, no LLM."""

import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import UUID, uuid4

from pydantic import BaseModel

from core.exceptions import ConflictError
from features.agent import registration
from features.agent.facade import AgentFacade
from features.agent.internal.context_dossier import ContextDossier
from features.agent.internal.fsm import Step
from features.agent.internal.gateways import FakeDataset, StepContext
from features.agent.internal.llm_client import LLMCallMetrics, LLMResult
from features.agent.internal.orchestrator import Orchestrator
from features.agent.internal.progress import RUN_FAILED, RUN_RESUMED
from features.agent.internal.prompts import (
    PLAN_SYSTEM_PROMPT,
    RANK_SYSTEM_PROMPT,
    REPLAN_SYSTEM_PROMPT,
)
from features.agent.internal.repository import CHAT_BUSY
from features.agent.models import RunStatus
from features.agent.pipelines.egress import EgressPipeline
from features.agent.pipelines.guards.max_length import MaxLengthGuard
from features.agent.pipelines.ingress import IngressPipeline
from tests.shared.data import make_dossier


def llm_call(alias: str, **overrides) -> LLMCallMetrics:
    """The metrics of one successful LLM request."""
    values = {
        "model": f"provider/{alias}",
        "prompt_tokens": 12,
        "completion_tokens": 6,
        "duration_ms": 34,
    }
    return LLMCallMetrics(alias=alias, **values | overrides)


class FakeLLM:
    """LLMClient stub (no network). ``ask_json`` answers PLAN, REPLAN and RANK requests
    by calling the ``plan`` / ``replan`` / ``rank`` hooks, which subclasses override.
    ``answers`` (schema -> value) returns a fixed value instead.
    Every request is recorded in ``requests`` and reported as one LLM call.
    """

    def __init__(self, cost_usd: float | None = None, answers: dict[type, BaseModel] | None = None):
        self.cost_usd = cost_usd
        self.answers = answers or {}
        self.requests: list[dict] = []

    async def plan(self, query: str) -> dict:
        return {
            "use_case": "gaming",
            "explanation": "Gaming needs a dedicated GPU.",
            "keywords": ["gaming laptop"],
            "requirements": {"min_ram_gb": 16, "gpu": "dedicated"},
            "max_price": 50000,
            "min_price": None,
        }

    async def rank(self, query: str, filters: dict, products: list[dict]) -> dict:
        return {
            "recommendations": [
                {"id": "2", "score": 90, "reason": "RTX 4050 within budget."},
                {"id": "1", "score": 80, "reason": "Cheaper RTX 3050."},
            ]
        }

    async def replan(self, query: str, filters: dict, passed: int, total: int) -> dict:
        return await FakeLLM.plan(self, query)

    async def ask_json(self, model, system, user, schema, temperature=None):
        self.requests.append(
            {
                "model": model,
                "system": system,
                "user": user,
                "schema": schema,
                "temperature": temperature,
            }
        )
        calls = [llm_call(model, cost_usd=self.cost_usd)]
        if schema in self.answers:
            return LLMResult(value=self.answers[schema], calls=calls)
        if system == REPLAN_SYSTEM_PROMPT:
            payload = json.loads(user)
            raw = await self.replan(
                payload["user_request"],
                payload["previous_filters"],
                payload["result"]["passed"],
                payload["result"]["total"],
            )
        elif system == PLAN_SYSTEM_PROMPT:
            raw = await self.plan(user)
        elif system == RANK_SYSTEM_PROMPT:
            payload = json.loads(user)
            raw = await self.rank(
                payload["user_request"],
                {"requirements": payload["requirements"]},
                payload["candidates"],
            )
        else:
            raise AssertionError(f"unexpected system prompt: {system[:40]}")
        return LLMResult(value=schema.model_validate(raw), calls=calls)


async def no_progress(message: str) -> None:
    """No-op progress emitter for tests that call a step directly."""


class FakeRun:
    def __init__(self, run_id: UUID, session_id: UUID, status: RunStatus = RunStatus.QUEUED):
        self.id = run_id
        self.session_id = session_id
        self.status = status
        self.last_error: str | None = None
        # RunResponse fields, so HTTP tests can serialize a fake job
        self.current_step = "plan"
        self.replan_count = 0
        self.started_at = datetime.now(UTC)
        self.finished_at = None


class FakeRepository:
    """Mimics the AgentRepository methods the queue code uses."""

    def __init__(self, claim_succeeds: bool = True):
        self.claim_succeeds = claim_succeeds
        self.runs: dict[UUID, FakeRun] = {}
        self.messages: dict[UUID, str] = {}
        self.chat_busy = False  # True: another run of the chat is active
        self.attempt = 0  # attempt_count of every run in here
        self.lease_ok = True  # answer of renew_lease; an exception is raised instead
        self.renewals = 0
        self.claims: list[tuple[UUID, str, int]] = []
        self.released: list[tuple[UUID, str | None]] = []
        self.failed: list[tuple[UUID, str]] = []
        self.owners: dict[UUID, str] = {}  # job id -> user sub
        self.journal: dict[UUID, list[dict]] = {}  # job id -> journal events
        self.log: list[str] = []  # call order, shared with FakeProgressBus in some tests

    def add_run(
        self,
        status: RunStatus = RunStatus.QUEUED,
        owner: str = "u1",
        journal: list[dict] | None = None,
    ) -> UUID:
        run_id = uuid4()
        self.runs[run_id] = FakeRun(run_id, uuid4(), status)
        self.owners[run_id] = owner
        self.journal[run_id] = journal or []
        return run_id

    async def run_belongs_to(self, run_id: UUID, user_sub: str) -> bool:
        return self.owners.get(run_id) == user_sub

    async def events_after(self, run_id: UUID, seq: int) -> list[dict]:
        self.log.append("replay")
        return [e for e in self.journal.get(run_id, []) if e["seq"] > seq]

    async def create_queued_run(
        self, session_id: UUID, user_message: str, queue_seconds: int
    ) -> UUID:
        if self.chat_busy:
            raise ConflictError(CHAT_BUSY)
        run_id = uuid4()
        self.runs[run_id] = FakeRun(run_id, session_id)
        self.messages[run_id] = user_message
        return run_id

    async def claim_run(self, run_id: UUID, claim_id: str, lease_seconds: int) -> int | None:
        self.claims.append((run_id, claim_id, lease_seconds))
        if run_id not in self.runs or not self.claim_succeeds:
            return None
        self.attempt += 1
        return self.attempt

    async def renew_lease(self, run_id: UUID, claim_id: str, lease_seconds: int) -> bool:
        self.renewals += 1
        if isinstance(self.lease_ok, Exception):
            raise self.lease_ok
        return self.lease_ok

    async def get_run(self, run_id: UUID):
        return self.runs.get(run_id)

    async def load_dossier(self, run_id: UUID) -> ContextDossier | None:
        job = self.runs.get(run_id)
        if job is None:
            return None
        dossier = make_dossier(
            self.messages.get(run_id, "laptop"), run_id=run_id, session_id=job.session_id
        )
        dossier.add("user_message", "user", summary=dossier.user_query)
        dossier.saved = 1
        return dossier

    async def release_claim(self, run_id: UUID, claim_id: str | None) -> None:
        self.released.append((run_id, claim_id))

    async def fail_run(self, run_id: UUID, error: str) -> dict | None:
        self.failed.append((run_id, error))
        job = self.runs.get(run_id)
        if job is None or job.status not in (RunStatus.QUEUED, RunStatus.RUNNING):
            return None
        job.status = RunStatus.FAILED
        job.last_error = error
        return {"seq": 9, "kind": RUN_FAILED, "step": "plan", "public_message": "failed"}

    async def requeue_stopped_run(
        self, run_id: UUID, public_message: str, queue_seconds: int
    ) -> dict | None:
        job = self.runs[run_id]
        if job.status in (RunStatus.QUEUED, RunStatus.RUNNING, RunStatus.COMPLETED):
            return None
        if self.chat_busy:
            raise ConflictError(CHAT_BUSY)
        job.status = RunStatus.QUEUED
        return {"seq": 10, "kind": RUN_RESUMED, "step": "plan", "public_message": public_message}

    async def public_events(self, run_id: UUID) -> list:
        return []

    async def get_recommendations(self, run_id: UUID) -> list:
        return []

    async def save_checkpoint(self, dossier: ContextDossier, **values) -> None:
        dossier.saved = len(dossier.events)


class FakeOrchestrator:
    """Records the runs it was asked to execute. Can be told to raise instead."""

    def __init__(self, error: Exception | None = None):
        self.error = error
        self.ran: list[UUID] = []

    async def run(self, dossier: ContextDossier, start: Step | None = None) -> Step:
        if self.error is not None:
            raise self.error
        self.ran.append(dossier.run_id)
        return Step.DONE


class FakePublisher:
    def __init__(self, error: Exception | None = None):
        self.error = error
        self.published: list[UUID] = []

    async def publish(self, run_id: UUID) -> None:
        if self.error is not None:
            raise self.error
        self.published.append(run_id)


class FakeProgressBus:
    """Stands in for RedisProgressBus.

    ``publish`` records events. ``subscribe`` yields the scripted ``live`` events
    (dicts, or None for an idle tick) and then stops.
    """

    def __init__(
        self,
        live: list[dict | None] | None = None,
        log: list[str] | None = None,
        fail: bool = False,
    ):
        self.live = live or []
        self.log = log if log is not None else []
        self.fail = fail
        self.published: list[tuple[UUID, dict]] = []

    async def publish(self, run_id: UUID, event: dict) -> None:
        if self.fail:
            raise ConnectionError("redis is down")
        self.log.append(f"publish:{event['seq']}")
        self.published.append((run_id, event))

    @asynccontextmanager
    async def subscribe(self, run_id: UUID):
        self.log.append("subscribe")

        async def listen():
            for event in self.live:
                yield event

        yield listen()


class JournalRepository:
    """Mimics what the Orchestrator writes: journal rows, run row, recommendations."""

    def __init__(self, log: list[str] | None = None):
        self.log = log if log is not None else []
        self.journal: list[dict] = []
        self.checkpoints: list[dict] = []  # one entry per save_checkpoint call
        self.recommendations: list[dict] = []

    async def save_checkpoint(self, dossier: ContextDossier, **values) -> None:
        new_events = dossier.events[dossier.saved :]
        for event in new_events:
            self.log.append(f"journal:{event['seq']}")
            self.journal.append(dict(event))
        self.checkpoints.append(
            {
                "current_step": None,
                "status": None,
                "last_error": None,
                "recommendations": None,
                **values,
                "events": [e["kind"] for e in new_events],
                "snapshot_step": dossier.state.current_step,
            }
        )
        if values.get("recommendations") is not None:
            self.recommendations = values["recommendations"]
        dossier.saved = len(dossier.events)


class FakeSessions:
    """Stands in for ensure_session: returns the given session id or a new one."""

    def __init__(self):
        self.calls: list[tuple[str, str | None, UUID | None]] = []

    async def __call__(self, sub: str, email: str | None, session_id: UUID | None) -> UUID:
        self.calls.append((sub, email, session_id))
        return session_id or uuid4()


def make_facade(
    repository=None,
    orchestrator=None,
    publisher=None,
    sessions=None,
    max_chars: int = 2000,
    progress_bus=None,
) -> AgentFacade:
    return AgentFacade(
        repository=repository or FakeRepository(),
        orchestrator=orchestrator or FakeOrchestrator(),
        ingress=IngressPipeline([MaxLengthGuard(max_chars=max_chars)]),
        egress=EgressPipeline([]),
        publisher=publisher or FakePublisher(),
        session_setup=sessions or FakeSessions(),
        progress_bus=progress_bus or FakeProgressBus(),
    )


def make_orchestrator(llm=None, repository=None, steps=None, output=None) -> Orchestrator:
    """The real orchestrator with the real steps, a fake LLM and the demo products."""
    return Orchestrator(
        steps or registration.build_steps(),
        StepContext(llm=llm or FakeLLM(), dataset=FakeDataset()),
        repository,
        output,
    )
