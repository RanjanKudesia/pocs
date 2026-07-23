"""The REST contract: session lifecycle, save, finish, and the card that follows."""

from __future__ import annotations

import time

from fastapi.testclient import TestClient

from interview_agent.api.runtime import CardStatus, Runtime
from interview_agent.core.coverage_policy import mark_answered, next_question
from interview_agent.core.renderer import render
from interview_agent.domain.anchors import Anchor
from interview_agent.domain.changes import ChangeOrigin, NoteDelta
from interview_agent.domain.session import SessionStatus
from tests.fakes.fake_storage import FakeStorage

ACTOR = {"X-Actor": "alex.manager"}


def _start(client: TestClient, category: str = "beverages") -> dict[str, object]:
    response = client.post("/sessions", json={"category_id": category}, headers=ACTOR)
    assert response.status_code == 201, response.text
    return response.json()


def _settle_everything(runtime: Runtime, session_id: str) -> None:
    """Answer every blocking question through the one commit path."""
    session = runtime.get(session_id)
    engine = session.active.engine

    while True:
        state = session.active.working_copy.state
        question = next((q for q in state.questions if q.blocking and not q.resolved), None)
        if question is None:
            return
        engine.commit(
            engine.draft(
                anchors=(question.anchor,),
                question_deltas=(mark_answered(state, question.question_id),),
                origin=ChangeOrigin.CHAT,
                actor="alex.manager",
            )
        )


def _await_card(client: TestClient, session_id: str, *, wanted: CardStatus) -> dict[str, object]:
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        card = client.get(f"/sessions/{session_id}/card").json()
        if card["status"] == wanted:
            return card
        time.sleep(0.02)
    raise AssertionError(f"the card never reached {wanted}: {card}")


# --- starting --------------------------------------------------------------------


def test_create_session_returns_id_and_document(client: TestClient) -> None:
    body = _start(client)

    assert body["session"]["session_id"]
    assert body["session"]["status"] == SessionStatus.ACTIVE
    assert body["session"]["actor"] == "alex.manager"
    assert body["document"]["blocks"]
    assert body["session"]["next_question"]["blocking"] is True


def test_create_session_seeds_the_agenda_from_graph_and_data(client: TestClient) -> None:
    body = _start(client)

    coverage = body["session"]["coverage"]
    assert coverage["blocking"]["total"] == 7
    assert coverage["non_blocking"]["total"] == 2
    assert coverage["can_finish"] is False


def test_create_session_twice_for_same_category_conflicts(client: TestClient) -> None:
    _start(client)

    response = client.post("/sessions", json={"category_id": "beverages"}, headers=ACTOR)

    assert response.status_code == 409
    assert response.json()["code"] == "session_already_active"


def test_create_session_for_an_unknown_category_fails_readably(client: TestClient) -> None:
    response = client.post("/sessions", json={"category_id": "confectionery"}, headers=ACTOR)

    assert response.status_code == 502
    assert "confectionery" in response.json()["message"]


def test_unknown_session_returns_404(client: TestClient) -> None:
    response = client.get("/sessions/no-such-session")

    assert response.status_code == 404
    assert response.json()["code"] == "session_not_found"


# --- reading ---------------------------------------------------------------------


def test_get_document_matches_renderer_output(client: TestClient, api_runtime: Runtime) -> None:
    session_id = _start(client)["session"]["session_id"]

    body = client.get(f"/sessions/{session_id}/document").json()

    expected = render(api_runtime.get(session_id).active.working_copy.state)
    assert body["document"] == expected.model_dump(mode="json")
    assert body["seq"] == 0


def test_get_changes_is_empty_at_the_start(client: TestClient) -> None:
    session_id = _start(client)["session"]["session_id"]

    body = client.get(f"/sessions/{session_id}/changes").json()

    assert body["changes"] == []
    assert body["seq"] == 0


def test_get_changes_reports_what_happened(client: TestClient, api_runtime: Runtime) -> None:
    session_id = _start(client)["session"]["session_id"]
    _settle_everything(api_runtime, session_id)

    body = client.get(f"/sessions/{session_id}/changes").json()

    assert len(body["changes"]) == 7
    assert [entry["seq"] for entry in body["changes"]] == list(range(1, 8))
    assert body["changes"][0]["actor"] == "alex.manager"


# --- saving ----------------------------------------------------------------------


def test_save_persists_and_returns_timestamp(client: TestClient, storage: FakeStorage) -> None:
    session_id = _start(client)["session"]["session_id"]

    body = client.post(f"/sessions/{session_id}/save").json()

    assert body["saved_at"]
    assert storage.save_calls == [f"sessions/{session_id}"]


# --- finishing -------------------------------------------------------------------


def test_finish_blocked_when_blocking_coverage_incomplete(client: TestClient) -> None:
    session_id = _start(client)["session"]["session_id"]

    response = client.post(f"/sessions/{session_id}/finish")

    assert response.status_code == 422
    assert response.json()["code"] == "session_not_finishable"
    assert response.json()["details"]["open"], "the open items are listed"


