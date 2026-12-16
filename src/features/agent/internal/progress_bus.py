"""ProgressBus: live fan-out of run events through Redis pub/sub.

The worker publishes each public event of a run to the channel ``run:{run_id}:events``.
Every open SSE connection for that run subscribes to the same channel.

Redis pub/sub keeps nothing: a client that is not subscribed at the moment of
publishing never gets that message. That is fine, because the journal
(``context_log``) is the source of truth and the SSE endpoint replays it first.

Tests use a fake with the same two methods (see ``tests/agent/fakes.py``).
"""

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

import anyio
from redis.asyncio import Redis
from redis.asyncio.client import PubSub

# If no event arrives for this long, the subscriber yields None so the SSE
# endpoint can send a ": ping" comment and keep the connection open.
IDLE_SECONDS = 15.0


def run_channel(run_id: UUID) -> str:
    return f"run:{run_id}:events"


class RedisProgressBus:
    def __init__(self, redis: Redis, idle_seconds: float = IDLE_SECONDS):
        self.redis = redis
        self.idle_seconds = idle_seconds

    async def publish(self, run_id: UUID, event: dict) -> None:
        """Sends one public event (see ``progress.to_public_event``) to everyone watching
        the run.
        """
        await self.redis.publish(run_channel(run_id), json.dumps(event, ensure_ascii=False))

    @asynccontextmanager
    async def subscribe(self, run_id: UUID) -> AsyncIterator[AsyncIterator[dict | None]]:
        """Subscribes to the run's channel and gives back an iterator of its events.

        Usage::

            async with bus.subscribe(run_id) as live:
                async for event in live:   # dict, or None when idle
                    ...
        """
        pubsub = self.redis.pubsub()
        await pubsub.subscribe(run_channel(run_id))
        # Wait for Redis to confirm the subscription. From here on nothing
        # published to the channel can be missed, so the caller may now replay.
        await pubsub.get_message(timeout=self.idle_seconds)
        try:
            yield self._listen(pubsub)
        finally:
            # The client may have disconnected (the request is being cancelled).
            # Shield the cleanup so the Redis connection is always released.
            with anyio.CancelScope(shield=True):
                await pubsub.unsubscribe()
                await pubsub.aclose()

    async def _listen(self, pubsub: PubSub) -> AsyncIterator[dict | None]:
        while True:
            message = await pubsub.get_message(
                ignore_subscribe_messages=True, timeout=self.idle_seconds
            )
            yield json.loads(message["data"]) if message else None
