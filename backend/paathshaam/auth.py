"""Signing a teacher in, and keeping everybody else out of her register.

Three things live here and nowhere else:

* **Passwords.**  A password is hashed with bcrypt and only the hash is stored.
  Nothing in Paathshaam writes, prints, logs or returns a plain password, and
  :func:`verify_password` is the only function that ever sees one.
* **Sessions.**  Signing in sets one cookie holding a long random token.  The
  database stores the SHA-256 of that token, never the token itself, so a copy
  of ``paathshaam.db`` cannot be used to sign in as anybody.  Signing out
  deletes the row.
* **The check every route hangs off.**  :func:`require_teacher` is what
  ``api.current_teacher`` calls for each API route; without a valid session it
  raises 401 and the route's body never runs.  :func:`teacher_for_token` is its
  quieter twin, returning ``None`` instead of raising, for the screens that
  redirect to the sign-in page rather than erroring.

Why bcrypt rather than a plain hash: a teacher's password is short and chosen
by a person, so the hash has to be slow on purpose.  bcrypt is slow by design,
salts every password separately, and needs no configuration to be right.

One known bcrypt detail is handled here rather than left to surprise anybody:
bcrypt reads **at most 72 bytes** of a password and silently ignores the rest,
so a longer one is refused at sign-up with a sentence saying so, instead of
being quietly truncated into a password that is not the one she typed.
"""

from __future__ import annotations

import hashlib
import os
import secrets
import sqlite3
from datetime import datetime, timedelta
from typing import Any

from fastapi import HTTPException

from .store import (
    Teacher,
    add_teacher,
    end_session,
    find_teacher_by_email,
    normalize_email,
    password_hash_for,
    start_session,
    teacher_for_session,
)

#: The cookie the browser carries.  ``__Host-`` is deliberately not used: the
#: app is served over plain HTTP on a laptop during the hackathon, and a
#: ``__Host-`` cookie would be dropped there, signing nobody in at all.
SESSION_COOKIE = "paathshaam_session"

#: How long a sign-in lasts.  A school day and a night, so a teacher who signs
#: in before class is still signed in when she plans the evening's page.
SESSION_HOURS = 24

#: bcrypt only reads this many bytes of a password.
MAX_PASSWORD_BYTES = 72

#: The shortest password this app will accept.
MIN_PASSWORD_LENGTH = 8

#: bcrypt's work factor.  12 is the usual recommendation: about a quarter of a
#: second per check on a laptop, which is unnoticeable on a sign-in and slow
#: enough to make a stolen hash expensive to attack.
BCRYPT_ROUNDS = 12


class AuthError(RuntimeError):
    """Something about signing in was wrong, with a line the teacher can read."""


class BadCredentials(AuthError):
    """The email or the password is wrong.

    One error for both, on purpose and with the same wording: telling somebody
    that an address exists but the password is wrong tells them an address
    exists.
    """


class WeakPassword(AuthError):
    """The password is too short, or longer than bcrypt will read."""


# ---------------------------------------------------------------------------
# Passwords.
# ---------------------------------------------------------------------------


def check_password_strength(password: str) -> None:
    """Refuse a password this app will not store, with a reason.

    Raises :class:`WeakPassword`; returns nothing when the password is fine.
    """
    if len(password) < MIN_PASSWORD_LENGTH:
        raise WeakPassword(
            f"a password needs at least {MIN_PASSWORD_LENGTH} characters"
        )
    if len(password.encode("utf-8")) > MAX_PASSWORD_BYTES:
        raise WeakPassword(
            f"that password is longer than {MAX_PASSWORD_BYTES} bytes, and "
            f"bcrypt would quietly ignore the end of it. Use a shorter one."
        )


def hash_password(password: str) -> str:
    """Hash one password for storage.  The password itself is never kept.

    Returns the bcrypt hash as text, which is what the ``teachers`` table
    holds.  The salt is inside the hash, so nothing else has to be stored.
    """
    import bcrypt

    check_password_strength(password)
    return bcrypt.hashpw(
        password.encode("utf-8"), bcrypt.gensalt(rounds=BCRYPT_ROUNDS)
    ).decode("ascii")


def verify_password(password: str, stored_hash: str) -> bool:
    """Is this the password behind that hash?

    Returns ``False`` rather than raising on a hash this build cannot read, so
    a database written by a different tool fails closed as a wrong password.
    """
    import bcrypt

    if not password or not stored_hash:
        return False
    try:
        return bcrypt.checkpw(
            password.encode("utf-8"), stored_hash.encode("ascii")
        )
    except (ValueError, TypeError):
        return False


# ---------------------------------------------------------------------------
# Signing up, in and out.
# ---------------------------------------------------------------------------


def sign_up(
    connection: sqlite3.Connection,
    *,
    email: str,
    password: str,
    name: str = "",
    school_name: str = "",
    classes_taught: str = "",
    language_code: str = "hi-IN",
    default_call_time: str = "19:00",
    is_demo: bool = False,
) -> Teacher:
    """Create one teacher's account.  Raises on a weak password or a used address."""
    address = normalize_email(email)
    if "@" not in address or address.startswith("@") or address.endswith("@"):
        raise AuthError(f"{email!r} does not look like an email address")
    check_password_strength(password)
    teacher_id = add_teacher(
        connection,
        email=address,
        password_hash=hash_password(password),
        name=name.strip(),
        school_name=school_name.strip(),
        classes_taught=classes_taught.strip(),
        language_code=language_code,
        default_call_time=default_call_time,
        is_demo=is_demo,
    )
    teacher = find_teacher_by_email(connection, address)
    if teacher is None:  # pragma: no cover - the insert just succeeded
        raise AuthError(f"teacher {teacher_id} could not be read back")
    return teacher


