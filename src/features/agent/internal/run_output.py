"""RunOutput: the run's single exit. Everything the user will see leaves the worker through here.

The orchestrator uses it in this order for every save (docs/architecture.md, section 5):

1. ``check_events()``: the EgressPipeline runs on every new public text, in place,
   BEFORE anything is stored. So the journal only ever holds checked text.
2. (the orchestrator writes the journal rows and the run row to PostgreSQL)
3. ``publish()``: the new public events go to Redis for live SSE.

The final result (recommendation reasons) goes through ``check_recommendations()``
before it is saved.
"""

import logging
from uuid import UUID

from features.agent.internal.progress import to_public_event
from features.agent.pipelines.base import GuardPayload
from features.agent.pipelines.egress import EgressPipeline

logger = logging.getLogger(__name__)


class RunOutput:
    def __init__(self, egress: EgressPipeline, bus=None):
        self.egress = egress
        self.bus = bus  # RedisProgressBus or a fake; None = no live progress (e.g. some tests)

    async def check_text(self, text: str) -> str | None:
        """Runs the egress pipeline.

        Returns the (maybe masked) text, or None if a guard blocked it.
        """
        result = await self.egress.run(GuardPayload(text=text))
        if not result.passed:
            logger.warning(
                "egress blocked a message (guard=%s): %s", result.blocked_by, result.reason
            )
            return None
        return result.payload.text

    async def check_events(self, events: list[dict]) -> None:
        """Checks the ``public_message`` of each journal event, in place.

        Blocked = not shown (None).
        """
        for event in events:
            if event.get("public_message"):
                event["public_message"] = await self.check_text(event["public_message"])

    async def check_recommendations(self, recs: list[dict]) -> list[dict]:
        """Returns copies of the recommendations with checked ``reason`` texts."""
        checked = []
        for rec in recs:
            rec = dict(rec)
            if rec.get("reason"):
                rec["reason"] = await self.check_text(rec["reason"])
            checked.append(rec)
        return checked

    async def publish(self, run_id: UUID, events: list[dict]) -> None:
        """Publishes the public ones among ``events`` (already checked and stored) to Redis.

        A Redis error never fails the run: the events are already in the journal,
        and a client that reconnects gets them from the replay.
        """
        if self.bus is None:
            return
        for event in events:
            public = to_public_event(event, run_id)
            if public is None:
                continue
            try:
                await self.bus.publish(run_id, public)
            except Exception:
                logger.exception(
                    "run=%s seq=%s could not publish progress to Redis", run_id, event["seq"]
                )
