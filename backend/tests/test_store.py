"""The consent rule: no number is ever dialled without a parent's yes.

Every one of these runs without a Sarvam API key.
"""

from __future__ import annotations

import pytest

from paathshaam.store import (
    ConsentMissing,
    StoreError,
    add_child,
    add_class,
    assert_may_be_called,
    children_to_call,
    connect,
    create_run,
    get_child,
    list_children,
    mask_phone,
    set_consent,
    start_reading,
    stop_child,
    stop_number,
)


@pytest.fixture
def db():
    connection = connect(":memory:")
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
    )


def test_a_child_without_consent_is_never_in_the_call_list(db, class_id):
    yes = add_child(
        db, class_id=class_id, name="Aarav", parent_phone="+919000000001", consent=True
    )
    add_child(
        db, class_id=class_id, name="Meera", parent_phone="+919000000002", consent=False
    )

    called = children_to_call(db, class_id)

    assert [child.id for child in called] == [yes]
    # ... and she is still on the register, so the teacher can see why.
    assert len(list_children(db, class_id)) == 2


def test_consent_defaults_to_no(db, class_id):
    child_id = add_child(
        db, class_id=class_id, name="Kabir", parent_phone="+919000000003"
    )

    assert get_child(db, child_id).consent is False
    assert children_to_call(db, class_id) == []


def test_saying_yes_on_the_consent_call_puts_a_child_on_the_list(db, class_id):
    child_id = add_child(
        db, class_id=class_id, name="Diya", parent_phone="+919000000004"
    )
    assert children_to_call(db, class_id) == []

    set_consent(db, child_id, consent=True, note="mother said yes")

    assert [child.id for child in children_to_call(db, class_id)] == [child_id]


def test_stop_takes_a_child_off_the_list_for_good(db, class_id):
    child_id = add_child(
        db, class_id=class_id, name="Aarav", parent_phone="+919000000005", consent=True
    )

    stop_child(db, child_id)

    assert children_to_call(db, class_id) == []
    # And consent cannot put them back: a stopped family stays stopped, and
    # trying to set the flag again is refused rather than quietly filtered.
    with pytest.raises(StoreError):
        set_consent(db, child_id, consent=True)
    assert children_to_call(db, class_id) == []
    assert get_child(db, child_id).why_not_called() == (
        "the family asked us to stop calling"
    )


def test_stop_applies_to_the_number_not_the_row(db, class_id):
    """One family with two children in the school means one "stop"."""
    shared = "+919000000006"
    add_child(db, class_id=class_id, name="Aarav", parent_phone=shared, consent=True)
    add_child(db, class_id=class_id, name="Anita", parent_phone=shared, consent=True)
    other = add_child(
        db, class_id=class_id, name="Kabir", parent_phone="+919000000007", consent=True
    )

    stopped = stop_number(db, shared)

    assert stopped == 2
    assert [child.id for child in children_to_call(db, class_id)] == [other]


def test_asking_for_one_child_by_id_refuses_without_consent(db, class_id):
    child_id = add_child(
        db, class_id=class_id, name="Meera", parent_phone="+919000000008"
    )

    with pytest.raises(ConsentMissing, match="no consent call yet"):
        assert_may_be_called(db, child_id)


def test_a_reading_cannot_be_opened_for_a_child_without_consent(db, class_id):
    """The last gate: no reading row, so no call, so no recording."""
    child_id = add_child(
        db, class_id=class_id, name="Meera", parent_phone="+919000000009"
    )
    run_id = create_run(
        db,
        class_id=class_id,
        page=32,
        passage_text="एक दो तीन",
        call_at="2026-12-26T19:00",
        # A run made straight in a test has no screen to press Confirm on.
        confirmed=True,
    )

    with pytest.raises(ConsentMissing):
        start_reading(db, run_id=run_id, child_id=child_id)

    waiting = db.execute("SELECT COUNT(*) FROM readings").fetchone()[0]
    assert waiting == 0


def test_a_missing_child_is_an_error_not_a_silent_pass(db):
    with pytest.raises(StoreError):
        assert_may_be_called(db, 404)


def test_the_call_list_is_in_register_order_and_stable(db, class_id):
    for name in ("Kabir", "Aarav", "Diya"):
        add_child(
            db,
            class_id=class_id,
            name=name,
            parent_phone=f"+9190000001{len(name)}",
            consent=True,
        )

    names = [child.name for child in children_to_call(db, class_id)]

    assert names == sorted(names)


def test_a_number_is_only_ever_shown_by_its_last_four_digits():
    assert mask_phone("+919876543210") == "···3210"
    assert "9876" not in mask_phone("+919876543210")
