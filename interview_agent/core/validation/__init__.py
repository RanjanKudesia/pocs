"""Validation: three families of check, all pure, none of which blocks a human.

A check reports one of three outcomes and hands them to the commit engine, which
decides. A manager may always override a failure — the evidence is recorded
alongside the claim rather than used to refuse it.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field

from interview_agent.domain.evidence import Evidence


class ValidationOutcome(StrEnum):
    """What a check concluded."""

    PASSED = "passed"
    FAILED_WITH_EVIDENCE = "failed_with_evidence"
    REQUIRES_CONFIRMATION = "requires_confirmation"


class ValidationResult(BaseModel, frozen=True):
    """One check's verdict, in language the manager can act on."""

    outcome: ValidationOutcome
    message: str = Field(description="What was found, in business language.")
    evidence: Evidence | None = None

    @property
    def passed(self) -> bool:
        """Whether the check found nothing to raise."""
        return self.outcome is ValidationOutcome.PASSED

    @property
    def requires_confirmation(self) -> bool:
        """Whether this needs an explicit human yes before it can commit."""
        return self.outcome is ValidationOutcome.REQUIRES_CONFIRMATION


def passed(message: str, evidence: Evidence | None = None) -> ValidationResult:
    """Build a passing result."""
    return ValidationResult(outcome=ValidationOutcome.PASSED, message=message, evidence=evidence)


def failed(message: str, evidence: Evidence | None = None) -> ValidationResult:
    """Build a failing result, carrying whatever contradicts the claim."""
    return ValidationResult(
        outcome=ValidationOutcome.FAILED_WITH_EVIDENCE, message=message, evidence=evidence
    )


def needs_confirmation(message: str, evidence: Evidence | None = None) -> ValidationResult:
    """Build a result that must be confirmed by a human before it commits."""
    return ValidationResult(
        outcome=ValidationOutcome.REQUIRES_CONFIRMATION, message=message, evidence=evidence
    )
