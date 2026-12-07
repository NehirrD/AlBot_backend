"""EgressPipeline: runs on everything sent to the user."""
from features.agent.pipelines.base import Pipeline


class EgressPipeline(Pipeline):
    """Checks (and may clean) progress messages and the final result before the user sees them.

    Guards come from ``EGRESS_GUARDS`` in ``registration.py``.
    Not wired yet: the orchestrator will call it when progress is streamed over SSE.
    """
