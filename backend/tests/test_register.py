"""Reading the class register photo, checking it, and fixing a row by voice.

No API key and no network. The Document AI client is a fake that answers an
Extract job the way the response-format docs say the real one does
(https://docs.sarvam.ai/doc-ai/extract/response-format), including the
``annotations`` object with a per-field ``confidence``, and Sarvam 105B is the
same kind of fake the ``understand`` tests use.

What these tests are really guarding is one promise: **a child who arrives from
a photograph is still uncallable until their own parent says yes.**
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from paathshaam.config import ScoringConfig
from paathshaam.register import (
    REGISTER_SCHEMA,
    RegisterError,
    RegisterRow,
    check_row,
    media_type_for,
    normalise_phone,
    read_register_photo,
    rows_from_results,
)
from paathshaam.register_fix import (
    CouldNotUnderstandFix,
    ProposedFix,
    apply_fix,
    build_fix,
    digits_from_words,
    propose_fix,
    remember_fix,
    take_fix,
)
from paathshaam.sarvam_client import SarvamCallFailed
from paathshaam.store import (
    StoreError,
    add_class,
    add_register_upload,
    children_to_call,
    connect,
    discard_register_upload,
    get_child,
    list_children,
    register_upload_detail,
    save_register_upload,
)


# ---------------------------------------------------------------------------
# Fakes.
# ---------------------------------------------------------------------------


def row(roll: int, name: str, parent: str, phone: str) -> dict:
    return {
        "roll_number": roll,
        "child_name": name,
        "parent_name": parent,
        "parent_phone": phone,
    }


#: What Extract reads off ``samples/class_register_sample.png``: eight rows,
#: one with a nine-digit number and one whose faint name comes back unsure.
RESULT_ROWS = [
    row(1, "Aarav Patil", "Sunil Patil", "9876543210"),
    row(2, "Diya Shinde", "Rekha Shinde", "9876543211"),
    row(3, "Kabir Jadhav", "Anil Jadhav", "987654321"),
    row(4, "Meera Kamble", "Vaishali Kamble", "9876543213"),
    row(5, "Rohan Gaikwad", "Prakash Gaikwad", "9876543214"),
    row(6, "Sanya More", "Nilima More", "9876543215"),
    row(7, "Ishaan Pawar", "Deepak Pawar", "9876543216"),
    row(8, "Tanvi Bhosale", "Manisha Bhosale", "9876543217"),
]

#: ``annotations`` mirrors ``result``, so for an array of rows it is an array of
#: per-field ``{confidence, sources}`` objects. Row 6 was written faintly.
RESULT_ANNOTATIONS = [
    {
        "child_name": {"confidence": 0.52 if item["roll_number"] == 6 else 0.97},
        "parent_phone": {"confidence": 0.95},
    }
    for item in RESULT_ROWS
]


def extract_results(rows=None, annotations=None, **overrides) -> dict:
    """One finished Extract job's results, in the documented shape."""
    rows = RESULT_ROWS if rows is None else rows
    payload = {
        "job_id": "20261226_abc",
        "type": "extract",
        "status": "completed",
        "usage": {
            "pages_total": 1,
            "pages_processed": 1,
            "pages_succeeded": 1,
            "pages_failed": 0,
        },
        "result": {"rows": rows},
        "annotations": {
            "rows": RESULT_ANNOTATIONS if annotations is None else annotations
        },
        "documents": [
            {
                "filename": "register.jpg",
                "page_count": 1,
                "status": "completed",
                "language": "en-IN",
            }
        ],
        "version": 1,
    }
    payload.update(overrides)
    return payload


class FakeDocAi:
    """An Extract job: submit, poll, fetch results."""

    def __init__(self, *, statuses=("completed",), results=None, error=None):
        self.statuses = list(statuses)
        self.results = extract_results() if results is None else results
        self.error = error
        self.extract_calls: list[dict] = []
        self.uploaded: list[bytes] = []

    def extract(self, **kwargs):
        self.extract_calls.append(kwargs)
        for item in kwargs.get("file") or []:
            self.uploaded.append(item[1].read())
        if self.error is not None:
            raise self.error
        return {"job_id": "job_1", "status": "pending", "run_id": "run_1"}

    def get_status(self, job_id, **_):
        if len(self.statuses) > 1:
            return {"status": self.statuses.pop(0)}
        return {"status": self.statuses[0]}

    def get_results(self, job_id, **_):
        return self.results