def test_finish_marks_status_complete(client: TestClient, api_runtime: Runtime) -> None:
    session_id = _start(client)["session"]["session_id"]
    _settle_everything(api_runtime, session_id)

    body = client.post(f"/sessions/{session_id}/finish").json()

    assert body["status"] == SessionStatus.COMPLETE
    assert client.get(f"/sessions/{session_id}").json()["status"] == SessionStatus.COMPLETE


def test_finish_returns_immediately(
    client: TestClient, api_runtime: Runtime, storage: FakeStorage
) -> None:
    """The card build is slow on purpose; the response must not wait for it."""
    session_id = _start(client)["session"]["session_id"]
    _settle_everything(api_runtime, session_id)
    storage.set_save_delay(0.3)

    started = time.monotonic()
    response = client.post(f"/sessions/{session_id}/finish")
    elapsed = time.monotonic() - started

    assert response.status_code == 200
    assert elapsed < 0.25, "finish waited for the card build"
    assert client.get(f"/sessions/{session_id}/card").json()["status"] in {
        CardStatus.PENDING,
        CardStatus.BUILDING,
    }


def test_card_status_transitions_pending_to_ready(client: TestClient, api_runtime: Runtime) -> None:
    session_id = _start(client)["session"]["session_id"]
    _settle_everything(api_runtime, session_id)
    assert client.get(f"/sessions/{session_id}/card").json()["status"] == (CardStatus.NOT_REQUESTED)

    client.post(f"/sessions/{session_id}/finish")

    card = _await_card(client, session_id, wanted=CardStatus.READY)
    assert card["version"] == 1
    assert card["location"] == "cards/beverages/v1"


def test_card_build_failure_does_not_revert_session_status(
    client: TestClient, api_runtime: Runtime, storage: FakeStorage
) -> None:
    session_id = _start(client)["session"]["session_id"]
    _settle_everything(api_runtime, session_id)
    storage.fail_next_save = True

    client.post(f"/sessions/{session_id}/finish")

    card = _await_card(client, session_id, wanted=CardStatus.FAILED)
    assert card["error"]
    assert client.get(f"/sessions/{session_id}").json()["status"] == SessionStatus.COMPLETE


def test_a_finished_card_carries_the_meanings(
    client: TestClient, api_runtime: Runtime, storage: FakeStorage
) -> None:
    session_id = _start(client)["session"]["session_id"]
    _settle_everything(api_runtime, session_id)

    client.post(f"/sessions/{session_id}/finish")
    _await_card(client, session_id, wanted=CardStatus.READY)

    card = storage.documents["cards/beverages/v1"]
    assert card["identity"]["category_id"] == "beverages"
    assert card["identity"]["version"] == 1
    assert len(card["meanings"]) == 11, "six tables, four links and the workbook itself"


# --- the seam where identity would go ---------------------------------------------


def test_the_actor_comes_from_a_header(client: TestClient) -> None:
    body = client.post(
        "/sessions", json={"category_id": "beverages"}, headers={"X-Actor": "sam.manager"}
    ).json()

    assert body["session"]["actor"] == "sam.manager"


def test_a_missing_actor_header_is_recorded_as_unknown(client: TestClient) -> None:
    body = client.post("/sessions", json={"category_id": "beverages"}).json()

    assert body["session"]["actor"] == "unknown"


def test_openapi_documents_every_route(client: TestClient) -> None:
    paths = client.get("/openapi.json").json()["paths"]

    assert {
        "/health",
        "/sessions",
        "/sessions/{session_id}",
        "/sessions/{session_id}/document",
        "/sessions/{session_id}/changes",
        "/sessions/{session_id}/save",
        "/sessions/{session_id}/finish",
        "/sessions/{session_id}/card",
    } <= set(paths)


def test_next_question_is_the_one_the_policy_ranks_first(
    client: TestClient, api_runtime: Runtime
) -> None:
    session_id = _start(client)["session"]["session_id"]

    body = client.get(f"/sessions/{session_id}").json()

    expected = next_question(api_runtime.get(session_id).active.working_copy.state)
    assert expected is not None
    assert body["next_question"]["question_id"] == expected.question_id


async def test_closing_a_session_that_was_never_started_is_harmless(
    api_runtime: Runtime,
) -> None:
    """Shutdown should not care whether a session id it is given still exists."""
    await api_runtime.close("no-such-session")


def test_card_version_increments_from_existing(
    client: TestClient, api_runtime: Runtime, storage: FakeStorage
) -> None:
    """A second finished session for the same category mints v2, not another v1."""
    storage.documents["cards/index"] = {"beverages": 1}

    session_id = _start(client)["session"]["session_id"]
    _settle_everything(api_runtime, session_id)
    client.post(f"/sessions/{session_id}/finish")

    card = _await_card(client, session_id, wanted=CardStatus.READY)
    assert card["version"] == 2
    assert card["location"] == "cards/beverages/v2"
    assert "cards/beverages/v1" not in storage.documents, "the earlier version is untouched"


