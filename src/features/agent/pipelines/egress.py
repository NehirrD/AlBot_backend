"""EgressPipeline: runs on everything sent to the user."""

from features.agent.pipelines.base import Pipeline


class EgressPipeline(Pipeline):
    """Checks (and may clean) progress messages and the final result before the user sees them.

    Guards come from ``EGRESS_GUARDS`` in ``registration.py``.
    The orchestrator runs it through ``internal/run_output.py`` before anything is
    written to the journal or published to Redis.
    """
