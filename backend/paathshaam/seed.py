"""The one demo teacher and her class, so the whole flow has something to run on.

    python -m paathshaam.seed

This makes two things:

* **The judges' account.**  ``demo@paathshaam.app``, whose password comes from
  ``PAATHSHAAM_DEMO_PASSWORD`` in ``.env`` and otherwise falls back to
  :data:`DEMO_PASSWORD_FALLBACK`.  That fallback is a **published demo
  credential, not a secret**: it is printed on the submission form and in the
  README on purpose, so that anybody judging this can sign in.  It is stored
  the same way every other password is - bcrypt-hashed, never in plain text -
  and running the seed again on an account that exists resets it to whatever
  ``.env`` says, so the owner can change it in one place.
* **Class 3B on her register**, with four children, on the four numbers in
  ``.env``:

    PAATHSHAAM_DEMO_PHONE_1=+9198...
    PAATHSHAAM_DEMO_PHONE_2=+9198...
    PAATHSHAAM_DEMO_PHONE_3=+9198...
    PAATHSHAAM_DEMO_PHONE_4=+9198...

Three of the four are seeded with consent already given, and the fourth is
seeded **without** consent on purpose: she is the one who proves the rule, by
never appearing on tonight's call list anywhere in the app or the demo video.
Set ``PAATHSHAAM_DEMO_CONSENT_ALL=1`` to give all four consent when every one
of the numbers is genuinely your own.

A number that is not in ``.env`` is seeded as an obvious placeholder with no
consent, so running this with an empty ``.env`` still produces a class to click
through in demo mode and still cannot dial anybody.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
from dataclasses import dataclass

from .auth import hash_password, sign_up
from .config import load_env
from .store import (
    Teacher,
    add_child,
    add_class,
    children_to_call,
    claim_class,
    connect,
    find_class,
    find_teacher_by_email,
    list_children,
    set_password_hash,
)

#: The demo class.
DEMO_CLASS_NUMBER = 3
DEMO_SECTION = "B"
DEMO_TEACHER = "Sunita madam"
DEMO_SCHOOL = "Zilla Parishad School"

#: The account a judge signs in with.
DEMO_EMAIL = "demo@paathshaam.app"

#: The password that account has when ``.env`` does not say otherwise.
#:
#: This is deliberately not a secret, and that is why it may sit here in the
#: open: it is printed in the README and on the submission form so that a judge
#: can sign in to a demo account holding four made-up children on four reserved
#: placeholder numbers that nothing in the app can dial.  Set
#: ``PAATHSHAAM_DEMO_PASSWORD`` in ``.env`` to change it.  A real deployment
#: does not run this script at all: real teachers sign themselves up, and every
#: password - this one included - is bcrypt-hashed and never stored in plain
#: text.
DEMO_PASSWORD_FALLBACK = "paathshaam-demo"

#: The classes Sunita madam says she teaches, for her profile.
DEMO_CLASSES_TAUGHT = "Class 3B, Class 4A"


@dataclass(frozen=True)
class DemoChild:
    """One seeded child: a name, which ``.env`` number, and the consent story."""

    name: str
    env_var: str
    language_code: str
    consent: bool
    consent_note: str


#: Four children, as STORY.md has them. Aarav is the child the story follows.
DEMO_CHILDREN: tuple[DemoChild, ...] = (
    DemoChild(
        name="Aarav",
        env_var="PAATHSHAAM_DEMO_PHONE_1",
        language_code="hi-IN",
        consent=True,
        consent_note="mother said yes on the consent call",
    ),
    DemoChild(
        name="Diya",
        env_var="PAATHSHAAM_DEMO_PHONE_2",
        language_code="hi-IN",
        consent=True,
        consent_note="father pressed 1 on the consent call",
    ),
    DemoChild(
        name="Kabir",
        env_var="PAATHSHAAM_DEMO_PHONE_3",
        language_code="hi-IN",
        consent=True,
        consent_note="mother said yes on the consent call",
    ),
    DemoChild(
        name="Meera",
        env_var="PAATHSHAAM_DEMO_PHONE_4",
        language_code="hi-IN",
        consent=False,
        consent_note="consent call not answered yet",
    ),
)


def _phone_for(child: DemoChild, index: int) -> tuple[str, bool]:
    """This child's number, and whether it is a real one from ``.env``.

    A placeholder number is never given consent, whatever the seed says, so an
    empty ``.env`` cannot result in a call to a made-up number.
    """
    raw = os.environ.get(child.env_var, "").strip()
    if raw:
        return raw, True
    # Reserved for fiction: +91 999 000 00NN is not an allocated Indian number
    # range in use, and it is seeded with no consent regardless.
    return f"+9199900000{index:02d}", False


def demo_password() -> str:
    """The demo account's password: ``.env`` first, then the published fallback."""
    load_env()
    return (
        os.environ.get("PAATHSHAAM_DEMO_PASSWORD", "").strip()
        or DEMO_PASSWORD_FALLBACK
    )


