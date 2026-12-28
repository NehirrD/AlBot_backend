"""The import rules of ``src`` (docs/architecture.md, sections 8 and 14).

A rule is a function: all modules in, violations out. ``EXCEPTIONS`` lists the known
violations. It may only shrink: an entry that is no longer needed fails the test.
"""

import ast
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

from tests.architecture.imports import Module, is_under

FIRST_PARTY = ("adapters", "core", "features", "main", "scripts", "workers")
AGENT = "features.agent"
# Each of these packages holds a base.py and one file per extension.
EXTENSION_PACKAGES = tuple(
    f"{AGENT}.{package}" for package in ("steps", "tools", "categories", "pipelines.guards")
)


@dataclass(frozen=True)
class Violation:
    where: str  # the file, or the features of a cycle
    what: str  # the forbidden import
    details: str = field(default="", compare=False)

    def __str__(self) -> str:
        return f"{self.where}: {self.what}{self.details}"


Rule = Callable[[list[Module]], Iterator[Violation]]


def _forbid(modules: list[Module], forbidden: Callable[[str], bool]) -> Iterator[Violation]:
    for module in modules:
        for name in sorted(module.imports):
            if forbidden(name):
                yield Violation(module.path, name)


def core_imports_only_core(modules: list[Module]) -> Iterator[Violation]:
    core = [m for m in modules if is_under(m.name, ["core"])]
    return _forbid(core, lambda name: is_under(name, FIRST_PARTY) and not is_under(name, ["core"]))


def adapters_import_only_core(modules: list[Module]) -> Iterator[Violation]:
    for module in modules:
        if is_under(module.name, ["adapters"]):
            own_package = ".".join(module.name.split(".")[:2])
            allowed = ["core", own_package]
            yield from _forbid(
                [module],
                lambda name, allowed=allowed: (
                    is_under(name, FIRST_PARTY) and not is_under(name, allowed)
                ),
            )


def features_do_not_import_the_processes(modules: list[Module]) -> Iterator[Violation]:
    features = [m for m in modules if is_under(m.name, ["features"])]
    return _forbid(features, lambda name: is_under(name, ["main", "workers"]))


def agent_internal_is_private(modules: list[Module]) -> Iterator[Violation]:
    others = [m for m in modules if not is_under(m.name, [AGENT])]
    return _forbid(others, lambda name: is_under(name, [f"{AGENT}.internal"]))


def only_registration_imports_extensions(modules: list[Module]) -> Iterator[Violation]:
    extensions = [
        m.name
        for m in modules
        if is_under(m.name, EXTENSION_PACKAGES)
        and not m.path.endswith(("/base.py", "/__init__.py"))
    ]
    others = [m for m in modules if m.name != f"{AGENT}.registration"]
    return _forbid(others, lambda name: is_under(name, extensions))


def steps_reach_the_outside_only_through_ctx(modules: list[Module]) -> Iterator[Violation]:
    steps = [m for m in modules if is_under(m.name, [f"{AGENT}.steps"])]
    outside = ["adapters", "core.database", "sqlalchemy", "asyncpg"]
    return _forbid(steps, lambda name: is_under(name, outside) or "repository" in name.split("."))


def fastapi_stays_at_the_http_edge(modules: list[Module]) -> Iterator[Violation]:
    others = [
        m
        for m in modules
        if m.path not in ("main.py", "features/auth/dependencies.py")
        and not (is_under(m.name, ["features"]) and m.path.endswith("/router.py"))
    ]
    return _forbid(others, lambda name: is_under(name, ["fastapi", "starlette"]))


def only_config_reads_the_environment(modules: list[Module]) -> Iterator[Violation]:
    forbidden = ["os.environ", "os.getenv"]
    others = [m for m in modules if m.path != "core/config.py"]
    yield from _forbid(others, lambda name: is_under(name, forbidden))
    for module in others:
        os_names = {
            alias.asname or alias.name
            for node in ast.walk(module.tree)
            if isinstance(node, ast.Import)
            for alias in node.names
            if alias.name == "os"
        }
        used = {
            f"os.{node.attr}"
            for node in ast.walk(module.tree)
            if isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id in os_names
        }
        for name in sorted(used.intersection(forbidden)):
            yield Violation(module.path, name)


def only_models_and_repositories_use_the_database(modules: list[Module]) -> Iterator[Violation]:
    files = ("/models.py", "/repository.py")
    others = [m for m in modules if not (is_under(m.name, ["features"]) and m.path.endswith(files))]
    return _forbid(others, lambda name: is_under(name, ["core.database"]))


def features_have_no_import_cycle(modules: list[Module]) -> Iterator[Violation]:
    """One violation per group of features that all reach each other."""
    edges: dict[str, dict[str, list[str]]] = {}  # feature -> imported feature -> "file: import"
    for module in modules:
        source = _feature_of(module.name)
        for name in sorted(module.imports):
            target = _feature_of(name)
            if source and target and source != target:
                edges.setdefault(source, {}).setdefault(target, []).append(
                    f"\n    {module.path}: {name}"
                )

    reachable = {feature: _reachable(feature, edges) for feature in edges}
    cycles = {
        frozenset(other for other in reached if feature in reachable.get(other, ()))
        for feature, reached in reachable.items()
        if feature in reached
    }
    for cycle in sorted(cycles, key=sorted):
        imports = [
            line
            for source in sorted(cycle)
            for target in sorted(cycle & edges[source].keys())
            for line in edges[source][target]
        ]
        yield Violation(" <-> ".join(sorted(cycle)), "import cycle", "".join(imports))


def _feature_of(name: str) -> str | None:
    parts = name.split(".")
    return parts[1] if parts[0] == "features" and len(parts) > 1 else None


def _reachable(start: str, edges: dict[str, dict[str, list[str]]]) -> set[str]:
    """Every feature that ``start`` imports, directly or through others."""
    seen: set[str] = set()
    todo = list(edges[start])
    while todo:
        feature = todo.pop()
        if feature not in seen:
            seen.add(feature)
            todo.extend(edges.get(feature, ()))
    return seen


RULES: list[Rule] = [
    core_imports_only_core,
    adapters_import_only_core,
    features_do_not_import_the_processes,
    agent_internal_is_private,
    only_registration_imports_extensions,
    steps_reach_the_outside_only_through_ctx,
    fastapi_stays_at_the_http_edge,
    only_config_reads_the_environment,
    only_models_and_repositories_use_the_database,
    features_have_no_import_cycle,
]

# Known violations with the reason. Never add one to make a test pass: fix the import.
EXCEPTIONS: dict[Rule, dict[Violation, str]] = {
    only_models_and_repositories_use_the_database: {
        Violation(
            "features/agent/internal/session_setup.py", "core.database.SessionLocal"
        ): "Creates the user and the chat before a run exists; not moved to a repository yet.",
        Violation(
            "features/chat/router.py", "core.database.get_db"
        ): "chat has no facade yet, so the router passes the session to the repository.",
    },
    features_have_no_import_cycle: {
        Violation(
            "agent <-> chat", "import cycle"
        ): "agent saves messages in its own transaction, chat reads the runs for the history "
        "(architecture.md, section 14).",
    },
}


def problems(rule: Rule, modules: list[Module], exceptions: dict[Violation, str]) -> list[str]:
    """Violations that are not listed, and listed exceptions that are not needed any more."""
    found = set(rule(modules))
    new = [f"  {violation}" for violation in found - exceptions.keys()]
    stale = [
        f"  {violation}  <- not needed any more, remove it from EXCEPTIONS"
        for violation in exceptions.keys() - found
    ]
    return sorted(new) + sorted(stale)
