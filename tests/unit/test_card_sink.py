"""The card sink: one key per version, and an index that remembers the latest."""

from __future__ import annotations

import pytest

from interview_agent.adapters.card_fixture import StorageCardSink
from interview_agent.errors import StorageError
from interview_agent.ports.card_sink import CardSinkPort
from tests.fakes.fake_storage import FakeStorage

CARD = {"identity": {"category_id": "beverages", "version": 1}, "meanings": []}


def test_sink_satisfies_the_port(card_sink: StorageCardSink) -> None:
    assert isinstance(card_sink, CardSinkPort)


async def test_write_stores_the_card_and_returns_where_it_went(
    card_sink: StorageCardSink, storage: FakeStorage
) -> None:
    location = await card_sink.write("beverages", 1, CARD)

    assert location == "cards/beverages/v1"
    assert storage.documents[location] == CARD


async def test_latest_version_is_zero_before_anything_is_written(
    card_sink: StorageCardSink,
) -> None:
    assert await card_sink.latest_version("beverages") == 0


async def test_latest_version_follows_what_was_written(card_sink: StorageCardSink) -> None:
    await card_sink.write("beverages", 1, CARD)
    await card_sink.write("beverages", 2, CARD)

    assert await card_sink.latest_version("beverages") == 2
    assert await card_sink.latest_version("confectionery") == 0


async def test_versions_are_kept_side_by_side(
    card_sink: StorageCardSink, storage: FakeStorage
) -> None:
    await card_sink.write("beverages", 1, {"identity": {"version": 1}})
    await card_sink.write("beverages", 2, {"identity": {"version": 2}})

    assert storage.documents["cards/beverages/v1"]["identity"]["version"] == 1
    assert storage.documents["cards/beverages/v2"]["identity"]["version"] == 2


async def test_an_older_version_never_moves_the_index_backwards(
    card_sink: StorageCardSink,
) -> None:
    await card_sink.write("beverages", 3, CARD)
    await card_sink.write("beverages", 2, CARD)

    assert await card_sink.latest_version("beverages") == 3


async def test_read_returns_a_stored_version(card_sink: StorageCardSink) -> None:
    await card_sink.write("beverages", 1, CARD)

    assert await card_sink.read("beverages", 1) == CARD


async def test_reading_a_version_that_was_never_written_raises(
    card_sink: StorageCardSink,
) -> None:
    with pytest.raises(StorageError):
        await card_sink.read("beverages", 9)
