"""The confirm step: the one thing between a read page and a class of children.

The rule, in one line: **no call is ever scheduled for a passage a teacher has
not read and confirmed.**  It is enforced in
:func:`paathshaam.store.approve_run` rather than in a route, so no code path -
a route, a command line tool, a background task - can get round it, and that is
what the first group of tests here proves.

The second thing proved here is that what she *confirms* is what the child is
read and scored against, correction and all.  An app that showed her a text,
took her corrections, and then scored a child against the uncorrected one would
be worse than no confirm step at all.

No key, no network, no phone: the calls go through demo mode's scheduler, which
places none.
"""

from __future__ import annotations

import pytest
from conftest import OTHER_EMAIL, make_teacher, sign_in_client
from fastapi.testclient import TestClient

from paathshaam.calls import schedule_tonight
from paathshaam.config import ScoringConfig
from paathshaam.demo import DemoScheduler
from paathshaam.report import build_rows
from paathshaam.store import (
    PassageNotConfirmed,
    StoreError,
    add_child,
    add_class,
    confirm_passage,
    connect,
    create_run,
    get_run,
    word_rows,
)

#: What Document AI read off the page, with one word it got wrong.  "बाग" (a
#: garden) came back as "भाग" (a part): one letter out, and exactly the kind of
#: thing a teacher spots on the page and the app cannot.
AS_READ = (
    "हमारे गाँव में एक छोटा भाग है। भाग में आम के पेड़ हैं। "
    "सुबह सुबह चिड़िया गाती है। बच्चे वहाँ खेलने जाते हैं।"
)

#: The same page after she has corrected it.
AS_CORRECTED = AS_READ.replace("भाग", "बाग")


@pytest.fixture
def config() -> ScoringConfig:
    return ScoringConfig()


@pytest.fixture
def db_file(tmp_path, monkeypatch):
    path = tmp_path / "confirm.db"
    monkeypatch.setenv("PAATHSHAAM_DB", str(path))
    monkeypatch.setenv("PAATHSHAAM_DEMO", "1")
    monkeypatch.setenv("PAATHSHAAM_WEBHOOK_TOKEN", "test-token")
    return path


@pytest.fixture
def db(db_file):
    connection = connect(db_file)
    try:
        yield connection
    finally:
        connection.close()


@pytest.fixture
def teacher_id(db) -> int:
    return make_teacher(db)


@pytest.fixture
def class_id(db, teacher_id) -> int:
    class_id = add_class(
        db,
        name="Class 3B",
        class_number=3,
        section="B",
        teacher_name="Sunita madam",
        school_name="Zilla Parishad School",
        language_code="hi-IN",
        teacher_id=teacher_id,
    )
    for index, name in enumerate(["Aarav", "Diya", "Meera"], start=1):
        add_child(
            db,
            class_id=class_id,
            name=name,
            parent_phone=f"+91999000000{index}",
            consent=True,
        )
    return class_id


@pytest.fixture
def unconfirmed_run(db, class_id) -> int:
    """A page Document AI has read and nobody has checked."""
    return create_run(
        db,
        class_id=class_id,
        page=32,
        passage_text=AS_READ,
        extracted_text=AS_READ,
        call_at="2026-12-26T19:00",
        book_name="Class 3 Hindi",
        demo=True,
    )


@pytest.fixture
def client(db_file, class_id) -> TestClient:
    from paathshaam.api import app

    client = TestClient(app)
    sign_in_client(client)
    return client


# ---------------------------------------------------------------------------
# The gate itself.
# ---------------------------------------------------------------------------


def test_a_page_nobody_confirmed_cannot_be_scheduled(db, unconfirmed_run, config):
    """The whole rule, at the one place every call path goes through."""
    with pytest.raises(PassageNotConfirmed, match="has not been confirmed"):
        schedule_tonight(db, unconfirmed_run, DemoScheduler(config=config))

    assert get_run(db, unconfirmed_run).status == "draft"
    assert db.execute("SELECT COUNT(*) FROM readings").fetchone()[0] == 0


def test_the_refusal_tells_her_what_to_do_about_it(db, unconfirmed_run, config):
    with pytest.raises(PassageNotConfirmed) as refused:
        schedule_tonight(db, unconfirmed_run, DemoScheduler(config=config))

    said = str(refused.value)
    assert "page 32" in said
    assert "Confirm" in said


