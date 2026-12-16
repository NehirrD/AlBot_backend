"""IngressPipeline: runs on the user's message before a run starts."""

from features.agent.pipelines.base import Pipeline


class IngressPipeline(Pipeline):
    """Checks (and may clean) the user's message. If it blocks, no run is started.

    Guards come from ``INGRESS_GUARDS`` in ``registration.py``.
    """