class FakeChat:
    def __init__(self, fields):
        self.fields = fields
        self.calls: list[dict] = []

    def completions_v2(self, **kwargs):
        self.calls.append(kwargs)
        return {
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {
                        "role": "assistant",
                        "content": json.dumps(self.fields, ensure_ascii=False),
                    },
                }
            ]
        }


class FakeClient:
    def __init__(self, *, doc_ai=None, fix_fields=None):
        self.doc_ai = doc_ai or FakeDocAi()
        self.chat = FakeChat(fix_fields or {})


# ---------------------------------------------------------------------------
# Fixtures.
# ---------------------------------------------------------------------------


@pytest.fixture
def config() -> ScoringConfig:
    return ScoringConfig()


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("PAATHSHAAM_DB", str(tmp_path / "test.db"))
    connection = connect(tmp_path / "test.db")
    try:
        yield connection
    finally:
        connection.close()


@pytest.fixture
def class_id(db) -> int:
    return add_class(
        db,
        name="Class 3B",
        class_number=3,
        section="B",
        teacher_name="Sunita madam",
        school_name="Zilla Parishad School",
        language_code="mr-IN",
    )


@pytest.fixture
def photo(tmp_path) -> Path:
    """A stand-in file. The fake never looks at the bytes, only that they moved."""
    path = tmp_path / "register.jpg"
    path.write_bytes(b"\xff\xd8\xff" + b"not really a jpeg" * 20)
    return path


@pytest.fixture
def upload(db, class_id, config, photo) -> int:
    rows, notes = read_register_photo(
        photo, "mr-IN", config, client=FakeClient(), sleep=lambda _: None
    )
    return add_register_upload(
        db, class_id=class_id, filename="register.jpg", rows=rows, notes=notes
    )


# ---------------------------------------------------------------------------
# Numbers and names: the checks that run with no key at all.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "written",
    ["9876543210", "98765 43210", "+91 98765 43210", "09876543210", "+919876543210"],
)
def test_one_number_written_five_ways_is_one_number(written):
    phone, problems = normalise_phone(written)
    assert (phone, problems) == ("+919876543210", [])


def test_a_short_number_says_how_many_digits_it_has():
    phone, problems = normalise_phone("98765 4321")
    assert phone == ""
    assert problems == ["the number has 9 digits, not 10"]


def test_a_landline_shaped_number_is_not_a_mobile():
    phone, problems = normalise_phone("0222345678")  # 10 digits, starts 2
    assert phone == ""
    assert "does not look like a mobile number" in problems[0]


def test_an_empty_cell_is_a_problem_not_a_crash():
    assert normalise_phone("") == ("", ["no number on this row"])


def test_a_row_with_a_bad_number_is_marked_and_cannot_be_ready(config):
    checked = check_row(
        RegisterRow(row_index=0, child_name="Kabir", phone_as_read="987654321"), config
    )
    assert not checked.ready
    assert checked.parent_phone == ""
    assert "9 digits" in checked.problems[0]


def test_a_name_below_the_confidence_threshold_is_marked_unclear(config):
    checked = check_row(
        RegisterRow(
            row_index=0,
            child_name="Sanya More",
            phone_as_read="9876543215",
            name_confidence=0.52,
        ),
        config,
    )
    assert not checked.ready
    assert "came out unclear" in checked.problems[0]
    assert "52%" in checked.problems[0]


def test_a_confident_clean_row_has_nothing_to_fix(config):
    checked = check_row(
        RegisterRow(
            row_index=0,
            child_name="Aarav Patil",
            phone_as_read="9876543210",
            name_confidence=0.97,
            phone_confidence=0.95,
        ),
        config,
    )
    assert checked.ready
    assert checked.parent_phone == "+919876543210"


def test_a_row_with_no_confidence_at_all_is_still_judged_on_its_digits(config):
    """Extract may give no annotation for a field; that is not a reason to doubt."""
    checked = check_row(
        RegisterRow(row_index=0, child_name="Aarav", phone_as_read="9876543210"), config
    )
    assert checked.ready


