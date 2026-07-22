"""Layering rules, enforced by walking the source tree rather than by convention."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

import pytest

PACKAGE_ROOT = Path(__file__).resolve().parents[2] / "interview_agent"


def _modules_under(*relative: str) -> Iterator[Path]:
    for part in relative:
        yield from sorted((PACKAGE_ROOT / part).rglob("*.py"))


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    imported: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            imported.add(node.module)

    return imported


def _offenders(paths: Iterator[Path], forbidden: tuple[str, ...]) -> list[str]:
    found: list[str] = []

    for path in paths:
        for module in _imported_modules(path):
            root = module.split(".")[0]
            if root in forbidden or module.startswith(tuple(f"{f}." for f in forbidden)):
                found.append(f"{path.relative_to(PACKAGE_ROOT)} imports {module}")

    return found


@pytest.mark.parametrize("layer", ["domain", "core"])
def test_no_web_framework_below_the_api_layer(layer: str) -> None:
    assert _offenders(_modules_under(layer), ("fastapi", "starlette", "uvicorn")) == []


def test_domain_does_not_import_adapters() -> None:
    offenders = _offenders(
        _modules_under("domain"),
        ("interview_agent.adapters", "interview_agent.api", "interview_agent.agent"),
    )

    assert offenders == []


def test_domain_does_not_import_ports_or_core() -> None:
    offenders = _offenders(
        _modules_under("domain"),
        ("interview_agent.core", "interview_agent.ports"),
    )

    assert offenders == []


def test_ports_do_not_import_adapters() -> None:
    assert _offenders(_modules_under("ports"), ("interview_agent.adapters",)) == []


def test_no_module_outside_its_adapter_imports_litellm() -> None:
    offenders = [
        str(path.relative_to(PACKAGE_ROOT))
        for path in _modules_under(".")
        if "litellm" in _imported_modules(path) and path.name != "llm_litellm.py"
    ]

    assert offenders == []


def test_no_module_outside_settings_reads_the_environment() -> None:
    offenders = [
        str(path.relative_to(PACKAGE_ROOT))
        for path in _modules_under(".")
        if path.name != "settings.py" and "os.environ" in path.read_text(encoding="utf-8")
    ]

    assert offenders == []


def test_every_module_has_a_docstring() -> None:
    missing = [
        str(path.relative_to(PACKAGE_ROOT))
        for path in _modules_under(".")
        if ast.get_docstring(ast.parse(path.read_text(encoding="utf-8"))) is None
    ]

    assert missing == []
