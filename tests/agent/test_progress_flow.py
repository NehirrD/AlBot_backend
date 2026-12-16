"""The live progress flow end to end, with fakes instead of PostgreSQL and Redis.

Worker side: step result -> egress -> journal -> Redis publish.
API side:    ownership check -> subscribe -> replay -> live, as SSE frames.
"""

import asyncio
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from core.exceptions import NotFoundError
from features.agent import registration
from features.agent.internal.context_dossier import ContextDossier
from features.agent.internal.fsm import Step
from features.agent.internal.gateways import StepContext, FakeDataset
from features.agent.internal.orchestrator import Orchestrator
from features.agent.internal.run_output import RunOutput
from features.agent.models import RunStatus
from features.agent.pipelines.guards.banned_words import WORD_MASK
from features.agent.pipelines.guards.pii_masking import EMAIL_MASK
from features.auth.dependencies import CurrentUser, get_current_user
from tests.agent.fakes import FakeProgressBus, FakeRepository, JournalRepository, make_facade
from tests.agent.test_orchestrator_smoke import FakeLLM
from features.agent.internal.progress import replay_then_live


class LeakyLLM(FakeLLM):
    """Puts an e-mail address and a banned word into user-facing text."""

    async def plan(self, query: str) -> dict:
        raw = await super().plan(query)
        raw["explanation"] = "Aptal soru değil, yaz: ali@example.com."
        return raw

    async def rank(self, query: str, filters: dict, products: list[dict]) -> dict:
        return {
            "recommendations": [{"id": "2", "score": 90, "reason": "Satıcı: satici@example.com"}]
        }


def run_orchestrator(bus: FakeProgressBus, log: list[str]) -> tuple[JournalRepository, Step]:
    repository = JournalRepository(log)
    output = RunOutput(registration.build_egress_pipeline(), bus)
    steps = registration.build_steps()
    orchestrator = Orchestrator(
        steps, StepContext(llm=LeakyLLM(), dataset=FakeDataset()), repository, output
    )
    dossier = ContextDossier(run_id=uuid4(), session_id=uuid4(), user_query="laptop")
    return repository, asyncio.run(orchestrator.run(dossier))


# --- worker side -------------------------------------------------------------


def test_progress_is_masked_then_journaled_then_published():
    log: list[str] = []
    bus = FakeProgressBus(log=log)

    repository, final = run_orchestrator(bus, log)

    assert final == Step.DONE
    published = [event for _, event in bus.published]

    # Masked text only, both in the journal and on Redis.
    journal_messages = [e["public_message"] for e in repository.journal if e["public_message"]]
    published_messages = [e["data"]["message"] for e in published if e["event"] == "progress"]
    assert journal_messages == published_messages
    plan_message = published_messages[1]
    assert "ali@example.com" not in plan_message and EMAIL_MASK in plan_message
    assert "Aptal" not in plan_message and WORD_MASK in plan_message

    # Every published event was journaled first.
    for event in published:
        assert log.index(f"journal:{event['seq']}") < log.index(f"publish:{event['seq']}")

    # seq only goes up, and the stream ends with exactly one result event.
    seqs = [e["seq"] for e in published]
    assert seqs == sorted(seqs)
    assert published[-1]["event"] == "result"
    assert [e["event"] for e in published].count("result") == 1


def test_final_result_goes_through_egress():
    repository, _ = run_orchestrator(FakeProgressBus(), [])
    [rec] = repository.recommendations
    assert rec["reason"] == f"Satıcı: {EMAIL_MASK}"


def test_redis_down_does_not_fail_the_run():
    repository, final = run_orchestrator(FakeProgressBus(fail=True), [])
    assert final == Step.DONE
    assert repository.journal[-1]["kind"] == "run_completed"  # the journal still has everything


# --- API side ----------------------------------------------------------------


def journal_row(seq: int, kind: str, message: str | None = None) -> dict:
    return {"seq": seq, "kind": kind, "step": "plan", "public_message": message}


def stream(facade, run_id, user_sub="u1", last_seq=0) -> list:
    async def run():
        events = await facade.open_run_events(run_id, user_sub, last_seq)
        return [e async for e in events]

    return asyncio.run(run())


def test_other_users_run_is_not_found():
    repository = FakeRepository()
    run_id = repository.add_run(owner="someone-else")

    with pytest.raises(NotFoundError):
        stream(make_facade(repository=repository), run_id)
    with pytest.raises(NotFoundError):
        stream(make_facade(repository=repository), uuid4())


def test_subscribes_before_replay_and_merges_without_duplicates():
    repository = FakeRepository()
    run_id = repository.add_run(
        status=RunStatus.RUNNING,
        journal=[
            journal_row(1, "user_message"),
            journal_row(2, "step_finished", "plan bitti"),
            journal_row(3, "step_started"),
            journal_row(4, "step_finished", "collect bitti"),
        ],
    )
    # Redis delivers seq 4 again (published while we read the replay), then new events.
    bus = FakeProgressBus(
        log=repository.log,
        live=[
            {
                "seq": 4,
                "event": "progress",
                "data": {"seq": 4, "step": "collect", "message": "collect bitti"},
            },
            {
                "seq": 6,
                "event": "progress",
                "data": {"seq": 6, "step": "rank", "message": "rank bitti"},
            },
            {"seq": 7, "event": "result", "data": {"run_id": str(run_id)}},
        ],
    )

    events = stream(make_facade(repository=repository, progress_bus=bus), run_id, last_seq=1)

    assert repository.log[:2] == ["subscribe", "replay"]
    assert [(e["seq"], e["event"]) for e in events] == [
        (2, "progress"),
        (4, "progress"),
        (6, "progress"),
        (7, "result"),
    ]


