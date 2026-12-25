"""In-memory fakes for the agent tests: no database, no RabbitMQ, no Redis, no LLM."""

from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import UUID, uuid4

from core.exceptions import ConflictError
from features.agent.facade import AgentFacade
from features.agent.internal.context_dossier import ContextDossier
from features.agent.internal.fsm import Step
from features.agent.internal.progress import RUN_FAILED, RUN_RESUMED
from features.agent.internal.repository import CHAT_BUSY
from features.agent.models import RunStatus
from features.agent.pipelines.egress import EgressPipeline
from features.agent.pipelines.guards.max_length import MaxLengthGuard
from features.agent.pipelines.ingress import IngressPipeline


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
        dossier = ContextDossier(
            run_id=run_id, session_id=job.session_id, user_query=self.messages.get(run_id, "laptop")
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
        self.updates: list[dict] = []
        self.recommendations: list[dict] = []

    async def save_checkpoint(self, dossier: ContextDossier, **values) -> None:
        for event in dossier.events[dossier.saved :]:
            self.log.append(f"journal:{event['seq']}")
            self.journal.append(dict(event))
        self.updates.append(values)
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
