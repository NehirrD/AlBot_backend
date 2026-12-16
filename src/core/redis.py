"""Redis: one shared async client per process.

Redis is used only for live fan-out of run progress (pub/sub). It is never the
source of truth: every event is stored in ``context_log`` first.

Creating the client does not connect; the first command does. So importing
this module and calling ``get_redis()`` is safe in tests.
"""

from functools import cache

from redis.asyncio import Redis

from core.config import settings


@cache
def get_redis() -> Redis:
    """The process's single Redis client (it holds a connection pool)."""
    return Redis.from_url(settings.REDIS_URL, decode_responses=True)