def sign_in(
    connection: sqlite3.Connection, *, email: str, password: str
) -> Teacher:
    """Check an email and password.  Raises :class:`BadCredentials` if either is wrong.

    An unknown address is still checked against a dummy hash, so a wrong
    address and a wrong password take about the same time and the one cannot be
    told from the other by waiting.
    """
    stored = password_hash_for(connection, email)
    if stored is None:
        verify_password(password, _unknown_address_hash())
        raise BadCredentials("that email and password do not match an account")
    if not verify_password(password, stored):
        raise BadCredentials("that email and password do not match an account")
    teacher = find_teacher_by_email(connection, email)
    if teacher is None:  # pragma: no cover - the hash was just read
        raise BadCredentials("that email and password do not match an account")
    return teacher


#: A real bcrypt hash of a value nobody knows, so :func:`sign_in` can spend the
#: same time on an unknown address as on a known one.  It is not a password and
#: it unlocks nothing: it is hashed from random bytes the first time it is
#: wanted, so importing this module costs nothing.
_dummy_hash: str | None = None


def _unknown_address_hash() -> str:
    global _dummy_hash
    if _dummy_hash is None:
        _dummy_hash = hash_password(secrets.token_urlsafe(16))
    return _dummy_hash


def token_hash(token: str) -> str:
    """What the database stores for a cookie: a SHA-256 of it, never the cookie.

    The token is 32 random bytes, so a plain SHA-256 is right here - there is
    nothing to guess and so nothing for a slow hash to protect.
    """
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def open_session(
    connection: sqlite3.Connection, teacher: Teacher, *, now: datetime | None = None
) -> tuple[str, datetime]:
    """Start a session.  Returns the cookie value and when it runs out.

    The cookie value is returned to the caller to be set on the response, and
    is never written to the database or to a log.
    """
    token = secrets.token_urlsafe(32)
    expires = (now or datetime.now()) + timedelta(hours=SESSION_HOURS)
    start_session(
        connection,
        teacher_id=teacher.id,
        token_hash=token_hash(token),
        expires_at=expires.isoformat(timespec="seconds"),
    )
    return token, expires


def close_session(connection: sqlite3.Connection, token: str | None) -> None:
    """Sign out.  Harmless when there is no session or the cookie is unknown."""
    if token:
        end_session(connection, token_hash(token))


def teacher_for_token(
    connection: sqlite3.Connection, token: str | None
) -> Teacher | None:
    """Whose session this cookie is, or ``None``."""
    if not token:
        return None
    return teacher_for_session(connection, token_hash(token))


# ---------------------------------------------------------------------------
# The dependency every route hangs off.
# ---------------------------------------------------------------------------

#: What a route says when nobody is signed in.  The page turns this into a
#: bounce to the sign-in screen.
NOT_SIGNED_IN = {
    "error": "please sign in first",
    "code": "not_signed_in",
    "hint": "Open /login and sign in as the teacher whose class this is.",
}


def require_teacher(
    connection: sqlite3.Connection, token: str | None
) -> Teacher:
    """The signed-in teacher, or a 401.  The whole of the sign-in rule.

    Every API route that touches a class, a child, a run or a reading depends
    on this, and a test walks the route table to prove it.
    """
    teacher = teacher_for_token(connection, token)
    if teacher is None:
        raise HTTPException(status_code=401, detail=NOT_SIGNED_IN)
    return teacher


def set_session_cookie(response: Any, token: str, expires: datetime) -> None:
    """Put the session cookie on a response.

    ``httponly`` so no script can read it, ``samesite=lax`` so another site
    cannot make a teacher's browser act as her.  ``secure`` is taken from
    ``PAATHSHAAM_COOKIE_SECURE``: it must be on behind HTTPS and must be off on
    the plain-HTTP laptop the hackathon demo runs on, or the cookie is dropped
    and nobody can sign in at all.
    """
    secure = os.environ.get("PAATHSHAAM_COOKIE_SECURE", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    response.set_cookie(
        SESSION_COOKIE,
        token,
        httponly=True,
        samesite="lax",
        secure=secure,
        max_age=int(SESSION_HOURS * 3600),
        path="/",
    )


def clear_session_cookie(response: Any) -> None:
    """Take the session cookie off a response, on the way out."""
    response.delete_cookie(SESSION_COOKIE, path="/")


__all__ = [
    "AuthError",
    "BadCredentials",
    "MIN_PASSWORD_LENGTH",
    "NOT_SIGNED_IN",
    "SESSION_COOKIE",
    "SESSION_HOURS",
    "WeakPassword",
    "check_password_strength",
    "clear_session_cookie",
    "close_session",
    "hash_password",
    "open_session",
    "require_teacher",
    "set_session_cookie",
    "sign_in",
    "sign_up",
    "teacher_for_token",
    "token_hash",
    "verify_password",
]
