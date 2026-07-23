"""The fixture adapter reads JSON 2 and fails readably when it cannot."""

from __future__ import annotations

from pathlib import Path

import pytest

from interview_agent.adapters.graph_fixture import FixtureGraphSource
from interview_agent.errors import UpstreamArtifactError
from interview_agent.ports.graph_source import GraphSourcePort


def test_adapter_satisfies_the_port(graph_source: FixtureGraphSource) -> None:
    assert isinstance(graph_source, GraphSourcePort)


def test_load_returns_the_graph_for_the_requested_category(
    graph_source: FixtureGraphSource,
) -> None:
    graph = graph_source.load("beverages")

    assert graph["category"]["id"] == "beverages"
    assert len(graph["tables"]) == 6


def test_load_caches_after_the_first_read(graph_source: FixtureGraphSource) -> None:
    first = graph_source.load("beverages")
    second = graph_source.load("beverages")

    assert first is second


def test_load_unknown_category_raises(graph_source: FixtureGraphSource) -> None:
    with pytest.raises(UpstreamArtifactError) as excinfo:
        graph_source.load("confectionery")

    assert "confectionery" in str(excinfo.value)


def test_load_missing_file_raises(tmp_path: Path) -> None:
    source = FixtureGraphSource(tmp_path / "absent.json")

    with pytest.raises(UpstreamArtifactError):
        source.load("beverages")


def test_load_invalid_json_raises(tmp_path: Path) -> None:
    path = tmp_path / "broken.json"
    path.write_text("{not json", encoding="utf-8")

    with pytest.raises(UpstreamArtifactError):
        FixtureGraphSource(path).load("beverages")


def test_load_non_object_document_raises(tmp_path: Path) -> None:
    path = tmp_path / "list.json"
    path.write_text("[1, 2, 3]", encoding="utf-8")

    with pytest.raises(UpstreamArtifactError):
        FixtureGraphSource(path).load("beverages")


def test_categories_lists_what_the_fixture_holds(graph_source: FixtureGraphSource) -> None:
    assert [(c.category_id, c.name) for c in graph_source.categories()] == [
        ("beverages", "Beverages")
    ]


def test_categories_of_an_unreadable_file_is_empty(tmp_path: Path) -> None:
    """Discovery must not take the service down because one artifact is missing."""
    assert FixtureGraphSource(tmp_path / "absent.json").categories() == ()


def test_categories_of_a_file_with_no_category_is_empty(tmp_path: Path) -> None:
    path = tmp_path / "nameless.json"
    path.write_text('{"tables": []}', encoding="utf-8")

    assert FixtureGraphSource(path).categories() == ()