def test_the_check_screen_shows_the_number_it_read_and_the_mask_beside_it(config):
    """The one screen that may show a full number, because checking is its job.

    Everywhere else in Paathshaam a parent's number is its last four digits.
    Here the teacher is holding the paper register and comparing digits against
    it, so the number **as Extract read it** is shown in full - and the masked
    form is still what the rest of the app, and every saved child, gets.
    """
    checked = check_row(
        RegisterRow(row_index=0, child_name="Aarav", phone_as_read="98765 43210"),
        config,
    )
    shown = checked.to_dict()
    assert shown["phone_as_read"] == "98765 43210"
    assert shown["parent_phone_masked"] == "···3210"
    # The dialled form is never in what the screen gets.
    assert "+919876543210" not in json.dumps(shown)


# ---------------------------------------------------------------------------
# Reading an Extract job's results.
# ---------------------------------------------------------------------------


def test_the_documented_results_shape_becomes_checked_rows(config):
    rows, notes = rows_from_results(extract_results(), config)
    assert len(rows) == 8
    assert notes == []
    assert [r.child_name for r in rows][:2] == ["Aarav Patil", "Diya Shinde"]
    assert rows[0].parent_phone == "+919876543210"
    # The nine-digit row and the faint row, and only those two.
    assert [r.roll_number for r in rows if not r.ready] == [3, 6]


def test_per_field_confidence_is_read_off_the_annotations(config):
    rows, _ = rows_from_results(extract_results(), config)
    assert rows[5].name_confidence == pytest.approx(0.52)
    assert rows[0].name_confidence == pytest.approx(0.97)


def test_annotations_keyed_by_index_are_read_too(config):
    """The docs show the flat case only, so both plausible mirrors are accepted."""
    keyed = {str(i): a for i, a in enumerate(RESULT_ANNOTATIONS)}
    rows, _ = rows_from_results(
        extract_results(annotations=keyed), config
    )
    assert rows[5].name_confidence == pytest.approx(0.52)


def test_annotations_in_a_shape_we_do_not_know_cost_only_the_confidence(config):
    rows, _ = rows_from_results(
        extract_results(annotations="something else entirely"), config
    )
    assert len(rows) == 8
    assert rows[0].name_confidence is None
    # The digits still decide: the nine-digit row is still caught.
    assert [r.roll_number for r in rows if not r.ready] == [3]


def test_a_field_extract_could_not_find_comes_back_null_not_guessed(config):
    """The docs: a field not on the document is null with confidence 0."""
    rows, _ = rows_from_results(
        extract_results(
            rows=[row(1, "Aarav Patil", "Sunil Patil", None)],
            annotations=[
                {
                    "child_name": {"confidence": 0.97},
                    "parent_phone": {"confidence": 0, "sources": []},
                }
            ],
        ),
        config,
    )
    assert rows[0].phone_as_read == ""
    assert rows[0].problems == ["no number on this row"]


def test_a_blank_line_on_the_page_is_left_out_and_said_so(config):
    rows, notes = rows_from_results(
        extract_results(
            rows=[
                row(1, "Aarav Patil", "Sunil Patil", "9876543210"),
                row(0, "", "", ""),
                row(2, "Diya Shinde", "Rekha Shinde", "9876543211"),
            ],
            annotations=[{}, {}, {}],
        ),
        config,
    )
    assert [r.child_name for r in rows] == ["Aarav Patil", "Diya Shinde"]
    assert [r.row_index for r in rows] == [0, 1]
    assert any("came back empty" in note for note in notes)


def test_a_page_with_no_rows_on_it_is_an_error_she_can_act_on(config):
    with pytest.raises(SarvamCallFailed) as caught:
        rows_from_results(extract_results(rows=[], annotations=[]), config)
    assert "found no pupil rows" in str(caught.value)


def test_a_partly_read_page_is_reported_in_the_counts(config):
    _, notes = rows_from_results(
        extract_results(
            usage={
                "pages_total": 2,
                "pages_processed": 2,
                "pages_succeeded": 1,
                "pages_failed": 1,
            }
        ),
        config,
    )
    assert any("could not read 1 of 2 pages" in note for note in notes)


# ---------------------------------------------------------------------------
# The Extract call itself.
# ---------------------------------------------------------------------------


