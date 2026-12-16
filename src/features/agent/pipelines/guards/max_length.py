"""Ingress guard: rejects messages that are too long."""

from features.agent.pipelines.base import Guard, GuardPayload, GuardResult


class MaxLengthGuard(Guard):
    name = "max_length"

    def __init__(self, max_chars: int = 2000):
        self.max_chars = max_chars

    async def check(self, payload: GuardPayload) -> GuardResult:
        if len(payload.text) > self.max_chars:
            return GuardResult.block(
                f"Message is too long ({len(payload.text)} characters, "
                f"the limit is {self.max_chars})."
            )
        return GuardResult.ok()
