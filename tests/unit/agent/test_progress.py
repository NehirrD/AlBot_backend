"""Live progress building blocks: public events, replay + live merge, SSE frames.

No Redis, no DB.
"""

import asyncio
import json
from uuid import uuid4

from features.agent.internal.progress import (
    DEFAULT_FAILED_REASON,
    replay_then_live,
    to_public_event,
)
from features.agent.internal.progress_bus import RedisProgressBus, run_channel
from features.agent.router import format_sse, parse_last_event_id

RUN_ID = uuid4()


def progress(seq: int) -> dict:
    return {
        "seq": seq,
        "event": "progress",
        "data": {"seq": seq, "step": "plan", "message": f"m{seq}"},
    }


def result(seq: int) -> dict:
    return {"seq": seq, "event": "result", "data": {"run_id": str(RUN_ID)}}


async def as_live(events):
    for event in events:
        yield event


def collect(replay, live, last_seq=0, run_finished=False) -> list:
    async def run():
        return [e async for e in replay_then_live(replay, as_live(live), last_seq, run_finished)]

    return asyncio.run(run())


# --- to_public_event ---------------------------------------------------------


def test_journal_event_with_public_message_becomes_progress():
    event = {
        "seq": 3,
        "kind": "step_finished",
        "step": "collect",
        "public_message": "6 laptop buldum",
    }
    assert to_public_event(event, RUN_ID) == {
        "seq": 3,
        "event": "progress",
        "data": {"seq": 3, "step": "collect", "message": "6 laptop buldum"},
    }


def test_internal_journal_events_are_not_public():
    for kind in ("user_message", "step_started", "error"):
        assert (
            to_public_event({"seq": 1, "kind": kind, "step": None, "public_message": None}, RUN_ID)
            is None
        )


def test_terminal_journal_events():
    completed = to_public_event(
        {"seq": 9, "kind": "run_completed", "step": "done", "public_message": None}, RUN_ID
    )
    assert completed == {"seq": 9, "event": "result", "data": {"run_id": str(RUN_ID)}}

    # A failed event always has a reason, even if egress blocked the message.
    failed = to_public_event(
        {"seq": 9, "kind": "run_failed", "step": "failed", "public_message": None}, RUN_ID
    )
    assert failed == {"seq": 9, "event": "failed", "data": {"reason": DEFAULT_FAILED_REASON}}


# --- replay_then_live --------------------------------------------------------


def test_replay_then_live_drops_duplicates_and_stops_at_terminal_event():
    replay = [progress(2), progress(4)]
    live = [
        progress(4),
        progress(6),
        None,
        result(8),
        progress(10),
    ]  # 4 is a duplicate; 10 comes after the end

    events = collect(replay, live)

    assert [e["seq"] if e else None for e in events] == [2, 4, 6, None, 8]


def test_last_event_id_skips_what_the_client_already_has():
    events = collect([progress(2), progress(4), progress(6)], [progress(6), result(7)], last_seq=4)
    assert [e["seq"] for e in events] == [6, 7]


def test_finished_run_stops_after_replay_without_waiting_for_live():
    events = collect([progress(2)], [progress(3)], run_finished=True)
    assert [e["seq"] for e in events] == [2]


def test_terminal_event_in_replay_closes_the_stream():
    events = collect([progress(2), result(3)], [progress(4)])
    assert [e["seq"] for e in events] == [2, 3]


# --- SSE frames and header ---------------------------------------------------


def test_format_sse():
    assert format_sse(progress(2)) == (
        'id: 2\nevent: progress\ndata: {"seq": 2, "step": "plan", "message": "m2"}\n\n'
    )
    assert format_sse(None) == ": ping\n\n"


def test_parse_last_event_id():
    assert parse_last_event_id(None) == 0
    assert parse_last_event_id("7") == 7
    assert parse_last_event_id("abc") == 0
    assert parse_last_event_id("-3") == 0


# --- RedisProgressBus.publish -----------------------------------------------


class RecordingRedis:
    def __init__(self):
        self.messages: list[tuple[str, str]] = []

    async def publish(self, channel: str, message: str) -> None:
        self.messages.append((channel, message))


def test_redis_bus_publishes_event_json_on_the_run_channel():
    redis = RecordingRedis()
    asyncio.run(RedisProgressBus(redis).publish(RUN_ID, progress(2)))

    [(channel, message)] = redis.messages
    assert channel == run_channel(RUN_ID) == f"run:{RUN_ID}:events"
    assert json.loads(message) == progress(2)
