"""The conversation is kept, joined to the decisions it produced."""

from __future__ import annotations

from interview_agent.domain.anchors import Anchor
from interview_agent.domain.transcript import Speaker, Transcript, Utterance, UtteranceKind
from tests.fakes.fake_clock import EPOCH

WEEKLY_SALES = Anchor.parse("weekly_sales.meaning")
SHOPS = Anchor.parse("shops.meaning")


def _said(
    text: str,
    *,
    turn_id: str = "t1",
    speaker: Speaker = Speaker.MANAGER,
    anchor: Anchor | None = None,
    seq: int | None = None,
) -> Utterance:
    return Utterance(
        utterance_id=f"u-{text[:6]}",
        turn_id=turn_id,
        speaker=speaker,
        kind=UtteranceKind.MESSAGE,
        text=text,
        at=EPOCH,
        anchor=anchor,
        seq=seq,
    )


def test_a_transcript_keeps_what_was_said_in_order() -> None:
    transcript = Transcript()

    transcript.append(_said("first"))
    transcript.append(_said("second"))

    assert [said.text for said in transcript.entries] == ["first", "second"]
    assert len(transcript) == 2


def test_a_turn_gathers_everything_said_in_one_exchange() -> None:
    transcript = Transcript()
    transcript.append(_said("what does this mean?", turn_id="t1", speaker=Speaker.AGENT))
    transcript.append(_said("one row per week", turn_id="t1"))
    transcript.append(_said("and the next one?", turn_id="t2", speaker=Speaker.AGENT))

    assert len(transcript.turn("t1")) == 2
    assert len(transcript.turn("t2")) == 1


def test_a_line_can_be_traced_back_to_the_sentence_that_settled_it() -> None:
    transcript = Transcript()
    transcript.append(_said("one row per week", anchor=WEEKLY_SALES, seq=1))
    transcript.append(_said("one row per shop", anchor=SHOPS, seq=2))

    about = transcript.for_anchor(WEEKLY_SALES)

    assert [said.text for said in about] == ["one row per week"]
    assert about[0].seq == 1


def test_since_returns_only_what_came_after_a_commit() -> None:
    transcript = Transcript()
    transcript.append(_said("early", seq=1))
    transcript.append(_said("later", seq=3))
    transcript.append(_said("no commit"))

    assert [said.text for said in transcript.since(1)] == ["later"]


def test_last_returns_the_most_recent_contributions_oldest_first() -> None:
    transcript = Transcript()
    for index in range(5):
        transcript.append(_said(f"line {index}"))

    assert [said.text for said in transcript.last(2)] == ["line 3", "line 4"]
    assert transcript.last(0) == ()


def test_a_transcript_can_be_rebuilt_from_what_was_stored() -> None:
    original = Transcript()
    original.append(_said("kept"))

    restored = Transcript(original.entries)

    assert restored.entries == original.entries