def test_sse_endpoint_replays_a_finished_run_and_closes():
    import main

    repository = FakeRepository()
    run_id = repository.add_run(
        status=RunStatus.COMPLETED,
        journal=[
            journal_row(2, "step_finished", "plan bitti"),
            journal_row(4, "step_finished", "collect bitti"),
            journal_row(5, "run_completed"),
        ],
    )
    facade = make_facade(repository=repository)
    main.app.dependency_overrides[get_current_user] = lambda: CurrentUser("u1", None, {"user"})
    main.app.dependency_overrides[registration.get_agent_facade] = lambda: facade
    try:
        client = TestClient(main.app)
        response = client.get(f"/agent/runs/{run_id}/events", headers={"Last-Event-ID": "2"})
        missing = client.get(f"/agent/runs/{uuid4()}/events")
    finally:
        main.app.dependency_overrides.clear()

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.text == (
        'id: 4\nevent: progress\ndata: {"seq": 4, "step": "plan", "message": "collect bitti"}\n\n'
        f'id: 5\nevent: result\ndata: {{"run_id": "{run_id}"}}\n\n'
    )
    assert missing.status_code == 404


def test_old_failed_event_does_not_close_a_restarted_run():
    replay = [
        {"seq": 2, "event": "progress", "data": {}},
        {"seq": 3, "event": "failed", "data": {}},
        {"seq": 4, "event": "progress", "data": {}},  # run_resumed
    ]

    async def live():
        yield {"seq": 5, "event": "result", "data": {}}

    async def collect():
        return [e async for e in replay_then_live(replay, live(), 0, False)]

    assert [e["seq"] for e in asyncio.run(collect())] == [2, 4, 5]


def test_failed_event_at_the_end_still_closes_the_stream():
    replay = [
        {"seq": 2, "event": "progress", "data": {}},
        {"seq": 3, "event": "failed", "data": {}},
    ]

    async def live():
        yield {"seq": 9, "event": "progress", "data": {}}

    async def collect():
        return [e async for e in replay_then_live(replay, live(), 0, True)]

    assert [e["seq"] for e in asyncio.run(collect())] == [2, 3]


def test_step_emits_progress_before_it_finishes():
    log: list[str] = []
    bus = FakeProgressBus(log=log)
    repository, final = run_orchestrator(bus, log)

    assert final == Step.DONE
    plan_msgs = [e for e in repository.journal if e["step"] == "plan" and e["public_message"]]
    assert plan_msgs[0]["kind"] == "step_progress"
    assert plan_msgs[-1]["kind"] == "step_finished"
    assert plan_msgs[0]["seq"] < plan_msgs[-1]["seq"]

    # an in-step message also goes to the journal first, then to Redis
    seq = plan_msgs[0]["seq"]
    assert log.index(f"journal:{seq}") < log.index(f"publish:{seq}")


class ResumeRepository(FakeRepository):
    """FakeRepository that records checkpoints like JournalRepository does."""

    def __init__(self):
        super().__init__()
        self.checkpoints: list[dict] = []

    async def save_checkpoint(self, dossier: ContextDossier, **values) -> None:
        for event in dossier.events[dossier.saved :]:
            self.log.append(f"journal:{event['seq']}")
        kinds = [e["kind"] for e in dossier.events[dossier.saved :]]
        self.checkpoints.append({"kinds": kinds, **values})
        dossier.saved = len(dossier.events)

    async def save_recommendations(self, run_id, recs: list[dict]) -> None:
        pass


def test_resume_writes_run_resumed_through_egress_journal_and_redis():
    repository = ResumeRepository()
    run_id = repository.add_run(status=RunStatus.FAILED)
    bus = FakeProgressBus(log=repository.log)
    orchestrator = Orchestrator(
        registration.build_steps(),
        StepContext(llm=FakeLLM(), dataset=FakeDataset()),
        repository,
        RunOutput(registration.build_egress_pipeline(), bus),
    )
    facade = make_facade(repository=repository, orchestrator=orchestrator, progress_bus=bus)

    result = asyncio.run(facade.resume_run(run_id, "u1"))

    assert result["final_step"] == Step.DONE
    first = repository.checkpoints[0]
    assert first["kinds"] == ["run_resumed"]
    assert first["status"] == RunStatus.RUNNING  # this save also clears last_error / finished_at
    resumed = bus.published[0][1]
    assert resumed["event"] == "progress"
    assert resumed["data"]["message"] == "Arama yeniden başlatıldı."
    log = repository.log
    assert log.index(f"journal:{resumed['seq']}") < log.index(f"publish:{resumed['seq']}")
