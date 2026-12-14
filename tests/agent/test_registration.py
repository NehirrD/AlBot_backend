import asyncio

import pytest
from fastapi.testclient import TestClient

from core.exceptions import ValidationError
from features.agent import registration
from features.agent.categories.laptop import LaptopProfile
from features.agent.facade import AgentFacade
from features.agent.internal.fsm import Step
from features.agent.internal.llm_client import LLMClient
from features.agent.pipelines.egress import EgressPipeline
from features.agent.pipelines.guards.banned_words import BannedWordsGuard
from features.agent.pipelines.guards.max_length import MaxLengthGuard
from features.agent.pipelines.guards.pii_masking import PiiMaskingGuard
from features.agent.pipelines.ingress import IngressPipeline
from features.agent.steps.collect import CollectStep
from features.agent.steps.plan import PlanStep
from features.agent.steps.rank import RankStep
from features.agent.steps.validate import ValidateStep
from features.agent.tools.web_search import WebSearchTool


def test_lists_are_explicit_and_ordered():
    assert registration.STEPS == [PlanStep, CollectStep, ValidateStep, RankStep]
    assert registration.TOOLS == [WebSearchTool]
    assert registration.CATEGORIES == [LaptopProfile]
    assert registration.INGRESS_GUARDS == [MaxLengthGuard]
    assert registration.EGRESS_GUARDS == [PiiMaskingGuard, BannedWordsGuard]


def test_builds_facade_without_network():
    facade = registration.build_agent_facade()

    assert isinstance(facade, AgentFacade)
    assert isinstance(facade.ingress, IngressPipeline)
    assert isinstance(facade.egress, EgressPipeline)
    assert [type(g) for g in facade.egress.guards] == [PiiMaskingGuard, BannedWordsGuard]
    assert list(facade.orchestrator.steps) == [Step.PLAN, Step.COLLECT, Step.VALIDATE, Step.RANK]
    assert isinstance(facade.orchestrator.context_tool_box.llm, LLMClient)


def test_get_agent_facade_is_cached():
    assert registration.get_agent_facade() is registration.get_agent_facade()


def test_tool_box_is_built_from_tools_list():
    tool_box = registration.build_tool_box()
    assert [d["function"]["name"] for d in tool_box.definitions()] == ["web_search"]


def test_get_category_by_slug():
    assert registration.get_category("laptop") is LaptopProfile
    with pytest.raises(KeyError):
        registration.get_category("phone")


def _blocking_facade() -> AgentFacade:
    # repository/orchestrator are None: a blocked message must never reach them.
    return AgentFacade(repository=None, orchestrator=None,
                       ingress=IngressPipeline([MaxLengthGuard(max_chars=10)]),
                       egress=registration.build_egress_pipeline())


def test_run_demo_rejects_blocked_message_before_starting_a_run():
    with pytest.raises(ValidationError, match="too long"):
        asyncio.run(_blocking_facade().run_demo("x" * 11, user_sub="u1", user_email=None))


def test_run_demo_endpoint_returns_422_when_ingress_blocks():
    import main
    from features.auth.dependencies import CurrentUser, get_current_user

    main.app.dependency_overrides[get_current_user] = lambda: CurrentUser("u1", None, {"user"})
    main.app.dependency_overrides[registration.get_agent_facade] = _blocking_facade
    try:
        response = TestClient(main.app).post("/agent/run-demo", json={"query": "x" * 11})
    finally:
        main.app.dependency_overrides.clear()

    assert response.status_code == 422
    assert "too long" in response.json()["detail"]
