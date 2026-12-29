"""Signing in: the passwords, the sessions, and the rule on every route.

Three things are proved here, and the third is the one that keeps the others
honest:

1. A password is hashed, never stored, and a wrong one is refused.
2. A session is a cookie whose value is not in the database, and signing out
   really signs out.
3. **Every** route under ``/api/`` needs a signed-in teacher.  That is checked
   by walking the app's own route table rather than by listing the routes here,
   so a route added next week is covered by this test the day it is written.

No key, no network, no phone: everything here runs against a database in
``tmp_path``.
"""

from __future__ import annotations

import inspect

import pytest
from conftest import (
    OTHER_EMAIL,
    OTHER_PASSWORD,
    TEST_EMAIL,
    TEST_PASSWORD,
    make_teacher,
    sign_in_client,
)
from fastapi.testclient import TestClient

from paathshaam.auth import (
    MAX_PASSWORD_BYTES,
    MIN_PASSWORD_LENGTH,
    SESSION_COOKIE,
    BadCredentials,
    WeakPassword,
    close_session,
    hash_password,
    open_session,
    sign_in,
    sign_up,
    teacher_for_token,
    token_hash,
    verify_password,
)
from paathshaam.store import (
    EmailAlreadyUsed,
    add_class,
    connect,
    find_teacher_by_email,
    password_hash_for,
)


@pytest.fixture
def db_file(tmp_path, monkeypatch):
    path = tmp_path / "auth.db"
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
def client(db_file) -> TestClient:
    """The app with **nobody** signed in, which is what most of this file needs."""
    from paathshaam.api import app

    return TestClient(app)


# ---------------------------------------------------------------------------
# Passwords.
# ---------------------------------------------------------------------------


def test_a_password_is_hashed_and_the_password_itself_is_not_in_the_hash():
    hashed = hash_password("a-real-enough-password")

    assert hashed.startswith("$2")
    assert "a-real-enough-password" not in hashed
    assert verify_password("a-real-enough-password", hashed)


def test_two_teachers_with_the_same_password_do_not_share_a_hash():
    """Each password is salted separately, so one hash says nothing about another."""
    assert hash_password("the-same-password") != hash_password("the-same-password")


def test_a_wrong_password_does_not_verify():
    hashed = hash_password("the-right-password")

    assert not verify_password("the-wrong-password", hashed)
    assert not verify_password("", hashed)


def test_a_hash_this_build_cannot_read_fails_closed():
    """A database written by some other tool reads as a wrong password, not a crash."""
    assert verify_password("anything", "not-a-bcrypt-hash-at-all") is False


def test_a_short_password_is_refused_with_a_reason():
    with pytest.raises(WeakPassword, match=str(MIN_PASSWORD_LENGTH)):
        hash_password("short")


def test_a_password_longer_than_bcrypt_reads_is_refused_not_truncated():
    """bcrypt ignores everything past 72 bytes, which would be a silent trap.

    Without this check two different long passwords whose first 72 bytes match
    would both open the same account, and the teacher would never know.
    """
    too_long = "x" * (MAX_PASSWORD_BYTES + 1)

    with pytest.raises(WeakPassword, match=str(MAX_PASSWORD_BYTES)):
        hash_password(too_long)


# ---------------------------------------------------------------------------
# Signing up and in.
# ---------------------------------------------------------------------------


def test_signing_up_stores_a_hash_and_never_the_password(db):
    sign_up(db, email=TEST_EMAIL, password=TEST_PASSWORD, name="Sunita madam")

    stored = password_hash_for(db, TEST_EMAIL)
    assert stored and stored.startswith("$2")
    assert TEST_PASSWORD not in stored
    # And nowhere else in the row either.
    row = db.execute("SELECT * FROM teachers").fetchone()
    assert TEST_PASSWORD not in " ".join(str(value) for value in tuple(row))


