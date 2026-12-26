"""The import rules on the real ``src`` tree, and proof on small samples that each can fail."""

from pathlib import Path

import pytest

from tests.architecture import rules
from tests.architecture.imports import parse_modules, read_modules
from tests.architecture.rules import EXCEPTIONS, RULES, Violation, problems

SRC = Path(__file__).parents[2] / "src"


@pytest.fixture(scope="module")
def src_modules():
    modules = read_modules(SRC)
    # Without this check a wrong path would make every rule pass.
    assert "features.agent.registration" in {m.name for m in modules}
    return modules


@pytest.mark.parametrize("rule", RULES, ids=lambda rule: rule.__name__)
def test_src_follows_the_rule(src_modules, rule):
    found = problems(rule, src_modules, EXCEPTIONS.get(rule, {}))

    assert not found, f"{rule.__name__} is broken:\n" + "\n".join(found)


# ---- each rule finds what it should ----

STEP = "features/agent/steps/plan.py"

BROKEN = [
    (rules.core_imports_only_core, "core/x.py", "import features.auth.models"),
    (rules.core_imports_only_core, "core/x.py", "from adapters import llm"),
    (rules.adapters_import_only_core, "adapters/llm/x.py", "from features.auth import models"),
    (rules.adapters_import_only_core, "adapters/llm/x.py", "from adapters.searxng import client"),
    (rules.adapters_import_only_core, "adapters/llm/x.py", "from ..searxng import client"),
    (rules.features_do_not_import_the_processes, "features/auth/x.py", "from main import app"),
    (rules.features_do_not_import_the_processes, "features/auth/x.py", "import workers.agent"),
    (rules.agent_internal_is_private, "features/chat/x.py", "import features.agent.internal.fsm"),
    (rules.agent_internal_is_private, "workers/x.py", "from features.agent import internal"),
    (
        rules.only_registration_imports_extensions,
        "features/agent/facade.py",
        "from .steps import plan",
    ),
    (
        rules.only_registration_imports_extensions,
        "features/agent/steps/__init__.py",
        "from features.agent.steps.plan import PlanStep",
    ),
    (rules.steps_reach_the_outside_only_through_ctx, STEP, "from adapters.llm import factory"),
    (rules.steps_reach_the_outside_only_through_ctx, STEP, "from sqlalchemy import select"),
    (rules.steps_reach_the_outside_only_through_ctx, STEP, "from core.database import get_db"),
    (rules.steps_reach_the_outside_only_through_ctx, STEP, "from features.chat import repository"),
    (rules.fastapi_stays_at_the_http_edge, "features/chat/domain.py", "import fastapi"),
    (rules.fastapi_stays_at_the_http_edge, "core/router.py", "from fastapi import Depends"),
    (rules.fastapi_stays_at_the_http_edge, "workers/x.py", "from starlette import status"),
    (rules.only_config_reads_the_environment, "core/x.py", "from os import getenv"),
    (rules.only_config_reads_the_environment, "core/x.py", "import os\nos.environ['A']"),
    (rules.only_config_reads_the_environment, "main.py", "import os as o\no.getenv('A')"),
    (
        rules.only_models_and_repositories_use_the_database,
        "features/chat/domain.py",
        "def f():\n    from core.database import SessionLocal",
    ),
    (rules.only_models_and_repositories_use_the_database, "main.py", "from core import database"),
]


@pytest.mark.parametrize(
    ("rule", "path", "code"), BROKEN, ids=[f"{r.__name__}-{i}" for i, (r, *_) in enumerate(BROKEN)]
)
def test_a_broken_rule_is_reported_with_the_file(rule, path, code):
    # plan.py exists in every sample, so that it is known as a concrete step.
    [problem] = problems(rule, parse_modules({STEP: "", path: code}), {})

    assert problem.strip().startswith(f"{path}: ")


def test_a_cycle_through_a_third_feature_is_reported_with_its_imports():
    modules = parse_modules(
        {
            "features/a/x.py": "from features.b import y",
            "features/b/y.py": "from features.c.z import Z",
            "features/c/z.py": "import features.a.x",
            "features/d/w.py": "import features.a.x",  # only points at the cycle
        }
    )

    [problem] = problems(rules.features_have_no_import_cycle, modules, {})

    assert problem.strip().startswith("a <-> b <-> c: import cycle")
    assert "features/c/z.py: features.a.x" in problem
    assert "features/d" not in problem


def test_every_rule_has_a_sample_that_breaks_it():
    assert {rule for rule, *_ in BROKEN} | {rules.features_have_no_import_cycle} == set(RULES)


def test_allowed_imports_are_not_reported():
    modules = parse_modules(
        {
            "main.py": "from fastapi import FastAPI",
            "core/config.py": "import os\nos.environ",
            "core/x.py": "import os\nfrom core.config import settings\nos.getpid()",
            "adapters/llm/x.py": "from core.config import settings\nfrom .errors import E",
            "features/auth/dependencies.py": "from fastapi import Depends",
            "features/chat/router.py": "import fastapi\nimport features.agent.facade",
            "features/chat/repository.py": "from core.database import SessionLocal",
            "features/agent/facade.py": "from features.agent.internal import fsm",
            "features/agent/registration.py": "from features.agent.steps.plan import PlanStep",
            STEP: "from features.agent.steps.base import BaseStep",
        }
    )

    assert [problems(rule, modules, {}) for rule in RULES] == [[]] * len(RULES)


# ---- the exception list can only shrink ----


def test_a_listed_exception_is_accepted_until_the_import_is_gone():
    rule = rules.only_models_and_repositories_use_the_database
    exceptions = {Violation("features/x/router.py", "core.database.get_db"): "reason"}
    with_import = parse_modules({"features/x/router.py": "from core.database import get_db"})
    without_import = parse_modules({"features/x/router.py": ""})

    assert problems(rule, with_import, exceptions) == []
    [stale] = problems(rule, without_import, exceptions)
    assert "not needed any more" in stale


def test_an_exception_does_not_cover_another_import_or_a_bigger_cycle():
    rule = rules.only_models_and_repositories_use_the_database
    modules = parse_modules({"features/x/router.py": "from core.database import SessionLocal"})
    exceptions = {Violation("features/x/router.py", "core.database.get_db"): "reason"}
    assert len(problems(rule, modules, exceptions)) == 2

    modules = parse_modules(
        {
            "features/a/x.py": "import features.b.x",
            "features/b/x.py": "import features.a.x\nimport features.c.x",
            "features/c/x.py": "import features.a.x",
        }
    )
    exceptions = {Violation("a <-> b", "import cycle"): "reason"}
    assert len(problems(rules.features_have_no_import_cycle, modules, exceptions)) == 2
