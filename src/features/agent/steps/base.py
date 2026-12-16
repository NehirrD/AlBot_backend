"""Steps: one step of an agent run = one file in this folder.

A step is one state of the agent's state machine (PLAN, COLLECT, VALIDATE,
RANK, ...). The orchestrator calls it, the step does its work and returns a
StepResult. Steps never call each other.

How to add a new step
---------------------
1. Add a member to the ``Step`` enum in ``internal/fsm.py`` and add its allowed
   transitions to ``TRANSITIONS`` (and ``DEFAULT_NEXT`` if it has a default
   next step).
2. Create ``steps/<your_step>.py`` with one class::

       class MyStep(BaseStep):
           name = Step.MY_STEP

           async def run(self, context_dossier, ctx, progress):
               filters = context_dossier.state.filters   # read earlier results from the snapshot
               ...
               return StepResult(data={...}, summary="...", public_message="...")

3. Add ``MyStep`` to the ``STEPS`` list in ``registration.py``.

Rules
-----
- Reach the outside world only through ``ctx`` (never import an
  adapter directly), so tests can plug in fakes.
- A step may run twice (after a crash the job resumes from the unfinished step),
  so it must be safe to repeat.
- ``data`` is written to the journal (``context_log``); keep it small.
- Set ``next`` only when you want to leave the default path; the FSM checks it.
"""

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from features.agent.internal.context_dossier import ContextDossier
from features.agent.internal.fsm import Step
from features.agent.internal.gateways import StepContext
from features.agent.internal.llm_client import LLMCallMetrics

ProgressEmitter = Callable[[str], Awaitable[None]]


@dataclass
class StepResult:
    """What a step returns to the orchestrator."""

    data: dict = field(default_factory=dict)  # saved to the journal; later steps read it
    summary: str = ""  # short internal note for logs and admins
    public_message: str | None = None  # progress text shown to the user (None = nothing)
    next: Step | None = None  # None = follow DEFAULT_NEXT in internal/fsm.py
    # one entry per LLM request; the orchestrator writes each as an llm_call journal row
    llm_calls: list[LLMCallMetrics] = field(default_factory=list)


class BaseStep(ABC):
    """Base class for every step. Set ``name`` and implement ``run``."""

    name: Step

    @abstractmethod
    async def run(
        self, context_dossier: ContextDossier, ctx: StepContext, progress: ProgressEmitter
    ) -> StepResult: ...