def test_an_address_is_one_teacher_however_she_capitalises_it(db):
    sign_up(db, email="Sunita@Example.School", password=TEST_PASSWORD)

    assert find_teacher_by_email(db, "sunita@example.school") is not None
    assert sign_in(db, email="SUNITA@EXAMPLE.SCHOOL", password=TEST_PASSWORD)


def test_a_second_sign_up_on_one_address_is_refused(db):
    """Otherwise a stranger could take over a teacher's register by signing up."""
    sign_up(db, email=TEST_EMAIL, password=TEST_PASSWORD)

    with pytest.raises(EmailAlreadyUsed):
        sign_up(db, email=TEST_EMAIL, password="a-different-password")


def test_the_wrong_password_is_refused(db):
    sign_up(db, email=TEST_EMAIL, password=TEST_PASSWORD)

    with pytest.raises(BadCredentials):
        sign_in(db, email=TEST_EMAIL, password="not-the-password")


def test_an_unknown_address_is_refused_in_the_same_words_as_a_wrong_password(db):
    """The wording must not tell a stranger whether an address has an account."""
    sign_up(db, email=TEST_EMAIL, password=TEST_PASSWORD)

    with pytest.raises(BadCredentials) as wrong_password:
        sign_in(db, email=TEST_EMAIL, password="not-the-password")
    with pytest.raises(BadCredentials) as unknown_address:
        sign_in(db, email="nobody@example.school", password=TEST_PASSWORD)

    assert str(wrong_password.value) == str(unknown_address.value)


def test_wrong_password_over_http_is_a_401_that_sets_no_cookie(db, client):
    sign_up(db, email=TEST_EMAIL, password=TEST_PASSWORD)

    response = client.post(
        "/api/auth/signin", json={"email": TEST_EMAIL, "password": "wrong"}
    )

    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "bad_credentials"
    assert SESSION_COOKIE not in response.cookies
    assert client.get("/api/auth/me").json()["signed_in"] is False


def test_signing_in_over_http_sets_a_session_and_me_says_who_she_is(db, client):
    sign_up(db, email=TEST_EMAIL, password=TEST_PASSWORD, name="Sunita madam")

    response = client.post(
        "/api/auth/signin", json={"email": TEST_EMAIL, "password": TEST_PASSWORD}
    )

    assert response.status_code == 200
    body = client.get("/api/auth/me").json()
    assert body["signed_in"] is True
    assert body["teacher"]["email"] == TEST_EMAIL
    assert body["teacher"]["name"] == "Sunita madam"


def test_no_route_ever_returns_the_password_hash(db, client):
    sign_up(db, email=TEST_EMAIL, password=TEST_PASSWORD)
    sign_in_client(client)

    for path in ("/api/auth/me", "/api/teacher/profile"):
        assert "password" not in client.get(path).text.lower()


# ---------------------------------------------------------------------------
# Sessions.
# ---------------------------------------------------------------------------


def test_the_cookies_own_value_is_not_what_the_database_holds(db):
    """A copy of the database must not be usable to sign in as anybody."""
    teacher = sign_up(db, email=TEST_EMAIL, password=TEST_PASSWORD)

    token, _expires = open_session(db, teacher)

    stored = [row["token_hash"] for row in db.execute("SELECT * FROM teacher_sessions")]
    assert stored == [token_hash(token)]
    assert token not in stored


def test_an_unknown_cookie_is_nobody(db):
    assert teacher_for_token(db, "a-token-nobody-ever-issued") is None
    assert teacher_for_token(db, None) is None


def test_a_session_that_has_run_out_is_nobody_and_is_cleaned_up(db):
    teacher = sign_up(db, email=TEST_EMAIL, password=TEST_PASSWORD)
    token, _expires = open_session(db, teacher)
    db.execute(
        "UPDATE teacher_sessions SET expires_at = ?", ("2020-01-01T00:00:00",)
    )
    db.commit()

    assert teacher_for_token(db, token) is None
    assert db.execute("SELECT COUNT(*) FROM teacher_sessions").fetchone()[0] == 0


