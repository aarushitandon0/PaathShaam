"""Understanding the teacher's one sentence. No API key: the clients are fakes.

What is tested here is everything Paathshaam does with Sarvam 105B's answer -
the checking, the defaults (7 pm, today) and the "I could not tell which page"
error - plus the exact request that goes out, so a change to the structured
output call shows up as a failing test. How well the model itself hears
"aaj shaam saat baje" can only be measured with a real key; `--text` on
`plan_tonight` is there for that.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from paathshaam.config import ScoringConfig
from paathshaam.sarvam_client import SarvamCallFailed
from paathshaam.understand import (
    MAX_PAGE,
    SCHEMA_NAME,
    CouldNotUnderstand,
    build_request,
    clean_section,
    fields_from_completion,
    parse_clock_time,
    transcribe_teacher,
    understand_audio,
    understand_text,
)

#: Six o'clock in the evening, so "7 pm today" is still in the future.
NOW = datetime(2026, 12, 26, 18, 0)


def completion(fields: dict, *, finish_reason: str = "stop") -> dict:
    """A chat completion shaped like Sarvam's, with the JSON in `content`."""
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "choices": [
            {
                "index": 0,
                "finish_reason": finish_reason,
                "message": {
                    "role": "assistant",
                    "content": json.dumps(fields, ensure_ascii=False),
                },
            }
        ],
    }


class FakeChat:
    """Records what was asked and hands back one canned reply."""

    def __init__(self, reply):
        self.reply = reply
        self.calls: list[dict] = []

    def completions_v2(self, **kwargs):
        self.calls.append(kwargs)
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


class FakeSpeechToText:
    def __init__(self, transcript: str = ""):
        self.transcript = transcript
        self.calls: list[dict] = []

    def transcribe(self, **kwargs):
        self.calls.append(kwargs)
        return type("Response", (), {"transcript": self.transcript})()


class FakeClient:
    def __init__(self, reply=None, transcript: str = ""):
        self.chat = FakeChat(reply)
        self.speech_to_text = FakeSpeechToText(transcript)


def fields(**overrides) -> dict:
    """The seven fields the schema asks for, with "not said" defaults."""
    base = {
        "class_number": 0,
        "section": "",
        "subject": "",
        "page": 0,
        "call_time": "",
        "call_day": "unknown",
        "language_code": "",
    }
    base.update(overrides)
    return base


# --------------------------------------------------------------------------
# The three ways she might say it
# --------------------------------------------------------------------------


HINGLISH = (
    "Class 3B, Hindi, page 32, aaj shaam saat baje",
    fields(
        class_number=3,
        section="B",
        subject="Hindi",
        page=32,
        call_time="19:00",
        call_day="today",
        language_code="en-IN",
    ),
)
HINDI = (
    "कक्षा तीन बी, हिंदी, पृष्ठ बत्तीस, आज शाम सात बजे",
    fields(
        class_number=3,
        section="ब",
        subject="हिंदी",
        page=32,
        call_time="19:00",
        call_day="today",
        language_code="hi-IN",
    ),
)
MARATHI = (
    "इयत्ता तिसरी ब, मराठी, पान बत्तीस, आज संध्याकाळी सात वाजता",
    fields(
        class_number=3,
        section="B",
        subject="Marathi",
        page=32,
        call_time="19:00",
        call_day="today",
        language_code="mr-IN",
    ),
)


@pytest.mark.parametrize(
    "transcript,model_fields",
    [HINGLISH, HINDI, MARATHI],
    ids=["hinglish", "hindi", "marathi"],
)
def test_one_sentence_becomes_a_class_a_page_and_a_time(
    config: ScoringConfig, transcript, model_fields
):
    client = FakeClient(completion(model_fields))

    request = understand_text(transcript, config, client=client, now=NOW)

    assert request.class_number == 3
    assert request.section == "B"
    assert request.class_label == "Class 3B"
    assert request.page == 32
    assert request.call_at == datetime(2026, 12, 26, 19, 0)
    assert request.call_time_label == "7:00 pm"
    assert request.transcript == transcript
    assert request.defaults_used == ()


def test_a_devanagari_section_letter_becomes_the_register_letter(config):
    request = build_request(
        fields(class_number=3, section="ब", page=32, call_time="19:00", call_day="today"),
        transcript="कक्षा तीन ब",
        config=config,
        now=NOW,
    )
    assert request.section == "B"


@pytest.mark.parametrize(
    "raw,expected",
    [("B", "B"), ("b", "B"), ("ब", "B"), (" a. ", "A"), ("", None), ("Hindi", None)],
)
def test_a_section_is_folded_to_one_letter(raw, expected):
    assert clean_section(raw) == expected


# --------------------------------------------------------------------------
# Defaults: 7 pm, today
# --------------------------------------------------------------------------


