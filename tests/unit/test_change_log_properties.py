"""The property that holds the whole design together: state is the fold of the log."""

from __future__ import annotations

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from interview_agent.core.commit import CommitEngine
from interview_agent.domain.anchors import Anchor
from interview_agent.domain.changes import ChangeOrigin, NoteDelta
from interview_agent.domain.notes import Note, NoteKind, NoteState, Provenance
from interview_agent.domain.session import Session, SessionState
from interview_agent.session.working_copy import WorkingCopy
from tests.fakes.fake_clock import FakeClock

TARGETS = ["weekly_sales", "shops", "summary", "product_list", "targets", "promotions"]

Operation = tuple[str, str, str]

operations = st.lists(
    st.tuples(
        st.sampled_from(TARGETS),
        st.sampled_from(["rewrite", "confirm", "set_aside", "remove", "add"]),
        st.text(alphabet=st.characters(min_codepoint=32, max_codepoint=126), max_size=40),
    ),
    min_size=1,
    max_size=40,
)


def _delta(state: SessionState, target: str, operation: str, text: str) -> NoteDelta | None:
    anchor = Anchor.table(target, "meaning" if operation != "add" else "exclusions")
    before = state.note_for(anchor)

    if operation == "add":
        if before is not None:
            return None
        return NoteDelta(
            anchor=anchor,
            after=Note(
                anchor=anchor,
                kind=NoteKind.EXCLUSION,
                state=NoteState.CONFIRMED,
                text=text,
                provenance=Provenance.MANAGER,
            ),
        )

    if before is None:
        return None

    if operation == "remove":
        return NoteDelta(anchor=anchor, before=before, after=None)
    if operation == "confirm":
        after = before.with_state(NoteState.CONFIRMED)
    elif operation == "set_aside":
        after = before.with_state(NoteState.SET_ASIDE)
    else:
        after = before.model_copy(update={"text": text})

    return None if after == before else NoteDelta(anchor=anchor, before=before, after=after)


@given(script=operations)
@settings(max_examples=75, suppress_health_check=[HealthCheck.function_scoped_fixture])
def test_fold_equals_applied_state_over_random_change_sequences(
    beverages_state: SessionState, script: list[Operation]
) -> None:
    # A fresh working copy per example, so generated cases stay independent.
    working_copy = WorkingCopy(_session(), beverages_state)
    engine = CommitEngine(working_copy, FakeClock())

    for target, operation, text in script:
        delta = _delta(working_copy.state, target, operation, text)
        if delta is None:
            continue
        engine.commit(
            engine.draft(
                anchors=(delta.anchor,),
                deltas=(delta,),
                origin=ChangeOrigin.DIRECT_EDIT,
                actor="alex.manager",
                confirmed_by_manager=True,
            )
        )

    assert working_copy.log.fold(working_copy.initial_state) == working_copy.state


@given(script=operations)
@settings(max_examples=75, suppress_health_check=[HealthCheck.function_scoped_fixture])
def test_sequence_numbers_are_dense_and_increasing(
    beverages_state: SessionState, script: list[Operation]
) -> None:
    working_copy = WorkingCopy(_session(), beverages_state)
    engine = CommitEngine(working_copy, FakeClock())

    for target, operation, text in script:
        delta = _delta(working_copy.state, target, operation, text)
        if delta is None:
            continue
        engine.commit(
            engine.draft(
                anchors=(delta.anchor,),
                deltas=(delta,),
                origin=ChangeOrigin.DIRECT_EDIT,
                actor="alex.manager",
                confirmed_by_manager=True,
            )
        )

    sequences = [entry.seq for entry in working_copy.log.entries]
    assert sequences == list(range(1, len(sequences) + 1))


def _session() -> Session:
    return Session(
        session_id="sess-property",
        category_id="beverages",
        actor="alex.manager",
        started_at=FakeClock().now(),
    )