def test_signing_out_really_signs_out(db):
    teacher = sign_up(db, email=TEST_EMAIL, password=TEST_PASSWORD)
    token, _expires = open_session(db, teacher)

    close_session(db, token)

    assert teacher_for_token(db, token) is None


def test_signing_out_over_http_makes_the_next_request_a_401(db, client):
    sign_up(db, email=TEST_EMAIL, password=TEST_PASSWORD)
    sign_in_client(client)
    assert client.get("/api/classes").status_code == 200

    client.post("/api/auth/signout")

    assert client.get("/api/classes").status_code == 401


# ---------------------------------------------------------------------------
# The rule on every route.
# ---------------------------------------------------------------------------

#: The only routes under /api/ that may be reached without a session, because
#: they are how a session is got in the first place.  Anything else appearing
#: here would be a hole.
OPEN_API_ROUTES = {
    "/api/auth/signup",
    "/api/auth/signin",
    "/api/auth/signout",
    "/api/auth/me",
    # One boolean, for the sign-in page's "fill in the demo login" button.  It
    # says nothing about any teacher, class or child, and the page that asks it
    # is by definition being looked at by somebody who is signed out.
    "/api/auth/demo-account",
}


def api_routes():
    """Every ``/api/`` route the app actually has, with its methods."""
    from paathshaam.api import app

    for route in app.routes:
        path = getattr(route, "path", "")
        if path.startswith("/api/"):
            yield route, path


def test_every_api_route_depends_on_a_signed_in_teacher():
    """The sign-in rule, checked against the route table and not a list.

    A route added without ``Depends(current_teacher)`` fails here on the day it
    is written, which is the only way a rule like this stays true.
    """
    unguarded = []
    for route, path in api_routes():
        if path in OPEN_API_ROUTES:
            continue
        parameters = inspect.signature(route.endpoint).parameters.values()
        if not any("current_teacher" in str(p.default) for p in parameters):
            unguarded.append(path)

    assert unguarded == [], (
        "these routes can be reached without signing in: " + ", ".join(unguarded)
    )


def test_every_api_route_actually_answers_401_when_nobody_is_signed_in(client):
    """Not only declared, but tried: each route is called with no cookie at all.

    The path parameters are filled with 1, so some of these would be a 404 if
    they ran - but none of them runs, because the dependency refuses first, and
    a 401 is exactly what proves that.
    """
    answered_wrongly = []
    for route, path in api_routes():
        if path in OPEN_API_ROUTES:
            continue
        url = (
            path.replace("{class_id}", "1")
            .replace("{child_id}", "1")
            .replace("{run_id}", "1")
            .replace("{upload_id}", "1")
            .replace("{row_index}", "1")
        )
        for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
            response = client.request(method, url, json={})
            if response.status_code != 401:
                answered_wrongly.append(f"{method} {url} -> {response.status_code}")

    assert answered_wrongly == [], (
        "these answered something other than 401 with no session: "
        + "; ".join(answered_wrongly)
    )


@pytest.mark.parametrize(
    "page", ["/app", "/app.html", "/class.html", "/approve.html", "/confirm.html", "/report.html"]
)
def test_a_teacher_screen_sends_a_stranger_to_sign_in(client, page):
    response = client.get(page, follow_redirects=False)

    assert response.status_code == 302
    assert response.headers["location"].startswith("/login")


@pytest.mark.parametrize("page", ["/", "/login"])
def test_the_landing_and_sign_in_pages_are_open_to_anybody(client, page):
    assert client.get(page).status_code == 200


def test_the_webhook_needs_no_session_because_it_is_sarvams_not_hers(client):
    """Sarvam posts a finished call with no cookie; its own token is the check."""
    response = client.post("/call-webhook", json={"attempt_id": "att-1"})

    # 403 for a bad token, not 401 for a missing session: the route ran.
    assert response.status_code == 403