def test_no_time_means_seven_in_the_evening(config):
    request = build_request(
        fields(class_number=3, section="B", subject="Hindi", page=32),
        transcript="Class 3B, Hindi, page 32",
        config=config,
        now=NOW,
    )

    assert request.call_at == datetime(2026, 12, 26, 19, 0)
    assert any("call time (19:00)" in d for d in request.defaults_used)
    assert any("day (today)" in d for d in request.defaults_used)


def test_the_default_time_can_be_changed(config):
    evening = ScoringConfig(default_call_time="18:30")
    request = build_request(
        fields(class_number=3, page=32),
        transcript="Class 3, page 32",
        config=evening,
        now=NOW,
    )
    assert request.call_at == datetime(2026, 12, 26, 18, 30)


def test_tomorrow_moves_the_calls_a_day_on(config):
    request = build_request(
        fields(class_number=3, page=32, call_time="19:00", call_day="tomorrow"),
        transcript="Class 3, page 32, kal shaam saat baje",
        config=config,
        now=NOW,
    )
    assert request.call_at == datetime(2026, 12, 27, 19, 0)
    assert request.defaults_used == ("section (she named no section)",
                                     "subject (taken from the class's only book)")


def test_a_time_that_has_already_passed_is_flagged_not_refused(config):
    late = datetime(2026, 12, 26, 21, 30)
    request = build_request(
        fields(class_number=3, page=32, call_time="19:00", call_day="today"),
        transcript="Class 3, page 32, shaam saat baje",
        config=config,
        now=late,
    )
    assert request.call_at == datetime(2026, 12, 26, 19, 0)
    assert any("already passed" in note for note in request.notes)


def test_no_section_and_no_subject_are_recorded_as_filled_in(config):
    request = build_request(
        fields(class_number=3, page=32, call_time="19:00", call_day="today"),
        transcript="Class 3, page 32",
        config=config,
        now=NOW,
    )
    assert request.section is None
    assert request.subject is None
    assert request.class_label == "Class 3"
    assert len(request.defaults_used) == 2


@pytest.mark.parametrize(
    "raw,expected",
    [("19:00", (19, 0)), ("7:05", (7, 5)), ("19.30", (19, 30)), ("00:00", (0, 0))],
)
def test_a_clock_time_is_read(raw, expected):
    parsed = parse_clock_time(raw)
    assert parsed is not None
    assert (parsed.hour, parsed.minute) == expected


@pytest.mark.parametrize("raw", ["", "evening", "25:00", "19:70", "7 pm", "1900"])
def test_anything_that_is_not_a_clock_time_is_refused(raw):
    assert parse_clock_time(raw) is None


# --------------------------------------------------------------------------
# When something is missing, say which thing
# --------------------------------------------------------------------------


def test_a_sentence_with_no_page_says_which_page_is_missing(config):
    with pytest.raises(CouldNotUnderstand) as caught:
        build_request(
            fields(class_number=3, section="B", subject="Hindi"),
            transcript="Class 3B, Hindi, aaj shaam saat baje",
            config=config,
            now=NOW,
        )
    assert caught.value.missing == ["which page"]
    assert "which page" in str(caught.value)
    # The error shows her what a good sentence sounds like.
    assert "Class 3B, Hindi, page 32" in str(caught.value)


def test_a_sentence_with_no_class_says_so(config):
    with pytest.raises(CouldNotUnderstand) as caught:
        build_request(
            fields(page=32, subject="Hindi"),
            transcript="Hindi, page 32",
            config=config,
            now=NOW,
        )
    assert caught.value.missing == ["which class"]


def test_a_sentence_with_neither_names_both(config):
    with pytest.raises(CouldNotUnderstand) as caught:
        build_request(
            fields(), transcript="aaj shaam saat baje", config=config, now=NOW
        )
    assert caught.value.missing == ["which class", "which page"]


def test_a_chapter_is_not_a_page(config):
    """"Paath 4" leaves page at 0, and the teacher is asked for a page."""
    with pytest.raises(CouldNotUnderstand):
        build_request(
            fields(class_number=3, subject="Hindi", page=0),
            transcript="Class 3B, Hindi, paath chaar",
            config=config,
            now=NOW,
        )


def test_an_impossible_page_number_is_refused(config):
    with pytest.raises(CouldNotUnderstand) as caught:
        build_request(
            fields(class_number=3, page=MAX_PAGE + 1),
            transcript="Class 3, page three thousand two hundred",
            config=config,
            now=NOW,
        )
    assert "past any school textbook" in str(caught.value)


@pytest.mark.parametrize("class_number", [0, -1, 13])
def test_a_class_outside_school_is_refused(config, class_number):
    with pytest.raises(CouldNotUnderstand):
        build_request(
            fields(class_number=class_number, page=32),
            transcript="...",
            config=config,
            now=NOW,
        )


def test_an_empty_sentence_never_reaches_the_model(config):
    client = FakeClient(completion(fields()))
    with pytest.raises(CouldNotUnderstand):
        understand_text("   ", config, client=client, now=NOW)
    assert client.chat.calls == []


# --------------------------------------------------------------------------
# The request that actually goes to Sarvam 105B
# --------------------------------------------------------------------------