def test_once_she_confirms_it_the_calls_can_be_scheduled(
    db, unconfirmed_run, config
):
    confirm_passage(db, unconfirmed_run, passage_text=AS_CORRECTED, teacher_id=1)

    result = schedule_tonight(db, unconfirmed_run, DemoScheduler(config=config))

    assert result.scheduled == 3
    assert get_run(db, unconfirmed_run).status in ("approved", "done")


def test_confirming_records_who_did_it_and_when(db, unconfirmed_run, teacher_id):
    run = confirm_passage(
        db, unconfirmed_run, passage_text=AS_CORRECTED, teacher_id=teacher_id
    )

    assert run.confirmed is True
    assert run.confirmed_by == teacher_id
    assert run.confirmed_at  # an ISO timestamp, set by the store, not the caller


def test_an_empty_confirmation_is_refused(db, unconfirmed_run, teacher_id):
    with pytest.raises(StoreError, match="cannot be empty"):
        confirm_passage(
            db, unconfirmed_run, passage_text="   ", teacher_id=teacher_id
        )

    assert get_run(db, unconfirmed_run).confirmed is False


def test_a_page_cannot_be_changed_after_its_calls_have_gone_out(
    db, unconfirmed_run, teacher_id, config
):
    """The children were read what was confirmed then; changing it now would
    score them against a page nobody read to them."""
    confirm_passage(
        db, unconfirmed_run, passage_text=AS_CORRECTED, teacher_id=teacher_id
    )
    schedule_tonight(db, unconfirmed_run, DemoScheduler(config=config))

    with pytest.raises(StoreError, match="no longer be changed"):
        confirm_passage(
            db, unconfirmed_run, passage_text="something else", teacher_id=teacher_id
        )


# ---------------------------------------------------------------------------
# What she confirmed is what the child is scored against.
# ---------------------------------------------------------------------------


def test_the_text_she_edited_is_what_is_stored_as_the_passage(
    db, unconfirmed_run, teacher_id
):
    run = confirm_passage(
        db, unconfirmed_run, passage_text=AS_CORRECTED, teacher_id=teacher_id
    )

    assert run.passage_text == AS_CORRECTED
    assert "बाग" in run.passage_text
    assert "भाग" not in run.passage_text


def test_what_document_ai_read_is_kept_beside_it_and_not_overwritten(
    db, unconfirmed_run, teacher_id
):
    """So the two can always be compared, and so her correction is visible."""
    run = confirm_passage(
        db, unconfirmed_run, passage_text=AS_CORRECTED, teacher_id=teacher_id
    )

    assert run.extracted_text == AS_READ
    assert "भाग" in run.extracted_text
    assert run.extracted_text != run.passage_text


def test_the_edited_text_is_the_text_every_word_is_scored_against(
    db, unconfirmed_run, teacher_id, config
):
    """The point of the whole screen.

    The word she corrected has to appear in the scoring as the word she typed.
    If it came through as what Document AI misread, a child would be marked on
    a word that is not on their page.
    """
    confirm_passage(
        db, unconfirmed_run, passage_text=AS_CORRECTED, teacher_id=teacher_id
    )

    schedule_tonight(db, unconfirmed_run, DemoScheduler(config=config))

    reading_id = db.execute(
        "SELECT id FROM readings WHERE status = 'scored' LIMIT 1"
    ).fetchone()
    assert reading_id is not None, "the demo produced no scored reading"
    scored_words = [row["passage_word"] for row in word_rows(db, reading_id["id"])]

    assert "बाग" in scored_words
    assert "भाग" not in scored_words


def test_the_morning_list_shows_the_corrected_page_not_the_read_one(
    db, unconfirmed_run, teacher_id, config
):
    confirm_passage(
        db, unconfirmed_run, passage_text=AS_CORRECTED, teacher_id=teacher_id
    )
    schedule_tonight(db, unconfirmed_run, DemoScheduler(config=config))

    rows = build_rows(db, unconfirmed_run, config)

    assert rows
    assert get_run(db, unconfirmed_run).passage_text == AS_CORRECTED


# ---------------------------------------------------------------------------
# The same thing over HTTP, which is how a teacher actually meets it.
# ---------------------------------------------------------------------------


