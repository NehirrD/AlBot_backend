from dataclasses import dataclass, field
from uuid import UUID

from features.agent.internal.fsm import Step
from features.agent.internal.run_state import RunState


@dataclass
class ContextDossier:
    run_id: UUID  # agent_run.id
    session_id: UUID  # chat_session.id
    user_query: str
    state: RunState = field(default_factory=RunState)  # snapshot
    events: list[dict] = field(default_factory=list)  # context_log
    saved: int = 0  # number of events already written to the DB
    # agent_runs.claimed_by of the worker attempt that runs this; None = no claim (run-demo)
    claim_id: str | None = None

    @property
    def round(self) -> int:
        return self.state.round

    def add(
        self,
        kind: str,
        actor: str,
        step: Step | None = None,
        summary: str = "",
        public_message: str | None = None,
        data: dict | None = None,
    ) -> None:
        self.events.append(
            {
                "seq": len(self.events) + 1,
                "kind": kind,
                "actor": actor,
                "step": step.value if step else None,
                "replan_round": self.round,
                "summary": summary,
                "public_message": public_message,
                "data": data or {},
            }
        )