def seed_demo_teacher(connection: sqlite3.Connection) -> Teacher:
    """Create (or refresh) the account the judges sign in with.

    Running this again on an existing account resets its password to whatever
    ``.env`` says, so the owner changes the judges' password in one place.  The
    password is hashed on the way in either way; nothing here writes it down.
    """
    load_env()
    password = demo_password()
    existing = find_teacher_by_email(connection, DEMO_EMAIL)
    if existing is not None:
        set_password_hash(connection, existing.id, hash_password(password))
        return existing
    return sign_up(
        connection,
        email=DEMO_EMAIL,
        password=password,
        name=DEMO_TEACHER,
        school_name=DEMO_SCHOOL,
        classes_taught=DEMO_CLASSES_TAUGHT,
        language_code="hi-IN",
        default_call_time="19:00",
        is_demo=True,
    )


def seed_demo_class(
    connection: sqlite3.Connection, teacher: Teacher | None = None
) -> int:
    """Create (or refresh) Class 3B and its four children. Returns the class id.

    The class is put on ``teacher``'s register, so that signing in as the demo
    account is what shows it.  A class with no teacher is on nobody's register
    and no signed-in teacher can see it.
    """
    load_env()
    consent_all = os.environ.get("PAATHSHAAM_DEMO_CONSENT_ALL", "").strip() in {
        "1",
        "true",
        "yes",
        "on",
    }

    # A database written before sign-in existed has a Class 3B that belongs to
    # nobody, with its children and their consent on it.  Put that one on her
    # register rather than making a second Class 3B beside it and orphaning the
    # first: the children, and what each parent actually said, are in the old
    # one.
    if teacher is not None:
        existing = find_class(
            connection, class_number=DEMO_CLASS_NUMBER, section=DEMO_SECTION
        )
        if existing is not None and existing.teacher_id is None:
            claim_class(connection, existing.id, teacher.id)

    class_id = add_class(
        connection,
        name="Class 3B",
        class_number=DEMO_CLASS_NUMBER,
        section=DEMO_SECTION,
        teacher_name=DEMO_TEACHER,
        school_name=DEMO_SCHOOL,
        language_code="hi-IN",
        teacher_id=teacher.id if teacher else None,
    )

    for index, child in enumerate(DEMO_CHILDREN, start=1):
        phone, real = _phone_for(child, index)
        consent = (child.consent or consent_all) and real
        note = child.consent_note
        if not real:
            note = f"placeholder number: set {child.env_var} in .env"
        add_child(
            connection,
            class_id=class_id,
            name=child.name,
            parent_phone=phone,
            language_code=child.language_code,
            consent=consent,
            consent_note=note,
        )
    return class_id


def describe_login(teacher: Teacher, password: str) -> str:
    """The sign-in details, printed so they can go on the submission form.

    This is the one place the demo password is printed, and it is printed on
    purpose: it is a published credential for a class of four made-up children.
    No other password is ever printed by anything in this app.
    """
    return "\n".join(
        [
            "The test account for judges:",
            f"  email     {teacher.email}",
            f"  password  {password}",
            "",
            "That account owns Class 3B below. Signing in as anybody else",
            "shows an empty register: a teacher only ever sees her own classes.",
        ]
    )


def describe(connection: sqlite3.Connection, class_id: int) -> str:
    """What was seeded, and who may actually be called."""
    children = list_children(connection, class_id)
    callable_ids = {child.id for child in children_to_call(connection, class_id)}
    lines = [f"Class 3B seeded with {len(children)} children:"]
    for child in children:
        mark = "will be called" if child.id in callable_ids else child.why_not_called()
        lines.append(f"  {child.name:<8} {child.to_dict()['parent_phone_masked']}  {mark}")
    lines.append("")
    lines.append(
        f"{len(callable_ids)} of {len(children)} will be called tonight. "
        "Consent is the only thing that decides that."
    )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m paathshaam.seed",
        description="Create the demo class, Class 3B, with four children.",
    )
    parser.add_argument(
        "--db", help="database file (default: PAATHSHAAM_DB, else paathshaam.db)"
    )
    args = parser.parse_args(argv)

    connection = connect(args.db)
    try:
        teacher = seed_demo_teacher(connection)
        class_id = seed_demo_class(connection, teacher)
        print(describe_login(teacher, demo_password()))
        print()
        print(describe(connection, class_id))
    finally:
        connection.close()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