# ---------------------------------------------------------------------------
# One teacher, one register.
# ---------------------------------------------------------------------------


def test_one_teacher_cannot_see_another_teachers_class(db, client):
    """The whole of the isolation rule, from the outside.

    Two teachers each have a Class 3B.  Neither appears in the other's class
    list, and asking for it by number is answered "there is no such class" -
    never "that is not yours", which would itself be a fact about somebody else.
    """
    mine = make_teacher(db, email=TEST_EMAIL, password=TEST_PASSWORD)
    hers = make_teacher(db, email=OTHER_EMAIL, password=OTHER_PASSWORD)
    my_class = add_class(
        db, name="Class 3B", class_number=3, section="B", teacher_id=mine
    )
    her_class = add_class(
        db, name="Class 3B", class_number=3, section="B", teacher_id=hers
    )
    assert my_class != her_class

    sign_in_client(client, email=TEST_EMAIL, password=TEST_PASSWORD)

    listed = client.get("/api/classes").json()["classes"]
    assert [c["id"] for c in listed] == [my_class]

    mine_ok = client.get(f"/api/classes/{my_class}/children")
    hers_hidden = client.get(f"/api/classes/{her_class}/children")

    assert mine_ok.status_code == 200
    assert hers_hidden.status_code == 404
    assert "not yours" not in hers_hidden.text


def test_one_teacher_cannot_see_another_teachers_evening(db, client):
    from paathshaam.store import add_child, create_run

    mine = make_teacher(db, email=TEST_EMAIL, password=TEST_PASSWORD)
    hers = make_teacher(db, email=OTHER_EMAIL, password=OTHER_PASSWORD)
    her_class = add_class(
        db, name="Class 4A", class_number=4, section="A", teacher_id=hers
    )
    add_child(
        db,
        class_id=her_class,
        name="Aarav",
        parent_phone="+919000000001",
        consent=True,
    )
    her_run = create_run(
        db,
        class_id=her_class,
        page=32,
        passage_text="हमारे गाँव में एक छोटा बाग है और उसमें आम के पेड़ हैं",
        call_at="2026-12-26T19:00",
        confirmed=True,
    )
    add_class(db, name="Class 3B", class_number=3, section="B", teacher_id=mine)

    sign_in_client(client, email=TEST_EMAIL, password=TEST_PASSWORD)

    assert client.get("/api/runs").json()["runs"] == []
    for path in (
        f"/api/runs/{her_run}",
        f"/api/runs/{her_run}/report",
        f"/api/runs/{her_run}/children/1",
        f"/api/runs/{her_run}/page-view",
    ):
        assert client.get(path).status_code == 404, path
    assert client.post(f"/api/runs/{her_run}/approve", json={}).status_code == 404
    assert (
        client.post(
            f"/api/runs/{her_run}/confirm", json={"passage_text": "कुछ और"}
        ).status_code
        == 404
    )


def test_one_teacher_cannot_stop_another_teachers_child(db, client):
    """Stop is irreversible, so reaching it across registers would be worse than a leak."""
    from paathshaam.store import add_child, get_child

    make_teacher(db, email=TEST_EMAIL, password=TEST_PASSWORD)
    hers = make_teacher(db, email=OTHER_EMAIL, password=OTHER_PASSWORD)
    her_class = add_class(
        db, name="Class 4A", class_number=4, section="A", teacher_id=hers
    )
    her_child = add_child(
        db,
        class_id=her_class,
        name="Aarav",
        parent_phone="+919000000001",
        consent=True,
    )

    sign_in_client(client, email=TEST_EMAIL, password=TEST_PASSWORD)
    response = client.post(f"/api/children/{her_child}/stop", json={})

    assert response.status_code == 404
    assert get_child(db, her_child).stopped is False
