"""The preview script prints the fixture's notes as readable plain English."""

from __future__ import annotations

import io

import pytest

from interview_agent.dev.render_preview import main


def test_preview_prints_readable_notes() -> None:
    out = io.StringIO()

    main("beverages", out=out)

    text = out.getvalue()
    assert "What we understand about Beverages" in text
    assert "One row for every product sold in one shop in one week." in text
    assert "<weekly_sales.meaning>" in text
    assert "How the tables fit together" in text


def test_preview_rejects_an_unknown_category() -> None:
    with pytest.raises(Exception, match="confectionery"):
        main("confectionery", out=io.StringIO())
