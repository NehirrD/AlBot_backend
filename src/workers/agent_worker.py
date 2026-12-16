"""agent_worker: consumes ``agent_runs`` and executes one agent run per message.

Start it from ``src`` (or with ``PYTHONPATH=src``)::

    faststream run workers.agent_worker:app

Run as many replicas as you like; each one takes one run at a time (prefetch 1).

What happens to a message (see docs/architecture.md, "RabbitMQ rules"):

| Situation                                   | Action                                   |
|---------------------------------------------|------------------------------------------|
| Run claimed and executed (done or failed)   | ack                                      |
| Claim failed: another worker holds the run, | ack, do nothing                          |
| or the run already finished                 |                                          |
| Permanent error: invalid payload, unknown   | mark the run failed (if it exists), ack  |
| run                                         |                                          |
| Transient error (DB down, network, ...)     | ``RejectMessage(requeue=True)``: retried |
| Delivered ``MAX_DELIVERIES`` times          | RabbitMQ moves it to ``agent_runs.dlq``  |
| Message on ``agent_runs.dlq``               | mark the run failed, ack                 |

Never nack: since RabbitMQ 4.3 a nack does not count as a delivery, so a poison
message would loop forever instead of reaching the dead-letter queue.

The logic lives in ``process_run_requested`` / ``process_dead_letter`` so tests
can call them with a fake facade. The two subscriber functions only add the
FastStream wiring.
"""

import logging
import os
import socket

from faststream import AckPolicy, FastStream
from faststream.exceptions import RejectMessage
from faststream.rabbit.annotations import RabbitMessage
from pydantic import ValidationError as PayloadError

from core.exceptions import ConflictError, NotFoundError, ValidationError
from core.rabbitmq import (
    AGENT_RUNS_DLQ,
    AGENT_RUNS_DLX,
    AGENT_RUNS_QUEUE,
    WORKER_CHANNEL,
    RunRequested,
    create_broker,
)
from core.redis import get_redis
from features.agent import registration
from features.agent.facade import AgentFacade

logger = logging.getLogger(__name__)

DEAD_LETTER_REASON = "dead-lettered after max deliveries"

# Errors that will fail again on every retry. Retrying them only wastes the
# delivery limit, so the run is marked failed and the message is acked.
PERMANENT_ERRORS = (NotFoundError, ValidationError, ConflictError)

# Creating the broker and the app does not connect; `faststream run` does that.
broker = create_broker()
app = FastStream(broker)

_facade: AgentFacade | None = None


def get_facade() -> AgentFacade:
    """The worker's facade, built once on first use through registration (no import-time work)."""
    global _facade
    if _facade is None:
        _facade = registration.build_agent_facade(broker=broker)
    return _facade


def worker_id() -> str:
    """Identifies this process in ``agent_runs.claimed_by``: hostname + pid."""
    return f"{socket.gethostname()}:{os.getpid()}"


@app.on_startup
async def build_dependencies() -> None:
    # Build the facade before consuming, so a configuration error stops the
    # worker at startup instead of failing (and retrying) every message.
    get_facade()


@app.after_shutdown
async def close_redis() -> None:
    # The orchestrator publishes live progress to Redis (connects lazily on first publish).
    await get_redis().aclose()


async def process_run_requested(raw: bytes, facade: AgentFacade, worker: str) -> None:
    """Handles one ``agent_runs`` message. Returning = ack; RejectMessage = retry later."""
    try:
        run_id = RunRequested.model_validate_json(raw).run_id
    except PayloadError:
        # No valid run id, so there is no run to mark. Retrying cannot fix the payload.
        logger.error("agent_runs: invalid payload, dropping it: %r", raw[:200])
        return

    try:
        final = await facade.execute_run(run_id, worker)
    except PERMANENT_ERRORS as e:
        logger.error("run=%s permanent error, not retrying: %s", run_id, e)
        await _mark_failed(facade, run_id, str(e))
        return
    except Exception as e:
        # Most likely the database or another service is briefly unavailable.
        # (Step errors do not get here: the orchestrator marks the run failed itself.)
        logger.exception("run=%s transient error, sending the message back to the queue", run_id)
        raise RejectMessage(requeue=True) from e

    if final is None:
        logger.info(
            "run=%s not claimed (another worker holds it, or it is finished); skipping", run_id
        )
    else:
        logger.info("run=%s finished at step=%s", run_id, final.value)


async def process_dead_letter(raw: bytes, facade: AgentFacade) -> None:
    """Handles one ``agent_runs.dlq`` message: the run ran out of deliveries."""
    try:
        run_id = RunRequested.model_validate_json(raw).run_id
    except PayloadError:
        logger.error("agent_runs.dlq: invalid payload, dropping it: %r", raw[:200])
        return
    logger.error("run=%s %s", run_id, DEAD_LETTER_REASON)
    await _mark_failed(facade, run_id, DEAD_LETTER_REASON)


async def _mark_failed(facade: AgentFacade, run_id, reason: str) -> None:
    """Marks the run failed (no-op if it does not exist or already finished).

    If even that fails, the database is probably down: retry the message later.
    """
    try:
        await facade.mark_run_failed(run_id, reason)
    except Exception as e:
        logger.exception("run=%s could not be marked failed, retrying later", run_id)
        raise RejectMessage(requeue=True) from e


# AckPolicy.REJECT_ON_ERROR: success -> ack, RejectMessage -> reject with its
# options. An exception we did not catch -> reject without requeue, which sends
# the message straight to the dead-letter queue. We never nack.
@broker.subscriber(AGENT_RUNS_QUEUE, channel=WORKER_CHANNEL, ack_policy=AckPolicy.REJECT_ON_ERROR)
async def on_run_requested(message: RabbitMessage) -> None:
    # We read the raw body ourselves (instead of a typed `RunRequested`
    # parameter) so an invalid payload is a permanent error we ack, not a
    # validation exception that FastStream would reject.
    await process_run_requested(message.body, get_facade(), worker_id())


# Binding the DLQ to the fanout DLX here also declares both, so the worker
# alone sets up the full topology.
@broker.subscriber(
    AGENT_RUNS_DLQ, AGENT_RUNS_DLX, channel=WORKER_CHANNEL, ack_policy=AckPolicy.REJECT_ON_ERROR
)
async def on_dead_letter(message: RabbitMessage) -> None:
    await process_dead_letter(message.body, get_facade())
