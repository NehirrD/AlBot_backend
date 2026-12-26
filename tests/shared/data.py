"""Test data with sensible defaults. A test passes only the fields it is about."""

from uuid import UUID, uuid4

from features.agent.internal.context_dossier import ContextDossier
from features.agent.internal.run_state import RunState


def make_dossier(
    query: str = "gaming laptop under 50000 TL",
    *,
    run_id: UUID | None = None,
    session_id: UUID | None = None,
    state: RunState | None = None,
) -> ContextDossier:
    """The in-memory state of a run that has not started yet."""
    return ContextDossier(
        run_id=run_id or uuid4(),
        session_id=session_id or uuid4(),
        user_query=query,
        state=state or RunState(),
    )
