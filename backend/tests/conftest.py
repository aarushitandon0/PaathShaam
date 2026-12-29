"""Shared test helpers. Every test here runs without a Sarvam API key."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

# Let the tests import paathshaam straight from /backend without installing it.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from paathshaam.config import ScoringConfig  # noqa: E402
from paathshaam.models import SpokenWord  # noqa: E402


@pytest.fixture(autouse=True)
def _no_dotenv(monkeypatch) -> None:
    """No test ever reads the developer's real ``.env``.

    :func:`paathshaam.config.load_env` loads ``backend/.env`` with
    ``override=False``, so without this a variable a test deletes with
    ``monkeypatch.delenv`` is quietly restored from the file and the suite's
    result depends on whose machine it runs on.  Found the hard way: the test
    that proves a missing ``SARVAM_CONNECTION_ID`` is named in the error passed
    only while ``.env`` happened not to have one.
    """
    from paathshaam import config as config_module

    monkeypatch.setattr(config_module, "DOTENV_PATHS", ())


@pytest.fixture
def config() -> ScoringConfig:
    """The default thresholds."""
    return ScoringConfig()


def spoken(
    text: str,
    start: float | None = None,
    end: float | None = None,
    *,
    clarity_db: float | None = 20.0,
    at_hard_cut: bool = False,
) -> SpokenWord:
    """One word of a hand-made transcript.

    Clear audio by default, so a test only has to say when audio is bad.
    """
    return SpokenWord(
        text=text,
        start=start,
        end=end,
        clarity_db=clarity_db,
        at_hard_cut=at_hard_cut,
    )


def spoken_sequence(
    words: list[str],
    *,
    start: float = 1.0,
    seconds_per_word: float = 0.5,
    clarity_db: float | None = 20.0,
) -> list[SpokenWord]:
    """A transcript read at an even pace, for timing tests."""
    out = []
    time = start
    for word in words:
        out.append(
            spoken(word, time, time + seconds_per_word * 0.8, clarity_db=clarity_db)
        )
        time += seconds_per_word
    return out


# ---------------------------------------------------------------------------
# Signing a teacher in, for the tests that drive the HTTP routes.
#
# Every route under /api/ needs a signed-in teacher and shows her only her own
# classes, so an HTTP test needs both: an account, and a class on her register.
# These two helpers are how every such test gets them, and they go through the
# app's own sign-up and sign-in rather than writing a session row by hand.
# ---------------------------------------------------------------------------

#: The teacher the HTTP tests sign in as.  Not a real address, and the password
#: is only ever used against a database in tmp_path.
TEST_EMAIL = "sunita@example.school"
TEST_PASSWORD = "a-test-password"

#: A second teacher, for the tests that prove one cannot see the other's class.
OTHER_EMAIL = "rekha@example.school"
OTHER_PASSWORD = "another-test-password"


def make_teacher(
    connection,
    *,
    email: str = TEST_EMAIL,
    password: str = TEST_PASSWORD,
    name: str = "Sunita madam",
    school_name: str = "Zilla Parishad School",
) -> int:
    """Sign a teacher up straight in the store, and return her id.

    The real :func:`paathshaam.auth.sign_up` is used, so the password is
    hashed exactly as it is in the app.
    """
    from paathshaam.auth import sign_up

    return sign_up(
        connection,
        email=email,
        password=password,
        name=name,
        school_name=school_name,
    ).id


def sign_in_client(
    client, *, email: str = TEST_EMAIL, password: str = TEST_PASSWORD
) -> None:
    """Sign a TestClient in, so its cookie jar carries the session from here on."""
    response = client.post(
        "/api/auth/signin", json={"email": email, "password": password}
    )
    assert response.status_code == 200, response.text
