"""Composition root of the agent feature.

Every extension (step, tool, category, guard) is registered here, in an
explicit list. Adding one = one new file + one line in the right list below.
There is no folder scanning or auto-discovery on purpose: what runs is exactly
what you see here.

Nothing is created at import time. Objects are built by the ``build_*``
functions, and the router gets the facade through ``get_agent_facade()``.
"""
from functools import cache

from faststream.rabbit import RabbitBroker

from adapters.llm.factory import create_llm_adapter
from adapters.searxng.searxng_adapter import SearxngAdapter
from core.rabbitmq import RunPublisher, get_broker
from features.agent.categories.base import CategoryProfile
from features.agent.categories.laptop import LaptopProfile
from features.agent.facade import AgentFacade
from features.agent.internal.gateways import ContextToolBox, FakeDataset, RealLLM
from features.agent.internal.orchestrator import Orchestrator
from features.agent.internal.repository import AgentRepository
from features.agent.internal.tool_box import ToolBox
from features.agent.pipelines.base import Guard
from features.agent.pipelines.egress import EgressPipeline
from features.agent.pipelines.guards.banned_words import BannedWordsGuard
from features.agent.pipelines.guards.max_length import MaxLengthGuard
from features.agent.pipelines.guards.pii_masking import PiiMaskingGuard
from features.agent.pipelines.ingress import IngressPipeline
from features.agent.steps.base import BaseStep
from features.agent.steps.collect import CollectStep
from features.agent.steps.plan import PlanStep
from features.agent.steps.rank import RankStep
from features.agent.steps.validate import ValidateStep
from features.agent.tools.base import BaseTool, ToolContext
from features.agent.tools.web_search import WebSearchTool

# Listed in the usual run order for readers; the FSM in internal/fsm.py decides the real order.
STEPS: list[type[BaseStep]] = [PlanStep, CollectStep, ValidateStep, RankStep]

# Order matters: tools are offered to the LLM in this order.
TOOLS: list[type[BaseTool]] = [WebSearchTool]

# Not wired yet: steps do not read categories yet. Looked up by slug.
CATEGORIES: list[type[CategoryProfile]] = [LaptopProfile]

# Order matters: guards run top to bottom and the first block stops the message.
INGRESS_GUARDS: list[type[Guard]] = [MaxLengthGuard]

# Order matters: guards run top to bottom; each one sees the previous guard's output.
# Both guards are placeholders (simple regex / tiny word list), there to show the flow.
EGRESS_GUARDS: list[type[Guard]] = [PiiMaskingGuard, BannedWordsGuard]


def build_steps() -> list[BaseStep]:
    return [step_class() for step_class in STEPS]


def build_tool_context() -> ToolContext:
    return ToolContext(searxng=SearxngAdapter())


def build_tool_box() -> ToolBox:
    # Not wired yet: no step calls tools yet (the RESEARCH step will).
    return ToolBox([tool_class() for tool_class in TOOLS], build_tool_context())


def get_category(slug: str) -> type[CategoryProfile]:
    for category in CATEGORIES:
        if category.slug == slug:
            return category
    raise KeyError(f"Unknown category: {slug}")


def build_ingress_pipeline() -> IngressPipeline:
    return IngressPipeline([guard_class() for guard_class in INGRESS_GUARDS])


def build_egress_pipeline() -> EgressPipeline:
    return EgressPipeline([guard_class() for guard_class in EGRESS_GUARDS])


def build_orchestrator(repository: AgentRepository) -> Orchestrator:
    context_tool_box = ContextToolBox(llm=RealLLM(create_llm_adapter()), dataset=FakeDataset())
    return Orchestrator(build_steps(), context_tool_box, repository)


def build_agent_facade(broker: RabbitBroker | None = None) -> AgentFacade:
    """Builds the facade. Nothing connects here (no DB, RabbitMQ or LLM calls).

    ``broker`` is the RabbitMQ broker used to publish new runs. The API leaves it
    out and gets the shared API broker; the worker passes its own broker.
    """
    repository = AgentRepository()
    return AgentFacade(
        repository=repository,
        orchestrator=build_orchestrator(repository),
        ingress=build_ingress_pipeline(),
        egress=build_egress_pipeline(),
        publisher=RunPublisher(broker or get_broker()),
    )


@cache
def get_agent_facade() -> AgentFacade:
    """FastAPI dependency: builds the facade once and reuses it."""
    return build_agent_facade()
