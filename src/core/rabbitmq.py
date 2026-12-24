"""RabbitMQ: the queue topology, the message model and the publisher, in one place.

Both processes use this module:

- the API (``main.py``) connects the broker from ``get_broker()`` and only
  publishes ``RunRequested`` through ``RunPublisher``;
- the ``agent_worker`` creates its own broker with ``create_broker()`` and
  subscribes to ``AGENT_RUNS_QUEUE`` and ``AGENT_RUNS_DLQ``.

Why the queues look like this (see docs/architecture.md, "RabbitMQ rules"):

- ``agent_runs`` is a **quorum** queue. Quorum queues count how often a message
  was delivered. After ``MAX_DELIVERIES`` deliveries RabbitMQ stops retrying and
  moves the message to the dead-letter exchange. That is our protection against
  a "poison" message that crashes every worker.
- ``agent_runs.dlx`` (fanout) + ``agent_runs.dlq`` hold those dead messages. A
  small consumer in the worker marks the run ``failed``.
- To retry a message, raise ``RejectMessage(requeue=True)``. Never nack: since
  RabbitMQ 4.3 a nack does not increase the delivery count, so a poison message
  would loop forever and never reach the dead-letter queue.

Constructing a ``RabbitBroker`` does not open a connection. Only ``connect()`` /
``start()`` do, so importing this module is safe in tests.
"""

import asyncio
from functools import cache
from uuid import UUID

from faststream.rabbit import (
    Channel,
    ExchangeType,
    QueueType,
    RabbitBroker,
    RabbitExchange,
    RabbitQueue,
)
from pydantic import BaseModel

from core.config import settings

# How many times RabbitMQ delivers one message before dead-lettering it.
MAX_DELIVERIES = 5

AGENT_RUNS_DLX = RabbitExchange(
    "agent_runs.dlx",
    # fanout: every bound queue gets every dead message, no routing key needed
    type=ExchangeType.FANOUT,
    durable=True,
)

AGENT_RUNS_QUEUE = RabbitQueue(
    "agent_runs",
    queue_type=QueueType.QUORUM,
    durable=True,
    arguments={
        "x-delivery-limit": MAX_DELIVERIES,
        "x-dead-letter-exchange": AGENT_RUNS_DLX.name,
    },
)

AGENT_RUNS_DLQ = RabbitQueue("agent_runs.dlq", durable=True)

# How long a stopping worker waits for its current run. docker-compose.yml gives the
# container a little longer (stop_grace_period) before it kills the process.
GRACEFUL_TIMEOUT_SECONDS = 30

# While RabbitMQ is down, aio-pika waits for the reconnect without a limit. A publish
# happens inside an HTTP request, so it must give up.
PUBLISH_TIMEOUT_SECONDS = 5

# Prefetch 1: a worker holds at most one unacknowledged run at a time. A run is
# long (minutes), so we do not want one busy worker to sit on queued runs that
# an idle worker could take.
WORKER_CHANNEL = Channel(prefetch_count=1)


class RunRequested(BaseModel):
    """The only message on ``agent_runs``. Everything else is read from PostgreSQL."""

    run_id: UUID


def create_broker() -> RabbitBroker:
    """A new, not yet connected broker."""
    return RabbitBroker(settings.RABBITMQ_URL, graceful_timeout=GRACEFUL_TIMEOUT_SECONDS)


@cache
def get_broker() -> RabbitBroker:
    """The API process's single broker. ``main.py`` connects and stops it."""
    return create_broker()


async def declare_topology(broker: RabbitBroker) -> None:
    """Declares the queues and the dead-letter exchange. Safe to call many times.

    The worker's subscribers declare the same objects when they start. The API
    calls this too, so a message published before any worker has started is not
    dropped because the queue does not exist yet.
    """
    await broker.declare_queue(AGENT_RUNS_QUEUE)
    dlx = await broker.declare_exchange(AGENT_RUNS_DLX)
    dlq = await broker.declare_queue(AGENT_RUNS_DLQ)
    await dlq.bind(dlx)


class RunPublisher:
    """Publishes ``RunRequested`` messages: new runs (API) and lost runs (the worker's sweep)."""

    def __init__(self, broker: RabbitBroker):
        self.broker = broker

    async def publish(self, run_id: UUID) -> None:
        async with asyncio.timeout(PUBLISH_TIMEOUT_SECONDS):
            await self.broker.publish(
                RunRequested(run_id=run_id),
                queue=AGENT_RUNS_QUEUE,
                # survive a RabbitMQ restart (quorum queues store messages on disk anyway)
                persist=True,
            )
