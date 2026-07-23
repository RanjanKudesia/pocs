"""Prompts are files with a declared variable allowlist, checked before any model call."""

from __future__ import annotations

from pathlib import Path

import pytest

from interview_agent.agent import prompts
from interview_agent.errors import PromptError

SHIPPED = ("classify_turn", "interpret_answer", "reflect_change")


def _write(directory: Path, name: str, text: str) -> Path:
    path = directory / f"{name}.md"
    path.write_text(text, encoding="utf-8")
    return path


@pytest.mark.parametrize("name", SHIPPED)
def test_prompt_loaded_from_file_and_version_recorded(name: str) -> None:
    prompt = prompts.load(name)

    assert prompt.name == name
    assert prompt.version
    assert prompt.variables
    assert prompt.body.strip()


@pytest.mark.parametrize("name", SHIPPED)
def test_shipped_prompts_forbid_technical_vocabulary_in_their_output(name: str) -> None:
    """Every prompt that writes text the manager reads says so explicitly."""
    prompt = prompts.load(name)

    if name == "classify_turn":
        pytest.skip("classify_turn produces a label, not prose the manager reads")
    assert "grain" in prompt.body


def test_prompt_renders_its_variables(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "greeting",
        "---\nname: greeting\nversion: 2\nvariables: [who, what]\n---\nHello {{who}}, "
        "about {{what}}.",
    )

    rendered = prompts.load("greeting", tmp_path).render({"who": "Alex", "what": "shops"})

    assert rendered == "Hello Alex, about shops."


def test_prompt_missing_variable_raises_before_any_call(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "greeting",
        "---\nname: greeting\nversion: 1\nvariables: [who, what]\n---\n{{who}} {{what}}",
    )

    with pytest.raises(PromptError) as excinfo:
        prompts.load("greeting", tmp_path).render({"who": "Alex"})

    assert "what" in str(excinfo.value)


def test_prompt_rejects_a_variable_it_does_not_take(tmp_path: Path) -> None:
    _write(tmp_path, "greeting", "---\nname: greeting\nversion: 1\nvariables: [who]\n---\n{{who}}")

    with pytest.raises(PromptError, match="extra"):
        prompts.load("greeting", tmp_path).render({"who": "Alex", "extra": "no"})


def test_unknown_prompt_raises(tmp_path: Path) -> None:
    with pytest.raises(PromptError, match="no_such_prompt"):
        prompts.load("no_such_prompt", tmp_path)


def test_prompt_without_a_header_raises(tmp_path: Path) -> None:
    _write(tmp_path, "bare", "Just some text with no header.")

    with pytest.raises(PromptError, match="header"):
        prompts.load("bare", tmp_path)


@pytest.mark.parametrize("missing", ["name", "version"])
def test_prompt_must_declare_its_identity(tmp_path: Path, missing: str) -> None:
    header = {"name": "thing", "version": "1"}
    header.pop(missing)
    lines = "\n".join(f"{key}: {value}" for key, value in header.items())
    _write(tmp_path, "thing", f"---\n{lines}\n---\nbody")

    with pytest.raises(PromptError, match=missing):
        prompts.load("thing", tmp_path)


def test_prompt_header_line_without_a_colon_raises(tmp_path: Path) -> None:
    _write(tmp_path, "thing", "---\nname: thing\nversion: 1\nnonsense\n---\nbody")

    with pytest.raises(PromptError, match="key: value"):
        prompts.load("thing", tmp_path)


def test_prompt_using_an_undeclared_variable_raises(tmp_path: Path) -> None:
    _write(tmp_path, "thing", "---\nname: thing\nversion: 1\nvariables: [a]\n---\n{{a}} {{b}}")

    with pytest.raises(PromptError, match="does not declare"):
        prompts.load("thing", tmp_path)


def test_prompt_declaring_a_variable_it_never_uses_raises(tmp_path: Path) -> None:
    _write(tmp_path, "thing", "---\nname: thing\nversion: 1\nvariables: [a, b]\n---\n{{a}}")

    with pytest.raises(PromptError, match="never uses"):
        prompts.load("thing", tmp_path)


def test_prompt_with_no_variables_renders_unchanged(tmp_path: Path) -> None:
    _write(tmp_path, "fixed", "---\nname: fixed\nversion: 1\n---\nNothing to fill in.")

    assert prompts.load("fixed", tmp_path).render({}) == "Nothing to fill in."


def test_shipped_prompts_are_cached() -> None:
    assert prompts.load("reflect_change") is prompts.load("reflect_change")