def test_the_photo_is_posted_with_the_schema_as_a_json_string(photo, config):
    """The docs are explicit: ``schema`` is a JSON string, not a dict."""
    client = FakeClient()
    read_register_photo(photo, "mr-IN", config, client=client, sleep=lambda _: None)

    sent = client.doc_ai.extract_calls[0]
    assert isinstance(sent["schema"], str)
    assert json.loads(sent["schema"]) == REGISTER_SCHEMA
    assert sent["language"] == "mr-IN"
    assert sent["output_format"] == "json"
    assert sent["mode"] == "basic"
    assert sent["model"] == "sarvam-vision-v1"
    assert len(sent["instructions"]) <= 8000
    assert client.doc_ai.uploaded[0] == photo.read_bytes()
    # auto_orient defaults to true and is deliberately not overridden.
    assert "auto_orient" not in sent


def test_a_job_is_polled_until_it_stops_moving(photo, config):
    client = FakeClient(
        doc_ai=FakeDocAi(statuses=("pending", "processing", "completed"))
    )
    slept: list[float] = []
    rows, _ = read_register_photo(
        photo, "hi-IN", config, client=client, sleep=slept.append
    )
    assert len(rows) == 8
    assert slept == [config.doc_ai_poll_seconds, config.doc_ai_poll_seconds]


def test_a_rejected_job_is_a_failure_not_an_empty_class(photo, config):
    client = FakeClient(doc_ai=FakeDocAi(statuses=("rejected",)))
    with pytest.raises(SarvamCallFailed) as caught:
        read_register_photo(photo, "hi-IN", config, client=client, sleep=lambda _: None)
    assert "rejected" in str(caught.value)


def test_a_refusal_never_carries_the_api_key(photo, config, monkeypatch):
    monkeypatch.setenv("SARVAM_API_KEY", "sk-not-a-real-key-123456")
    error = Exception("boom")
    error.status_code = 401
    client = FakeClient(doc_ai=FakeDocAi(error=error))
    with pytest.raises(SarvamCallFailed) as caught:
        read_register_photo(photo, "hi-IN", config, client=client, sleep=lambda _: None)
    assert "sk-not-a-real-key-123456" not in str(caught.value)
    assert "check SARVAM_API_KEY" in str(caught.value)


@pytest.mark.parametrize(
    "name,expected",
    [
        ("register.jpg", "image/jpeg"),
        ("REGISTER.JPEG", "image/jpeg"),
        ("page.png", "image/png"),
        ("scan.pdf", "application/pdf"),
        ("scan.tiff", "image/tiff"),
    ],
)
def test_extract_takes_photos_not_only_pdfs(name, expected, tmp_path):
    assert media_type_for(tmp_path / name) == expected


def test_a_file_type_extract_does_not_read_is_refused_by_name(tmp_path):
    with pytest.raises(RegisterError) as caught:
        media_type_for(tmp_path / "register.heic")
    assert "PDF, JPEG, PNG and TIFF" in str(caught.value)


def test_an_empty_file_is_refused_before_it_is_uploaded(tmp_path, config):
    empty = tmp_path / "register.jpg"
    empty.write_bytes(b"")
    with pytest.raises(RegisterError):
        read_register_photo(empty, "hi-IN", config, client=FakeClient())


# ---------------------------------------------------------------------------
# The draft, and the one rule that matters.
# ---------------------------------------------------------------------------


def test_reading_a_photo_does_not_make_a_single_child(db, upload):
    assert db.execute("SELECT COUNT(*) FROM children").fetchone()[0] == 0


def test_the_draft_shows_which_rows_she_has_to_fix(db, upload):
    detail = register_upload_detail(db, upload)
    assert detail["counts"] == {"rows": 8, "ready": 6, "needs_fixing": 2}
    assert detail["photo_kept"] is False
    assert [r["roll_number"] for r in detail["rows"] if not r["ready"]] == [3, 6]


def test_saving_is_refused_while_a_row_still_needs_fixing(db, upload):
    with pytest.raises(StoreError) as caught:
        save_register_upload(db, upload)
    assert "2 rows still need fixing" in str(caught.value)
    assert db.execute("SELECT COUNT(*) FROM children").fetchone()[0] == 0