def test_the_model_is_asked_for_strict_structured_output(config):
    client = FakeClient(completion(HINGLISH[1]))

    understand_text(HINGLISH[0], config, client=client, now=NOW)

    sent = client.chat.calls[0]
    assert sent["model"] == "sarvam-105b"
    assert sent["temperature"] == 0.0
    assert sent["max_tokens"] == config.chat_max_tokens

    response_format = sent["response_format"]
    assert response_format["type"] == "json_schema"
    assert response_format["json_schema"]["name"] == SCHEMA_NAME
    assert response_format["json_schema"]["strict"] is True

    schema = response_format["json_schema"]["schema"]
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == set(schema["properties"])
    # Nothing nullable: "not said" is 0, "" or "unknown".
    assert all(
        isinstance(prop["type"], str) for prop in schema["properties"].values()
    )


def test_the_sentence_and_todays_date_are_both_sent(config):
    client = FakeClient(completion(HINGLISH[1]))

    understand_text(HINGLISH[0], config, client=client, now=NOW)

    messages = client.chat.calls[0]["messages"]
    assert messages[0]["role"] == "system"
    assert messages[1]["role"] == "user"
    assert "2026-12-26" in messages[1]["content"]
    assert HINGLISH[0] in messages[1]["content"]


def test_a_failing_model_call_is_reported_without_the_key(config):
    client = FakeClient(RuntimeError("connection reset"))
    with pytest.raises(SarvamCallFailed) as caught:
        understand_text("Class 3B, page 32", config, client=client, now=NOW)
    assert "Sarvam 105B" in str(caught.value)


# --------------------------------------------------------------------------
# Reading the reply
# --------------------------------------------------------------------------


def test_the_json_string_in_content_is_parsed():
    parsed = fields_from_completion(completion(fields(class_number=3, page=32)))
    assert parsed["class_number"] == 3
    assert parsed["page"] == 32


def test_json_wrapped_in_a_code_fence_is_still_read():
    reply = {
        "choices": [
            {
                "finish_reason": "stop",
                "message": {"content": '```json\n{"page": 32}\n```'},
            }
        ]
    }
    assert fields_from_completion(reply)["page"] == 32


def test_a_reply_that_is_not_json_says_so():
    reply = {"choices": [{"message": {"content": "Class 3B, page 32"}}]}
    with pytest.raises(SarvamCallFailed) as caught:
        fields_from_completion(reply)
    assert "not the JSON" in str(caught.value)


def test_thinking_that_ate_the_token_budget_says_how_to_fix_it():
    """sarvam-105b thinks by default, and its thinking counts against max_tokens."""
    reply = {
        "choices": [
            {
                "finish_reason": "length",
                "message": {
                    "content": "",
                    "reasoning_content": "The teacher said class 3B, so...",
                },
            }
        ]
    }
    with pytest.raises(SarvamCallFailed) as caught:
        fields_from_completion(reply)
    assert "PAATHSHAAM_CHAT_MAX_TOKENS" in str(caught.value)


def test_no_choices_at_all_says_so():
    with pytest.raises(SarvamCallFailed):
        fields_from_completion({"choices": []})


# --------------------------------------------------------------------------
# Saaras, then the model
# --------------------------------------------------------------------------


def test_the_spoken_sentence_goes_through_saaras_then_the_model(config, tmp_path):
    audio = tmp_path / "teacher.wav"
    audio.write_bytes(b"not really a wav, the client is a fake")
    client = FakeClient(completion(HINDI[1]), transcript=HINDI[0])

    request = understand_audio(audio, config, client=client, now=NOW)

    assert request.page == 32
    assert request.transcript == HINDI[0]

    asked = client.speech_to_text.calls[0]
    assert asked["model"] == config.stt_model
    # transcribe, not verbatim: her own stumbles are not the point here.
    assert asked["mode"] == "transcribe"
    assert asked["language_code"] == "unknown"


def test_silence_is_reported_rather_than_guessed_at(config, tmp_path):
    audio = tmp_path / "silence.wav"
    audio.write_bytes(b"\0")
    client = FakeClient(completion(fields()), transcript="")

    with pytest.raises(SarvamCallFailed) as caught:
        understand_audio(audio, config, client=client, now=NOW)
    assert "heard nothing" in str(caught.value)


def test_a_missing_recording_says_which_file(config):
    client = FakeClient(completion(fields()))
    with pytest.raises(SarvamCallFailed) as caught:
        transcribe_teacher(Path("no-such-file.wav"), config, client=client)
    assert "no-such-file.wav" in str(caught.value)


def test_the_plan_is_json_safe(config):
    client = FakeClient(completion(MARATHI[1]))
    request = understand_text(MARATHI[0], config, client=client, now=NOW)

    payload = json.loads(json.dumps(request.to_dict(), ensure_ascii=False))
    assert payload["class_label"] == "Class 3B"
    assert payload["call_at"] == "2026-12-26T19:00"
    assert payload["call_time_label"] == "7:00 pm"
