"""The one-call script's own logic. No API key, no phone, no network.

The call itself cannot be tested without a phone line; what can be tested is
what gets sent per call, and that the child's audio is gone afterwards.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from paathshaam.call_one import _clean_up, build_agent_variables, build_parser


def test_every_detail_the_agent_reads_out_is_sent_per_call():
    variables = build_agent_variables(
        child_name="Aarav",
        teacher_name="Sunita madam",
        school_name="ZP School Wagholi",
        page="32",
        passage_id="hindi_class3_baag",
    )

    assert variables == {
        "child_name": "Aarav",
        "teacher_name": "Sunita madam",
        "school_name": "ZP School Wagholi",
        "page": "32",
        "passage_id": "hindi_class3_baag",
    }


def test_no_page_leaves_the_variable_out_so_the_agents_own_default_is_used():
    """Sending page="" would have the agent read out an empty page number."""
    variables = build_agent_variables(
        child_name="Aarav",
        teacher_name="Sunita madam",
        school_name="ZP School",
        page=None,
        passage_id="hindi_class3_baag",
    )

    assert "page" not in variables
    assert variables["child_name"] == "Aarav"


def test_the_variable_names_match_the_agent_config():
    """These names must match agent/reading_agent.yaml exactly."""
    from paathshaam.voice_agent import READING_VARIABLES

    variables = build_agent_variables(
        child_name="A",
        teacher_name="B",
        school_name="C",
        page="1",
        passage_id="D",
        passage_text="E",
    )

    assert set(variables) == set(READING_VARIABLES)


# --------------------------------------------------------------------------
# Deleting the child's audio
# --------------------------------------------------------------------------


def test_the_work_directory_and_every_piece_of_audio_in_it_is_deleted(tmp_path, capsys):
    work_dir = tmp_path / "paathshaam_call_abc"
    (work_dir / "scoring" / "chunks").mkdir(parents=True)
    (work_dir / "call_stereo.wav").write_bytes(b"stereo")
    (work_dir / "caller_channel.wav").write_bytes(b"caller")
    (work_dir / "scoring" / "phone_8k_mono.wav").write_bytes(b"phone")
    (work_dir / "scoring" / "chunks" / "chunk_000.wav").write_bytes(b"chunk")

    _clean_up(work_dir, downloaded=True, keep_audio=False)

    assert not work_dir.exists()
    assert "Recording deleted" in capsys.readouterr().out


def test_keep_audio_warns_that_a_childs_voice_was_left_behind(tmp_path, capsys):
    work_dir = tmp_path / "paathshaam_call_abc"
    work_dir.mkdir()
    (work_dir / "call_stereo.wav").write_bytes(b"stereo")

    _clean_up(work_dir, downloaded=True, keep_audio=True)

    assert work_dir.exists()
    assert "warning" in capsys.readouterr().out


def test_a_recording_the_owner_supplied_is_not_claimed_to_be_deleted(tmp_path, capsys):
    work_dir = tmp_path / "paathshaam_call_abc"
    work_dir.mkdir()

    _clean_up(work_dir, downloaded=False, keep_audio=False)

    assert not work_dir.exists()
    assert "Recording deleted" not in capsys.readouterr().out


# --------------------------------------------------------------------------
# The command line
# --------------------------------------------------------------------------


def test_the_passage_is_the_only_thing_always_needed():
    args = build_parser().parse_args(
        ["--phone", "+919876543210", "--child", "Aarav", "--passage", "p.txt"]
    )

    assert args.passage == "p.txt"
    assert args.lang == "hi-IN"
    assert args.port == 8787
    assert args.keep_audio is False


def test_a_call_cannot_be_placed_without_a_number_and_a_name(tmp_path, capsys):
    from paathshaam.call_one import main

    passage = tmp_path / "p.txt"
    passage.write_text("बाग", encoding="utf-8")

    assert main(["--passage", str(passage)]) == 1
    assert "--phone and --child" in capsys.readouterr().err


def test_a_missing_passage_file_is_caught_before_anything_is_dialled(tmp_path, capsys):
    from paathshaam.call_one import main

    code = main(
        [
            "--phone",
            "+919876543210",
            "--child",
            "Aarav",
            "--passage",
            str(tmp_path / "nope.txt"),
        ]
    )

    assert code == 1
    assert "no such passage file" in capsys.readouterr().err


def test_a_missing_recording_file_is_caught_too(tmp_path, capsys):
    from paathshaam.call_one import main

    passage = tmp_path / "p.txt"
    passage.write_text("बाग", encoding="utf-8")

    code = main(
        ["--passage", str(passage), "--recording", str(tmp_path / "nope.wav")]
    )

    assert code == 1
    assert "no such recording" in capsys.readouterr().err
