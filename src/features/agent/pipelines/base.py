"""Pipelines: the agent's single entry (ingress) and single exit (egress).

- ``IngressPipeline`` runs on the user's message before a run starts.
- ``EgressPipeline`` runs on everything sent to the user (progress messages and
  the final result).

A pipeline is an ordered list of guards. Each guard looks at the payload and
either lets it pass (optionally with a changed payload, e.g. masked text) or
blocks it with a reason. The pipeline stops at the first block.

How to add a new guard
----------------------
1. Create ``pipelines/guards/<your_guard>.py``::

       class MyGuard(Guard):
           name = "my_guard"

           async def check(self, payload: GuardPayload) -> GuardResult:
               if something_is_wrong(payload.text):
                   return GuardResult.block("Why it was blocked.")
               return GuardResult.ok()                       # unchanged
               # or: return GuardResult.ok(GuardPayload(text=new_text, metadata=payload.metadata))

2. Add ``MyGuard`` to ``INGRESS_GUARDS`` or ``EGRESS_GUARDS`` in
   ``registration.py``. The position in the list is the order it runs in.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import ClassVar


@dataclass
class GuardPayload:
    """The text going in or out of the agent, plus free-form metadata."""

    text: str
    metadata: dict = field(default_factory=dict)


@dataclass
class GuardResult:
    """Outcome of one guard. Use GuardResult.ok(...) or GuardResult.block(...)."""

    passed: bool
    payload: GuardPayload | None = None  # changed payload; None = keep the payload as it was
    reason: str | None = None  # why it was blocked

    @classmethod
    def ok(cls, payload: GuardPayload | None = None) -> "GuardResult":
        return cls(passed=True, payload=payload)

    @classmethod
    def block(cls, reason: str) -> "GuardResult":
        return cls(passed=False, reason=reason)


class Guard(ABC):
    """Base class for every guard."""

    name: ClassVar[str]

    @abstractmethod
    async def check(self, payload: GuardPayload) -> GuardResult: ...


@dataclass
class PipelineResult:
    """Outcome of a whole pipeline."""

    passed: bool
    payload: GuardPayload  # the final payload (after every guard that ran)
    reason: str | None = None  # set when blocked
    blocked_by: str | None = None  # name of the guard that blocked


class Pipeline:
    """Runs guards in list order and stops at the first block."""

    def __init__(self, guards: list[Guard]):
        self.guards = guards

    async def run(self, payload: GuardPayload) -> PipelineResult:
        for guard in self.guards:
            result = await guard.check(payload)
            if not result.passed:
                return PipelineResult(
                    passed=False, payload=payload, reason=result.reason, blocked_by=guard.name
                )
            if result.payload is not None:
                payload = result.payload
        return PipelineResult(passed=True, payload=payload)