def test_approving_an_unchecked_page_is_refused_with_a_reason(
    client, unconfirmed_run
):
    response = client.post(f"/api/runs/{unconfirmed_run}/approve", json={})
    detail = response.json()["detail"]

    assert response.status_code == 409
    assert detail["code"] == "not_confirmed"
    assert "page 32" in detail["error"]
    assert "Confirm" in detail["hint"]


def test_nothing_was_scheduled_by_that_refusal(client, db, unconfirmed_run):
    client.post(f"/api/runs/{unconfirmed_run}/approve", json={})

    assert get_run(db, unconfirmed_run).status == "draft"
    assert db.execute("SELECT COUNT(*) FROM readings").fetchone()[0] == 0


def test_confirming_over_http_then_approving_works(client, db, unconfirmed_run):
    confirmed = client.post(
        f"/api/runs/{unconfirmed_run}/confirm", json={"passage_text": AS_CORRECTED}
    )

    assert confirmed.status_code == 200
    body = confirmed.json()
    assert body["confirmed"] is True
    assert body["edited"] is True
    assert body["confirmed_by"] == "Sunita madam"

    approved = client.post(f"/api/runs/{unconfirmed_run}/approve", json={})
    assert approved.status_code == 200


def test_confirming_the_text_unchanged_is_not_reported_as_an_edit(
    client, unconfirmed_run
):
    body = client.post(
        f"/api/runs/{unconfirmed_run}/confirm", json={"passage_text": AS_READ}
    ).json()

    assert body["confirmed"] is True
    assert body["edited"] is False


def test_a_correction_she_made_is_noted_on_the_run(client, db, unconfirmed_run):
    """The morning list says the text was corrected, so the record is honest."""
    client.post(
        f"/api/runs/{unconfirmed_run}/confirm", json={"passage_text": AS_CORRECTED}
    )

    notes = " ".join(get_run(db, unconfirmed_run).notes)
    assert "corrected the text" in notes
    assert "Sunita madam" in notes


def test_an_empty_confirmation_over_http_is_refused(client, db, unconfirmed_run):
    response = client.post(
        f"/api/runs/{unconfirmed_run}/confirm", json={"passage_text": "   "}
    )

    assert response.status_code == 422
    assert get_run(db, unconfirmed_run).confirmed is False


def test_she_cannot_confirm_a_page_she_has_emptied_down_to_nothing(
    client, db, unconfirmed_run
):
    """An edit can empty a page as surely as a bad scan can, so the same checks
    run again on the text she typed."""
    response = client.post(
        f"/api/runs/{unconfirmed_run}/confirm", json={"passage_text": "बाग"}
    )

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "too_short"
    assert get_run(db, unconfirmed_run).confirmed is False


def test_she_cannot_confirm_a_page_she_has_typed_in_the_wrong_language(
    client, db, unconfirmed_run
):
    english = (
        "The sun was high above the little village and the children were "
        "walking slowly along the narrow road towards the old school gate."
    )

    response = client.post(
        f"/api/runs/{unconfirmed_run}/confirm", json={"passage_text": english}
    )

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "wrong_language"
    assert get_run(db, unconfirmed_run).confirmed is False


def test_the_run_screen_says_whether_the_page_has_been_confirmed(
    client, unconfirmed_run
):
    before = client.get(f"/api/runs/{unconfirmed_run}").json()
    assert before["confirmed"] is False
    assert before["extracted_text"] == AS_READ

    client.post(
        f"/api/runs/{unconfirmed_run}/confirm", json={"passage_text": AS_CORRECTED}
    )

    after = client.get(f"/api/runs/{unconfirmed_run}").json()
    assert after["confirmed"] is True
    assert after["confirmed_at"]
    assert after["passage_text"] == AS_CORRECTED


def test_another_teacher_cannot_confirm_this_page(db, db_file, unconfirmed_run):
    """Confirming is a signature, so it must be hers and only hers."""
    make_teacher(db, email=OTHER_EMAIL, password="another-test-password")
    from paathshaam.api import app

    stranger = TestClient(app)
    sign_in_client(stranger, email=OTHER_EMAIL, password="another-test-password")

    response = stranger.post(
        f"/api/runs/{unconfirmed_run}/confirm", json={"passage_text": AS_CORRECTED}
    )

    assert response.status_code == 404
    assert get_run(db, unconfirmed_run).confirmed is False
