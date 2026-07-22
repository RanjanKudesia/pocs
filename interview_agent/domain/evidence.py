"""Evidence: the numbers behind a claim, plus the sentence that explains them."""

from __future__ import annotations

from pydantic import BaseModel, Field


class Evidence(BaseModel, frozen=True):
    """Why we believe something, in a form a category manager can read.

    ``summary`` is what gets shown; ``metrics`` and ``examples`` are what it was
    derived from, kept so a commit can record exactly what a manager overrode.
    """

    summary: str = Field(description="Business-readable sentence, e.g. '47 codes are missing'.")
    metrics: dict[str, float] = Field(
        default_factory=dict,
        description="Named numbers behind the summary, e.g. {'match_rate': 0.96}.",
    )
    examples: tuple[str, ...] = Field(
        default=(),
        description="A capped sample of the values concerned.",
    )
    omitted_example_count: int = Field(
        default=0,
        ge=0,
        description="How many further examples exist beyond those listed.",
    )
