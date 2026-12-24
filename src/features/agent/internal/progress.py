"""Live run progress: which journal events the user sees, and how replay and live events are merged.

The whole flow (see docs/architecture.md, "Live progress")::

    worker:  step result -> EgressPipeline -> context_log (journal, gives seq)
             -> Redis "run:{id}:events"
    API SSE: subscribe to Redis -> replay context_log (seq > Last-Event-ID)
             -> live events, skip seen seq

Everything in this file is plain Python (no Redis, no database), so it is easy to test.
The Redis side lives in ``progress_bus.py``.
"""

from collections.abc import AsyncIterator, Iterable
from uuid import UUID

# Journal kinds the orchestrator writes when a run ends. Their SSE events close the stream.
RUN_COMPLETED = "run_completed"
RUN_FAILED = "run_failed"
# Written when the user restarts a failed run.
RUN_RESUMED = "run_resumed"

# SSE event names (docs/api-contract.md, section 5).
PROGRESS = "progress"
RESULT = "result"
FAILED = "failed"
TERMINAL_EVENTS = {RESULT, FAILED}

# Shown to the user when a run fails. Internal error text is never sent to the user.
DEFAULT_FAILED_REASON = "Bir sorun oluştu. Lütfen birkaç dakika sonra tekrar dene."


def to_public_event(journal_event: dict, run_id: UUID) -> dict | None:
    """Turns one journal event into the event the user sees, or None for an internal event.

    Shape: ``{"seq": 3, "event": "progress", "data": {...}}``.
    The worker publishes exactly this to Redis, and the SSE replay builds exactly
    this from ``context_log``, so a replayed event and a live event are identical.
    """
    seq = journal_event["seq"]
    kind = journal_event["kind"]
    message = journal_event.get("public_message")

    if kind == RUN_COMPLETED:
        return {"seq": seq, "event": RESULT, "data": {"run_id": str(run_id)}}
    if kind == RUN_FAILED:
        return {"seq": seq, "event": FAILED, "data": {"reason": message or DEFAULT_FAILED_REASON}}
    if message:
        data = {"seq": seq, "step": journal_event.get("step"), "message": message}
        return {"seq": seq, "event": PROGRESS, "data": data}
    return None  # internal event (step_started, error, ...): never sent


async def replay_then_live(
    replay: Iterable[dict], live: AsyncIterator[dict | None], last_seq: int, run_finished: bool
) -> AsyncIterator[dict | None]:
    """Yields the events a client has not seen yet: first the replay, then live ones.

    - ``replay``: public events read from ``context_log``, in seq order.
    - ``live``: public events from Redis. ``None`` means "nothing arrived for a
      while"; it is passed on so the caller can send a keep-alive ping.
    - ``last_seq``: the last seq the client already has (``Last-Event-ID``, 0 = none).
    - ``run_finished``: the run had already ended before the replay was read, so
      the replay holds everything; stop after it instead of waiting for live events.

    The caller must subscribe to ``live`` BEFORE reading ``replay``. Then an event
    can show up in both (written to the journal and published during the replay
    read), but never in neither. Duplicates are dropped here by seq.
    Stops right after the first terminal event (result / failed).
    """
    replay = list(replay)
    for i, event in enumerate(replay):
        if event["seq"] <= last_seq:
            continue
        # If more events follow, this terminal event is stale: the run was restarted.
        if event["event"] in TERMINAL_EVENTS and i < len(replay) - 1:
            continue
        last_seq = event["seq"]
        yield event
        if event["event"] in TERMINAL_EVENTS:
            return
    if run_finished:
        return

    async for event in live:
        if event is None:
            yield None  # idle: let the caller send a ping
            continue
        if event["seq"] <= last_seq:
            continue  # already sent during the replay
        last_seq = event["seq"]
        yield event
        if event["event"] in TERMINAL_EVENTS:
            return
