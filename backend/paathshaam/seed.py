"""The one demo class, so the whole flow has something to run on.

    python -m paathshaam.seed

Class 3B with four children, on the four numbers in ``.env``:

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

from .config import load_env
from .store import (
    add_child,
    add_class,
    children_to_call,
    connect,
    list_children,
)

#: The demo class.
DEMO_CLASS_NUMBER = 3
DEMO_SECTION = "B"
DEMO_TEACHER = "Sunita madam"
DEMO_SCHOOL = "Zilla Parishad School"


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


def seed_demo_class(connection: sqlite3.Connection) -> int:
    """Create (or refresh) Class 3B and its four children. Returns the class id."""
    load_env()
    consent_all = os.environ.get("PAATHSHAAM_DEMO_CONSENT_ALL", "").strip() in {
        "1",
        "true",
        "yes",
        "on",
    }

    class_id = add_class(
        connection,
        name="Class 3B",
        class_number=DEMO_CLASS_NUMBER,
        section=DEMO_SECTION,
        teacher_name=DEMO_TEACHER,
        school_name=DEMO_SCHOOL,
        language_code="hi-IN",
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
        class_id = seed_demo_class(connection)
        print(describe(connection, class_id))
    finally:
        connection.close()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