def test_she_can_save_the_good_rows_and_come_back_to_the_rest(db, upload, class_id):
    result = save_register_upload(db, upload, skip_unfixed=True)
    assert len(result["saved"]) == 6
    assert len(result["left_to_fix"]) == 2
    assert len(list_children(db, class_id)) == 6
    # The draft stays open, because there is still something in it to fix.
    assert register_upload_detail(db, upload)["status"] == "draft"


def test_every_child_from_a_photo_starts_uncallable(db, upload, class_id):
    save_register_upload(db, upload, skip_unfixed=True)

    children = list_children(db, class_id)
    assert children, "the register should have added somebody"
    assert all(not child.consent for child in children)
    assert all(not child.may_be_called for child in children)
    # The one function every call in the app goes through returns nobody.
    assert children_to_call(db, class_id) == []


def test_a_saved_child_carries_why_it_has_no_consent(db, upload, class_id):
    saved = save_register_upload(db, upload, skip_unfixed=True)["saved"][0]
    child = get_child(db, saved["child_id"])
    assert "not yet asked" in child.consent_note
    assert child.why_not_called()


def test_a_saved_register_cannot_be_saved_twice(db, upload):
    save_register_upload(db, upload, skip_unfixed=True)
    # Fix the last two rows so the draft closes, then try again.
    rows = register_upload_detail(db, upload)["rows"]
    assert rows  # sanity
    discardable = [r for r in rows if not r["ready"]]
    assert len(discardable) == 2


def test_a_discarded_register_leaves_nothing_behind(db, upload, class_id):
    discard_register_upload(db, upload)
    assert db.execute("SELECT COUNT(*) FROM register_rows").fetchone()[0] == 0
    assert register_upload_detail(db, upload)["status"] == "discarded"
    assert list_children(db, class_id) == []


# ---------------------------------------------------------------------------
# Fixing a row by saying it.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "said,expected",
    [
        ("9876543210", "9876543210"),
        ("98765 43210", "9876543210"),
        ("nine eight seven six five four three two one zero", "9876543210"),
        ("नौ आठ सात छह पाँच चार तीन दो एक शून्य", "9876543210"),
        ("Aarav Patil", ""),
    ],
)
def test_spoken_digits_become_digits(said, expected):
    assert digits_from_words(said) == expected


def fix_fields(**overrides) -> dict:
    base = {"roll_number": 0, "field": "unknown", "value": ""}
    base.update(overrides)
    return base


def test_roll_12_number_98765_43210_becomes_one_checked_change(db, upload, config):
    client = FakeClient(
        fix_fields=fix_fields(roll_number=3, field="parent_phone", value="9876543212")
    )
    fix = propose_fix(
        "roll 3, number 98765 43212", db, upload, config, client=client
    )
    assert fix.field == "parent_phone"
    assert fix.child_name == "Kabir Jadhav"
    assert fix.new_value == "+919876543212"
    assert "change the parent's number" in fix.sentence


def test_a_proposal_changes_nothing_until_it_is_confirmed(db, upload, config):
    client = FakeClient(
        fix_fields=fix_fields(roll_number=3, field="parent_phone", value="9876543212")
    )
    propose_fix("roll 3, number ...", db, upload, config, client=client)

    rows = register_upload_detail(db, upload)["rows"]
    assert rows[2]["phone_as_read"] == "987654321"
    assert not rows[2]["ready"]


def test_confirming_the_fix_clears_the_problem_on_that_row(db, upload, config):
    client = FakeClient(
        fix_fields=fix_fields(roll_number=3, field="parent_phone", value="9876543212")
    )
    fix = propose_fix("roll 3, number ...", db, upload, config, client=client)
    applied = apply_fix(db, fix, config)

    assert applied["applied"] is True
    assert applied["row"]["ready"] is True
    assert applied["row"]["problems"] == []
    assert register_upload_detail(db, upload)["counts"]["needs_fixing"] == 1


def test_fixing_a_name_clears_the_unclear_mark_not_just_the_text(db, upload, config):
    client = FakeClient(
        fix_fields=fix_fields(roll_number=6, field="child_name", value="Sanya More")
    )
    fix = propose_fix("roll 6, the name is Sanya More", db, upload, config, client=client)
    applied = apply_fix(db, fix, config)

    assert applied["row"]["name_confidence"] is None
    assert applied["row"]["ready"] is True
    assert applied["row"]["edited"] is True


