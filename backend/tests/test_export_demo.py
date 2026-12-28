"""The static demo: it has to be complete, and it has to be safe to publish.

No API key, no network and no phone line, like every other test here. The
export is run for real into a temporary folder, and then read back the way a
visitor's browser would read it.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from paathshaam.config import ScoringConfig
from paathshaam.export_demo import (
    ExportRefused,
    PAGES,
    check_no_env_values,
    check_no_phone_numbers,
    export,
    local_understand,
    to_static_page,
)


@pytest.fixture
def config() -> ScoringConfig:
    return ScoringConfig()


@pytest.fixture
def site(tmp_path, monkeypatch) -> Path:
    """One built demo site, in a folder of its own."""
    # The export opens its own throwaway database, but PAATHSHAAM_DB is pointed
    # somewhere harmless anyway so a regression cannot reach the owner's file.
    monkeypatch.setenv("PAATHSHAAM_DB", str(tmp_path / "never-used.db"))
    out = tmp_path / "demo-site"
    export(out)
    return out


# ---------------------------------------------------------------------------
# What gets written.
# ---------------------------------------------------------------------------


def test_every_screen_is_there(site):
    for name in ("index.html", "app.html", "class.html", "approve.html", "report.html"):
        assert (site / name).is_file(), f"{name} is missing from the demo"
    assert (site / "app.css").is_file()
    assert (site / "app.js").is_file()
    assert (site / "static-demo.js").is_file()
    assert (site / "demo-site.css").is_file()
    assert (site / "vendor" / "gsap.min.js").is_file()


def test_every_screens_data_is_there(site):
    data = site / "data"
    manifest = json.loads((data / "index.json").read_text(encoding="utf-8"))
    run_id = manifest["run_id"]
    expected = {
        "settings.json",
        "classes.json",
        "runs.json",
        f"run-{run_id}.json",
        f"run-{run_id}-report.json",
    }
    present = {path.name for path in data.glob("*.json")}
    assert expected <= present
    # One file per child who read, so the morning list can open every row.
    report = json.loads((data / f"run-{run_id}-report.json").read_text(encoding="utf-8"))
    for row in report["rows"]:
        assert (data / f"run-{run_id}-child-{row['child_id']}.json").is_file()


def test_the_morning_list_came_out_of_the_real_pipeline(site):
    data = site / "data"
    run_id = json.loads((data / "index.json").read_text(encoding="utf-8"))["run_id"]
    report = json.loads((data / f"run-{run_id}-report.json").read_text(encoding="utf-8"))

    assert report["demo"] is True
    assert report["rows"], "the demo morning list is empty"
    # Needs-help first, which is the whole point of the screen.
    assert report["rows"][0]["status"] in ("needs help", "unsure, listen again")
    # The child without consent is on no call list anywhere.
    assert "Meera" in [child["name"] for child in report["not_called"]]
    assert "Meera" not in [row["name"] for row in report["rows"]]


def test_each_word_carries_one_of_the_four_verdicts(site):
    data = site / "data"
    run_id = json.loads((data / "index.json").read_text(encoding="utf-8"))["run_id"]
    report = json.loads((data / f"run-{run_id}-report.json").read_text(encoding="utf-8"))
    child_id = report["rows"][0]["child_id"]
    detail = json.loads(
        (data / f"run-{run_id}-child-{child_id}.json").read_text(encoding="utf-8")
    )

    assert detail["words"]
    assert {word["status"] for word in detail["words"]} <= {
        "correct",
        "wrong",
        "skipped",
        "unsure",
    }


def test_the_approval_screen_is_captured_before_approve_is_pressed(site):
    """The screen a teacher meets is the one with a live button on it."""
    data = site / "data"
    run_id = json.loads((data / "index.json").read_text(encoding="utf-8"))["run_id"]
    plan = json.loads((data / f"run-{run_id}.json").read_text(encoding="utf-8"))

    assert plan["run"]["approved"] is False
    assert [child["name"] for child in plan["to_call"]] == ["Aarav", "Diya", "Kabir"]
    assert [child["name"] for child in plan["not_called"]] == ["Meera"]


def test_a_simulated_reading_says_so_on_its_face(site):
    data = site / "data"
    run_id = json.loads((data / "index.json").read_text(encoding="utf-8"))["run_id"]
    report = json.loads((data / f"run-{run_id}-report.json").read_text(encoding="utf-8"))

    for row in report["rows"]:
        assert row["source"] in ("simulated", "recording", "synthetic")
    detail = json.loads(
        (data / f"run-{run_id}-child-{report['rows'][0]['child_id']}.json").read_text(
            encoding="utf-8"
        )
    )
    if detail["source"] == "simulated":
        assert any("DEMO MODE" in note for note in detail["notes"])


# ---------------------------------------------------------------------------
# What must never get written.
# ---------------------------------------------------------------------------


def test_no_phone_number_reaches_the_demo_folder(site):
    for path in site.rglob("*.json"):
        payload = json.loads(path.read_text(encoding="utf-8"))
        check_no_phone_numbers(payload, path.name)  # raises if one got through
    # And the numbers that are shown are masked to four digits.
    data = site / "data"
    children = json.loads(
        next(data.glob("class-*-children.json")).read_text(encoding="utf-8")
    )["children"]
    assert children
    for child in children:
        assert "parent_phone" not in child
        assert child["parent_phone_masked"].startswith("···")


def test_a_leaked_phone_number_is_refused():
    with pytest.raises(ExportRefused, match="phone number"):
        check_no_phone_numbers(
            {"children": [{"parent_phone": "+919876543210"}]}, "made-up.json"
        )


def test_a_leaked_env_value_is_refused(monkeypatch):
    monkeypatch.setenv("SARVAM_API_KEY", "sk-not-a-real-key-at-all")

    with pytest.raises(ExportRefused, match="SARVAM_API_KEY"):
        check_no_env_values(
            '{"key": "sk-not-a-real-key-at-all"}', "made-up.json"
        )


def test_a_short_setting_is_not_mistaken_for_a_secret(monkeypatch):
    """"19:00" appears in the data on purpose; it is not a key."""
    monkeypatch.setenv("PAATHSHAAM_DEMO", "1")
    monkeypatch.setenv("PAATHSHAAM_WCPM_TARGET", "60")

    check_no_env_values('{"default_call_time": "19:00", "target": 60}', "fine.json")


def test_no_api_key_reaches_the_demo_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("SARVAM_API_KEY", "sk-not-a-real-key-at-all")
    monkeypatch.setenv("PAATHSHAAM_DB", str(tmp_path / "never-used.db"))

    out = tmp_path / "demo-site"
    export(out)

    for path in out.rglob("*"):
        if path.is_file() and path.suffix in {".html", ".css", ".js", ".json"}:
            assert "sk-not-a-real-key-at-all" not in path.read_text(encoding="utf-8")


def test_nothing_in_the_demo_folder_asks_a_server_for_anything(site):
    """Every page is static: the only fetches go to data/, through the shim."""
    shim = (site / "static-demo.js").read_text(encoding="utf-8")
    assert "data/${file}" in shim
    for name in ("app.html", "class.html", "approve.html", "report.html"):
        page = (site / name).read_text(encoding="utf-8")
        assert '<script src="static-demo.js"></script>' in page
        # The shim has to be in place before the page's own code runs.
        assert page.index("static-demo.js") < page.index('src="app.js"')


# ---------------------------------------------------------------------------
# The pages themselves.
# ---------------------------------------------------------------------------


def test_a_disabled_consent_button_can_still_explain_itself(site):
    """A disabled button fires no click, so the shim switches them back on."""
    shim = (site / "static-demo.js").read_text(encoding="utf-8")

    assert "wakeButtons" in shim
    assert "MutationObserver" in shim
    # And the one line the class list shows instead is true of this demo.
    settings = json.loads((site / "data" / "settings.json").read_text(encoding="utf-8"))
    assert settings["can_ask_for_consent"] is False
    assert settings["can_place_calls"] is False
    assert len(settings["blockers"]) == 1
    assert "static demo" in settings["blockers"][0]


def test_every_acting_button_has_a_note_waiting_for_it(site):
    """Nothing that would call, record, upload or write is left unexplained."""
    shim = (site / "static-demo.js").read_text(encoding="utf-8")
    for selector in (
        "#mic",            # say tonight's page
        "#plan",           # find the page
        "#approve",        # call tonight
        "#ask-all",        # ask the whole class for consent
        "ul.children button",  # ask one family
        ".filebutton",     # photograph the register
        "#register-mic",   # say a correction
        "#register-save",  # write the rows as children
    ):
        assert f"'{selector}'" in shim, f"{selector} has no note"
    assert "This demo doesn't place calls." in shim


def test_every_page_carries_the_banner(site):
    for name in ("index.html", "app.html", "class.html", "approve.html", "report.html"):
        page = (site / name).read_text(encoding="utf-8")
        assert "demo-site-banner" in page
        assert "This is a demo with a made-up class" in page
        assert "github.com/aarushitandon0/paathshaam" in page
        assert '<link rel="stylesheet" href="demo-site.css">' in page


def test_the_banner_is_in_the_flow_so_it_cannot_cover_the_hero(site):
    """On a phone a floating banner would sit over the first screen."""
    css = (site / "demo-site.css").read_text(encoding="utf-8")
    assert "position: fixed" not in css
    assert "position: sticky" not in css


def test_the_landing_pages_banner_is_the_night_one(site):
    assert "demo-site-banner night" in (site / "index.html").read_text(encoding="utf-8")
    assert "demo-site-banner night" not in (site / "app.html").read_text(
        encoding="utf-8"
    )


def test_see_the_demo_class_points_at_the_static_morning_list(site):
    page = (site / "index.html").read_text(encoding="utf-8")
    run_id = json.loads(
        (site / "data" / "index.json").read_text(encoding="utf-8")
    )["run_id"]

    assert f'href="report.html?run={run_id}"' in page
    assert 'href="/demo"' not in page


def test_no_served_only_link_survives_the_copy(site):
    """``/app`` and ``/`` are routes on the server, not files on a static host."""
    for name in ("index.html", "app.html", "class.html", "approve.html", "report.html"):
        page = (site / name).read_text(encoding="utf-8")
        assert 'href="/app"' not in page
        assert 'href="/"' not in page
        assert 'href="/demo"' not in page


def test_the_name_is_spelled_with_a_lowercase_s(site):
    for name in ("index.html", "app.html", "class.html", "approve.html", "report.html"):
        assert "PaathShaam" not in (site / name).read_text(encoding="utf-8")
    assert "PaathShaam" not in (site / "app.css").read_text(encoding="utf-8")


def test_a_page_is_rewritten_without_touching_the_original():
    before = (
        '<html><head><title>x</title></head><body>\n'
        '<a href="/app">Tonight</a><a href="/demo">Demo</a><a href="/">Home</a>\n'
        '<script src="app.js"></script></body></html>'
    )

    after = to_static_page(before, name="app.html", run_id=7)

    assert 'href="app.html"' in after
    assert 'href="report.html?run=7"' in after
    assert 'href="index.html"' in after
    assert "demo-site-banner" in after
    assert 'href="/' not in after


def test_every_frontend_page_is_in_the_copy_list():
    """A screen added to the app must not be forgotten by the export."""
    frontend = Path(__file__).resolve().parents[2] / "frontend"
    on_disk = {path.name for path in frontend.glob("*.html")}
    # index.html is the owner's own scratch copy of the landing page and is not
    # a screen of the app.
    assert on_disk - {"index.html"} <= set(PAGES)


# ---------------------------------------------------------------------------
# Standing in for Sarvam 105B.
# ---------------------------------------------------------------------------


def test_the_local_stand_in_reads_the_page_number(config):
    request = local_understand("Class 3B, Hindi, page 32, aaj shaam saat baje", config)

    assert request.page == 32
    assert request.class_label == "Class 3B"
    assert request.call_at.hour == 19
    assert request.call_at.minute == 0


def test_the_local_stand_in_falls_back_to_the_demo_page(config):
    assert local_understand("Class 3B please", config).page == 32
