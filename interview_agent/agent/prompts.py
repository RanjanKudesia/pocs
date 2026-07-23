"""Loads prompts from files and renders them against an explicit variable allowlist.

Prompts are files, not string literals, so a change to one shows up in a diff and can
be reviewed like any other change. Each declares the variables it takes; supplying the
wrong set fails before a model is called rather than producing a half-filled prompt.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from functools import cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from interview_agent.errors import PromptError

PROMPT_DIR = Path(__file__).parent / "prompts"
SUFFIX = ".md"

HEADER_PATTERN = re.compile(r"\A---\n(?P<header>.*?)\n---\n(?P<body>.*)\Z", re.DOTALL)
PLACEHOLDER_PATTERN = re.compile(r"\{\{\s*(?P<name>[a-z][a-z0-9_]*)\s*\}\}")


class Prompt(BaseModel, frozen=True):
    """One prompt file: its identity, its version, and what it takes."""

    name: str
    version: str
    description: str = ""
    variables: tuple[str, ...] = ()
    body: str

    def render(self, variables: Mapping[str, Any]) -> str:
        """Fill the placeholders.

        Raises:
            PromptError: if a declared variable is absent, or an undeclared one is
                supplied. Both are mistakes worth stopping for.
        """
        given = dict(variables)

        absent = sorted(set(self.variables) - set(given))
        if absent:
            raise PromptError(
                f"Prompt '{self.name}' needs: {', '.join(absent)}.",
                details={"prompt": self.name, "needs": list(self.variables)},
            )

        unexpected = sorted(set(given) - set(self.variables))
        if unexpected:
            raise PromptError(
                f"Prompt '{self.name}' does not take: {', '.join(unexpected)}.",
                details={"prompt": self.name, "takes": list(self.variables)},
            )

        return PLACEHOLDER_PATTERN.sub(lambda m: str(given[m.group("name")]), self.body)


def load(name: str, directory: Path | None = None) -> Prompt:
    """Read a prompt by name.

    Raises:
        PromptError: if there is no such prompt, or its file is malformed.
    """
    if directory is None:
        return _load_cached(name)
    return _read(name, directory)


@cache
def _load_cached(name: str) -> Prompt:
    return _read(name, PROMPT_DIR)


def _read(name: str, directory: Path) -> Prompt:
    path = directory / f"{name}{SUFFIX}"

    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise PromptError(
            f"There is no prompt called '{name}'.",
            details={"prompt": name, "looked_in": str(directory)},
        ) from exc

    match = HEADER_PATTERN.match(text)
    if match is None:
        raise PromptError(
            f"Prompt '{name}' has no header. Every prompt declares its name, version "
            f"and variables between --- lines.",
            details={"prompt": name},
        )

    header = _parse_header(name, match.group("header"))
    body = match.group("body").strip()
    declared = tuple(header.get("variables", ()))

    _check_placeholders(name, body, declared)

    return Prompt(
        name=str(header.get("name", name)),
        version=str(header.get("version", "")),
        description=str(header.get("description", "")),
        variables=declared,
        body=body,
    )


def _parse_header(name: str, header: str) -> dict[str, str | tuple[str, ...]]:
    parsed: dict[str, str | tuple[str, ...]] = {}

    for line in header.splitlines():
        if not line.strip():
            continue
        if ":" not in line:
            raise PromptError(
                f"Prompt '{name}' has a header line that is not 'key: value': {line!r}.",
                details={"prompt": name},
            )

        key, _, value = line.partition(":")
        parsed[key.strip()] = _parse_value(value.strip())

    for required in ("name", "version"):
        if required not in parsed:
            raise PromptError(
                f"Prompt '{name}' does not declare its {required}.",
                details={"prompt": name},
            )

    return parsed


def _parse_value(value: str) -> str | tuple[str, ...]:
    if value.startswith("[") and value.endswith("]"):
        inner = value[1:-1].strip()
        return tuple(part.strip() for part in inner.split(",") if part.strip())
    return value


def _check_placeholders(name: str, body: str, declared: tuple[str, ...]) -> None:
    used = {match.group("name") for match in PLACEHOLDER_PATTERN.finditer(body)}

    undeclared = sorted(used - set(declared))
    if undeclared:
        raise PromptError(
            f"Prompt '{name}' uses variables it does not declare: {', '.join(undeclared)}.",
            details={"prompt": name, "declares": list(declared)},
        )

    unused = sorted(set(declared) - used)
    if unused:
        raise PromptError(
            f"Prompt '{name}' declares variables it never uses: {', '.join(unused)}.",
            details={"prompt": name},
        )