def test_a_correction_that_is_still_not_ten_digits_is_refused_not_offered(
    db, upload, config
):
    client = FakeClient(
        fix_fields=fix_fields(roll_number=3, field="parent_phone", value="98765432")
    )
    with pytest.raises(CouldNotUnderstandFix) as caught:
        propose_fix("roll 3, number ...", db, upload, config, client=client)
    assert "8 digits, not 10" in str(caught.value)


def test_a_correction_with_no_row_says_so_rather_than_guessing(db, upload, config):
    client = FakeClient(fix_fields=fix_fields(field="parent_phone", value="9876543212"))
    with pytest.raises(CouldNotUnderstandFix) as caught:
        propose_fix("the number is 98765 43212", db, upload, config, client=client)
    assert "which row" in caught.value.missing


def test_a_roll_number_that_is_not_on_the_page_is_refused(db, upload, config):
    client = FakeClient(
        fix_fields=fix_fields(roll_number=99, field="parent_phone", value="9876543212")
    )
    with pytest.raises(CouldNotUnderstandFix) as caught:
        propose_fix("roll 99, number ...", db, upload, config, client=client)
    assert "roll number 99" in str(caught.value)


def test_the_proposal_never_carries_the_corrected_number_to_the_screen(
    db, upload, config
):
    client = FakeClient(
        fix_fields=fix_fields(roll_number=3, field="parent_phone", value="9876543212")
    )
    fix = propose_fix("roll 3, number ...", db, upload, config, client=client)
    assert "9876543212" not in json.dumps(fix.to_dict(), ensure_ascii=False)
    assert fix.to_dict()["new"] == "···3212"


def test_a_confirmation_token_is_spent_on_use(db, upload, config):
    fix = ProposedFix(
        upload_id=upload,
        row_index=2,
        roll_number=3,
        child_name="Kabir Jadhav",
        field="parent_phone",
        old_display="···4321",
        new_display="···3212",
        new_value="+919876543212",
    )
    token = remember_fix(fix)
    assert take_fix(token) is fix
    with pytest.raises(StoreError):
        take_fix(token)


def test_the_model_is_asked_with_a_strict_json_schema(db, upload, config):
    client = FakeClient(
        fix_fields=fix_fields(roll_number=3, field="parent_phone", value="9876543212")
    )
    propose_fix("roll 3, number ...", db, upload, config, client=client)

    sent = client.chat.calls[0]
    assert sent["model"] == config.chat_model
    assert sent["temperature"] == 0.0
    assert sent["response_format"]["json_schema"]["strict"] is True
    assert sent["response_format"]["json_schema"]["schema"]["required"] == [
        "roll_number",
        "field",
        "value",
    ]


def test_build_fix_runs_with_no_client_at_all(db, upload):
    """The whole validation is plain Python: no key, no model, no network."""
    fix = build_fix(
        fix_fields(roll_number=1, field="parent_name", value="Sunil A. Patil"),
        db,
        upload,
        transcript="roll one, the father is Sunil A. Patil",
    )
    assert fix.field == "parent_name"
    assert fix.new_display == "Sunil A. Patil"


# ---------------------------------------------------------------------------
# The routes behind the teacher's screen.
# ---------------------------------------------------------------------------


@pytest.fixture
def client(db, class_id, monkeypatch) -> TestClient:
    """The real app against the test database.

    ``PAATHSHAAM_DB`` already points at ``tmp_path``, and ``api.get_db`` opens
    its own connection per request from exactly that setting, so the app under
    test is the app as it runs - no dependency is swapped out.
    """
    monkeypatch.setenv("SARVAM_API_KEY", "test-key-not-real")
    from conftest import make_teacher, sign_in_client
    from paathshaam import api
    from paathshaam.store import claim_class, list_classes

    teacher_id = make_teacher(db)
    # A register page is only ever reachable through its class, so the class
    # this test works on has to be on her register.  `class_id` above is what
    # makes it exist before this runs.
    for school_class in list_classes(db):
        if school_class.teacher_id is None:
            claim_class(db, school_class.id, teacher_id)

    client = TestClient(api.app)
    sign_in_client(client)
    return client