def test_card_build_is_idempotent(
    client: TestClient, api_runtime: Runtime, storage: FakeStorage
) -> None:
    """Finishing twice does not mint a second version."""
    session_id = _start(client)["session"]["session_id"]
    _settle_everything(api_runtime, session_id)

    client.post(f"/sessions/{session_id}/finish")
    _await_card(client, session_id, wanted=CardStatus.READY)
    client.post(f"/sessions/{session_id}/finish")
    card = _await_card(client, session_id, wanted=CardStatus.READY)

    assert card["version"] == 1
    assert "cards/beverages/v2" not in storage.documents
    assert client.get(f"/sessions/{session_id}").json()["status"] == SessionStatus.COMPLETE


def test_the_card_carries_uncertainty_through(
    client: TestClient, api_runtime: Runtime, storage: FakeStorage
) -> None:
    session_id = _start(client)["session"]["session_id"]
    _settle_everything(api_runtime, session_id)

    client.post(f"/sessions/{session_id}/finish")
    _await_card(client, session_id, wanted=CardStatus.READY)

    card = storage.documents["cards/beverages/v1"]
    unsettled = [entry for entry in card["meanings"] if not entry["settled"]]
    assert unsettled, "nothing was confirmed, so nothing is marked settled"
    assert {entry["state"] for entry in unsettled} <= {"unsure", "open", "set_aside"}


def test_finishing_writes_the_corrections_back_for_the_graph(
    client: TestClient, api_runtime: Runtime, storage: FakeStorage
) -> None:
    """The card tells the answering agent what things mean; the patch tells upstream."""
    session_id = _start(client)["session"]["session_id"]
    session = api_runtime.get(session_id)
    anchor = Anchor.parse("weekly_sales.meaning")
    engine = session.active.engine
    before = session.active.working_copy.state.note_for(anchor)
    assert before is not None

    engine.commit(
        engine.draft(
            anchors=(anchor,),
            deltas=(
                NoteDelta(
                    anchor=anchor,
                    before=before,
                    after=before.model_copy(
                        update={"text": "One row per product, per shop, per week."}
                    ),
                ),
            ),
            origin=ChangeOrigin.CHAT,
            actor="alex.manager",
        )
    )
    _settle_everything(api_runtime, session_id)
    client.post(f"/sessions/{session_id}/finish")

    card = _await_card(client, session_id, wanted=CardStatus.READY)
    assert card["patch_location"] == f"patches/beverages/{session_id}"

    patch = storage.documents[str(card["patch_location"])]
    entry = next(e for e in patch["entries"] if e["anchor"] == "weekly_sales.meaning")
    assert entry["upstream_path"] == "tables[weekly_sales].inferred_meaning"
    assert entry["inferred"] == before.text
    assert entry["agreed"] == "One row per product, per shop, per week."


# --- discovery --------------------------------------------------------------------


def test_categories_lists_what_can_be_interviewed(client: TestClient) -> None:
    body = client.get("/sessions").json()

    assert body["categories"] == [
        {"category_id": "beverages", "name": "Beverages", "session_id": None, "status": None}
    ]


def test_categories_names_the_session_already_open(client: TestClient) -> None:
    session_id = _start(client)["session"]["session_id"]

    listed = client.get("/sessions").json()["categories"][0]

    assert listed["session_id"] == session_id
    assert listed["status"] == SessionStatus.ACTIVE


# --- rebuilding the card ----------------------------------------------------------


def test_a_card_can_be_built_again(
    client: TestClient, api_runtime: Runtime, storage: FakeStorage
) -> None:
    """A build that did not survive can be redone without minting a new version."""
    session_id = _start(client)["session"]["session_id"]
    _settle_everything(api_runtime, session_id)
    client.post(f"/sessions/{session_id}/finish")
    _await_card(client, session_id, wanted=CardStatus.READY)
    del storage.documents["cards/beverages/v1"]

    response = client.post(f"/sessions/{session_id}/card/rebuild")
    card = _await_card(client, session_id, wanted=CardStatus.READY)

    assert response.status_code == 200
    assert card["version"] == 1, "the same sitting, written out again"
    assert "cards/beverages/v1" in storage.documents
    assert "cards/beverages/v2" not in storage.documents


def test_rebuilding_before_the_session_finished_is_refused(client: TestClient) -> None:
    session_id = _start(client)["session"]["session_id"]

    response = client.post(f"/sessions/{session_id}/card/rebuild")

    assert response.status_code == 422
    assert response.json()["code"] == "session_not_finishable"


def test_rebuilding_an_unknown_session_is_a_404(client: TestClient) -> None:
    assert client.post("/sessions/no-such-session/card/rebuild").status_code == 404
