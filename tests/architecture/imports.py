"""Reads the imports of a source tree with ``ast``. Nothing is imported or executed."""

import ast
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Module:
    path: str  # relative to the source root, e.g. "features/chat/router.py"
    name: str  # e.g. "features.chat.router"
    tree: ast.Module
    # Every imported dotted name. `from a.b import c` gives "a.b.c", because c may be a module.
    imports: frozenset[str]


def _module_name(path: str) -> str:
    return path.removesuffix(".py").removesuffix("/__init__").replace("/", ".")


def _imports(tree: ast.Module, path: str) -> frozenset[str]:
    """Includes imports inside functions and under ``if TYPE_CHECKING``."""
    package = path.split("/")[:-1]
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            # level 0: absolute; 1: this package; 2: its parent; ...
            parts = package[: len(package) - node.level + 1] if node.level else []
            parts = [*parts, *(node.module.split(".") if node.module else [])]
            found.update(".".join([*parts, alias.name]) for alias in node.names)
    return frozenset(found)


def parse_modules(sources: dict[str, str]) -> list[Module]:
    """``sources``: path relative to the source root -> source code."""
    modules = []
    for path, code in sources.items():
        tree = ast.parse(code, filename=path)
        modules.append(Module(path, _module_name(path), tree, _imports(tree, path)))
    return modules


def read_modules(root: Path) -> list[Module]:
    return parse_modules(
        {
            file.relative_to(root).as_posix(): file.read_text(encoding="utf-8")
            for file in sorted(root.rglob("*.py"))
        }
    )


def is_under(name: str, packages: Iterable[str]) -> bool:
    """True if ``name`` is one of the packages or something inside one of them."""
    return any(name == package or name.startswith(f"{package}.") for package in packages)