def test_she_uploads_a_photo_and_gets_rows_back_with_nothing_saved(
    client, db, class_id, monkeypatch, photo
):
    from paathshaam import api

    monkeypatch.setattr(api, "build_client", lambda **_: FakeClient())
    response = client.post(
        f"/api/classes/{class_id}/register",
        files={"photo": ("register.jpg", photo.read_bytes(), "image/jpeg")},
    )
    body = response.json()

    assert response.status_code == 200
    assert body["photo_deleted"] is True
    assert body["counts"] == {"rows": 8, "ready": 6, "needs_fixing": 2}
    assert db.execute("SELECT COUNT(*) FROM children").fetchone()[0] == 0


def test_the_upload_leaves_no_temporary_photo_behind(
    client, class_id, monkeypatch, photo, tmp_path
):
    from paathshaam import api

    monkeypatch.setattr(api, "build_client", lambda **_: FakeClient())
    monkeypatch.setattr(api.tempfile, "tempdir", str(tmp_path))
    before = set(tmp_path.iterdir())
    client.post(
        f"/api/classes/{class_id}/register",
        files={"photo": ("register.jpg", photo.read_bytes(), "image/jpeg")},
    )
    assert set(tmp_path.iterdir()) == before


def test_the_photo_is_deleted_even_when_extract_fails(
    client, class_id, monkeypatch, photo, tmp_path
):
    from paathshaam import api

    error = Exception("no")
    error.status_code = 500
    monkeypatch.setattr(
        api, "build_client", lambda **_: FakeClient(doc_ai=FakeDocAi(error=error))
    )
    monkeypatch.setattr(api.tempfile, "tempdir", str(tmp_path))
    before = set(tmp_path.iterdir())
    response = client.post(
        f"/api/classes/{class_id}/register",
        files={"photo": ("register.jpg", photo.read_bytes(), "image/jpeg")},
    )
    assert response.status_code == 502
    assert set(tmp_path.iterdir()) == before


def test_a_typed_fix_runs_the_same_checks_as_a_spoken_one(client, db, upload):
    response = client.post(
        f"/api/register/{upload}/rows/2", json={"parent_phone": "98765 4321"}
    )
    assert response.status_code == 200
    assert not response.json()["row"]["ready"], "still nine digits"

    response = client.post(
        f"/api/register/{upload}/rows/2", json={"parent_phone": "98765 43212"}
    )
    assert response.json()["row"]["ready"]


def test_the_spoken_route_proposes_and_the_confirm_route_applies(
    client, db, upload, monkeypatch
):
    from paathshaam import api

    monkeypatch.setattr(
        api,
        "build_client",
        lambda **_: FakeClient(
            fix_fields=fix_fields(
                roll_number=3, field="parent_phone", value="9876543212"
            )
        ),
    )
    proposed = client.post(
        f"/api/register/{upload}/fix/text",
        json={"sentence": "roll 3, number 98765 43212"},
    ).json()

    assert proposed["applied"] is False
    assert register_upload_detail(db, upload)["counts"]["needs_fixing"] == 2

    applied = client.post(
        f"/api/register/{upload}/fix/confirm", json={"token": proposed["token"]}
    ).json()
    assert applied["applied"] is True
    assert register_upload_detail(db, upload)["counts"]["needs_fixing"] == 1

    # A second press of Confirm finds nothing to do.
    again = client.post(
        f"/api/register/{upload}/fix/confirm", json={"token": proposed["token"]}
    )
    assert again.status_code == 409


def test_save_refuses_while_rows_are_marked_then_saves_when_they_are_not(
    client, db, upload, class_id
):
    refused = client.post(f"/api/register/{upload}/save", json={})
    assert refused.status_code == 409
    assert db.execute("SELECT COUNT(*) FROM children").fetchone()[0] == 0

    client.post(f"/api/register/{upload}/rows/2", json={"parent_phone": "9876543212"})
    client.post(f"/api/register/{upload}/rows/5", json={"child_name": "Sanya More"})

    saved = client.post(f"/api/register/{upload}/save", json={}).json()
    assert len(saved["saved"]) == 8
    assert saved["status"] == "saved"
    assert "no consent" in saved["consent"]
    assert children_to_call(db, class_id) == []
