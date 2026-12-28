from dataclasses import dataclass, field
from uuid import UUID

from features.agent.internal.fsm import Step
from features.agent.internal.run_state import RunState

# The assistant's chat message when RANK has no text to show (e.g. a guard blocked it).
DEFAULT_ANSWER = "Aramanı tamamladım."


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
    # Older chat messages (oldest first). Read from the database, not saved in the snapshot.
    history: list[dict] = field(default_factory=list)

    @property
    def round(self) -> int:
        return self.state.round

    @property
    def answer(self) -> str:
        """The assistant's chat message: what the last finished RANK step told the user.

        Read from the journal, so it is egress-checked and also there after a crash.
        """
        for event in reversed(self.events):
            if event["kind"] == "step_finished" and event["step"] == Step.RANK:
                return event["public_message"] or DEFAULT_ANSWER
        return DEFAULT_ANSWER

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
