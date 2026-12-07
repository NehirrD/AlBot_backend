"""In-memory fakes for the queue tests: no database, no RabbitMQ, no LLM."""
from uuid import UUID, uuid4

from features.agent.facade import AgentFacade
from features.agent.internal.context_dossier import ContextDossier
from features.agent.internal.fsm import Step
from features.agent.models import JobStatus
from features.agent.pipelines.egress import EgressPipeline
from features.agent.pipelines.guards.max_length import MaxLengthGuard
from features.agent.pipelines.ingress import IngressPipeline


class FakeJob:
    def __init__(self, job_id: UUID, session_id: UUID, status: JobStatus = JobStatus.QUEUED):
        self.id = job_id
        self.session_id = session_id
        self.status = status
        self.last_error: str | None = None


class FakeRepository:
    """Mimics the AgentRepository methods the queue code uses."""

    def __init__(self, claim_succeeds: bool = True):
        self.claim_succeeds = claim_succeeds
        self.jobs: dict[UUID, FakeJob] = {}
        self.messages: dict[UUID, str] = {}
        self.claims: list[tuple[UUID, str, int]] = []
        self.released: list[tuple[UUID, str]] = []
        self.failed: list[tuple[UUID, str]] = []

    def add_job(self, status: JobStatus = JobStatus.QUEUED) -> UUID:
        job_id = uuid4()
        self.jobs[job_id] = FakeJob(job_id, uuid4(), status)
        return job_id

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


class FakeSessions:
    """Stands in for ensure_session: returns the given session id or a new one."""

    def __init__(self):
        self.calls: list[tuple[str, str | None, UUID | None]] = []

    async def __call__(self, sub: str, email: str | None, session_id: UUID | None) -> UUID:
        self.calls.append((sub, email, session_id))
        return session_id or uuid4()


def make_facade(repository=None, orchestrator=None, publisher=None, sessions=None,
                max_chars: int = 2000) -> AgentFacade:
    return AgentFacade(
        repository=repository or FakeRepository(),
        orchestrator=orchestrator or FakeOrchestrator(),
        ingress=IngressPipeline([MaxLengthGuard(max_chars=max_chars)]),
        egress=EgressPipeline([]),
        publisher=publisher or FakePublisher(),
        session_setup=sessions or FakeSessions(),
    )
