"""In-memory fakes for the agent tests: no database, no RabbitMQ, no Redis, no LLM."""
from contextlib import asynccontextmanager
from uuid import UUID, uuid4

from features.agent.facade import AgentFacade
from features.agent.internal.context_dossier import ContextDossier
from features.agent.internal.fsm import Step
from features.agent.models import JobStatus
from features.agent.pipelines.egress import EgressPipeline
from features.agent.pipelines.guards.max_length import MaxLengthGuard
from features.agent.pipelines.ingress import IngressPipeline
from datetime import datetime, timezone

class FakeJob:
    def __init__(self, job_id: UUID, session_id: UUID, status: JobStatus = JobStatus.QUEUED):
        self.id = job_id
        self.session_id = session_id
        self.status = status
        self.last_error: str | None = None
        # JobResponse fields, so HTTP tests can serialize a fake job
        self.current_step = "plan"
        self.replan_count = 0
        self.started_at = datetime.now(timezone.utc)
        self.finished_at = None


class FakeRepository:
    """Mimics the AgentRepository methods the queue code uses."""

    def __init__(self, claim_succeeds: bool = True):
        self.claim_succeeds = claim_succeeds
        self.jobs: dict[UUID, FakeJob] = {}
        self.messages: dict[UUID, str] = {}
        self.claims: list[tuple[UUID, str, int]] = []
        self.released: list[tuple[UUID, str]] = []
        self.failed: list[tuple[UUID, str]] = []
        self.owners: dict[UUID, str] = {}  # job id -> user sub
        self.journal: dict[UUID, list[dict]] = {}  # job id -> journal events
        self.log: list[str] = []  # call order, shared with FakeProgressBus in some tests

    def add_job(self, status: JobStatus = JobStatus.QUEUED, owner: str = "u1",
                journal: list[dict] | None = None) -> UUID:
        job_id = uuid4()
        self.jobs[job_id] = FakeJob(job_id, uuid4(), status)
        self.owners[job_id] = owner
        self.journal[job_id] = journal or []
        return job_id

    async def job_belongs_to(self, job_id: UUID, user_sub: str) -> bool:
        return self.owners.get(job_id) == user_sub

    async def events_after(self, job_id: UUID, seq: int) -> list[dict]:
        self.log.append("replay")
        return [e for e in self.journal.get(job_id, []) if e["seq"] > seq]

    async def create_queued_job(self, session_id: UUID, user_message: str) -> UUID:
        job_id = uuid4()
        self.jobs[job_id] = FakeJob(job_id, session_id)
        self.messages[job_id] = user_message
        return job_id

    async def claim_job(self, job_id: UUID, worker_id: str, lease_seconds: int) -> bool:
        self.claims.append((job_id, worker_id, lease_seconds))
        return job_id in self.jobs and self.claim_succeeds

    async def get_job(self, job_id: UUID):
        return self.jobs.get(job_id)

    async def load_dossier(self, job_id: UUID) -> ContextDossier | None:
        job = self.jobs.get(job_id)
        if job is None:
            return None
        dossier = ContextDossier(job_id=job_id, session_id=job.session_id,
                                 user_query=self.messages.get(job_id, "laptop"))
        dossier.add("user_message", "user", summary=dossier.user_query)
        dossier.saved = 1
        return dossier

    async def release_claim(self, job_id: UUID, worker_id: str) -> None:
        self.released.append((job_id, worker_id))

    async def fail_job(self, job_id: UUID, error: str) -> bool:
        self.failed.append((job_id, error))
        job = self.jobs.get(job_id)
        if job is None or job.status not in (JobStatus.QUEUED, JobStatus.RUNNING):
            return False
        job.status = JobStatus.FAILED
        job.last_error = error
        return True

    async def public_events(self, job_id: UUID) -> list:
        return []

    async def get_recommendations(self, job_id: UUID) -> list:
        return []


class FakeOrchestrator:
    """Records the runs it was asked to execute. Can be told to raise instead."""

    def __init__(self, error: Exception | None = None):
        self.error = error
        self.ran: list[UUID] = []

    async def run(self, dossier: ContextDossier, start: Step | None = None) -> Step:
        if self.error is not None:
            raise self.error
        self.ran.append(dossier.job_id)
        return Step.DONE


class FakePublisher:
    def __init__(self):
        self.published: list[UUID] = []

    async def publish(self, run_id: UUID) -> None:
        self.published.append(run_id)


class FakeProgressBus:
    """Stands in for RedisProgressBus.

    ``publish`` records events. ``subscribe`` yields the scripted ``live`` events
    (dicts, or None for an idle tick) and then stops.
    """

    def __init__(self, live: list[dict | None] | None = None, log: list[str] | None = None,
                 fail: bool = False):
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

    async def flush_events(self, dossier: ContextDossier) -> None:
        new_events = dossier.events[dossier.saved:]
        for event in new_events:
            self.log.append(f"journal:{event['seq']}")
            self.journal.append(dict(event))
        dossier.saved = len(dossier.events)

    async def update_job(self, job_id: UUID, **values) -> None:
        self.updates.append(values)

    async def save_recommendations(self, job_id: UUID, recs: list[dict]) -> None:
        self.recommendations = recs


class FakeSessions:
    """Stands in for ensure_session: returns the given session id or a new one."""

    def __init__(self):
        self.calls: list[tuple[str, str | None, UUID | None]] = []

    async def __call__(self, sub: str, email: str | None, session_id: UUID | None) -> UUID:
        self.calls.append((sub, email, session_id))
        return session_id or uuid4()


def make_facade(repository=None, orchestrator=None, publisher=None, sessions=None,
                max_chars: int = 2000, progress_bus=None) -> AgentFacade:
    return AgentFacade(
        repository=repository or FakeRepository(),
        orchestrator=orchestrator or FakeOrchestrator(),
        ingress=IngressPipeline([MaxLengthGuard(max_chars=max_chars)]),
        egress=EgressPipeline([]),
        publisher=publisher or FakePublisher(),
        session_setup=sessions or FakeSessions(),
        progress_bus=progress_bus or FakeProgressBus(),
    )
