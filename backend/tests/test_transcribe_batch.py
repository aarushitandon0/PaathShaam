"""The Saaras Batch API route. No API key needed: the client is a fake.

The output shapes here are the ones documented at
https://docs.sarvam.ai/api/api-guides-tutorials/speech-to-text/how-to/word-level-timestamps
so a change in what Saaras returns shows up as a failing test.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from paathshaam.config import ScoringConfig
from paathshaam.sarvam_client import SarvamCallFailed
from paathshaam.scoring import transcribe_reading
from paathshaam.transcribe_batch import (
    spoken_words_from_batch_output,
    transcribe_whole_reading,
)

WORD_OUTPUT = {
    "request_id": "20261225_f7e630fe-d31e-48f0-b545-f6967cdce653",
    "transcript": "नमस्ते, आप कैसे हैं?",
    "words": [
        {"text": "नमस्ते,", "start": 0.018, "end": 0.667},
        {"text": "आप", "start": 0.784, "end": 1.028},
        {"text": "कैसे", "start": 1.061, "end": 1.36},
        {"text": "हैं?", "start": 1.37, "end": 1.673},
    ],
    "language_code": "hi-IN",
}


# --------------------------------------------------------------------------
# Reading one downloaded output file
# --------------------------------------------------------------------------


def test_words_come_back_on_the_files_own_timeline():
    spoken = spoken_words_from_batch_output(WORD_OUTPUT)

    assert [w.text for w in spoken] == ["नमस्ते,", "आप", "कैसे", "हैं?"]
    assert spoken[0].start == pytest.approx(0.018)
    assert spoken[-1].end == pytest.approx(1.673)
    # One job, one timeline: nothing has to be shifted by a chunk offset.
    assert all(w.chunk_index == 0 for w in spoken)


def test_a_word_saaras_could_not_time_keeps_its_text():
    payload = {
        "transcript": "नमस्ते ठीक",
        "words": [
            {"text": "नमस्ते,", "start": 0.12, "end": 0.66},
            {"text": "ठीक", "start": None, "end": None},
        ],
    }

    spoken = spoken_words_from_batch_output(payload)

    assert len(spoken) == 2
    assert spoken[1].text == "ठीक"
    assert spoken[1].start is None
    # No timestamp means the scorer treats it as unclear, so never wrong.
    assert not spoken[1].is_clear


def test_blank_word_entries_are_dropped():
    payload = {"words": [{"text": "  ", "start": 0.1, "end": 0.2}], "transcript": "क"}

    assert [w.text for w in spoken_words_from_batch_output(payload)] == ["क"]


def test_a_transcript_with_no_word_list_is_still_scored_without_times():
    payload = {"transcript": "हमारे गाँव में एक छोटा बाग है", "words": None}

    spoken = spoken_words_from_batch_output(payload)

    assert [w.text for w in spoken][:3] == ["हमारे", "गाँव", "में"]
    assert all(w.start is None for w in spoken)


def test_an_empty_result_gives_no_words_rather_than_an_error():
    assert spoken_words_from_batch_output({"transcript": "", "words": []}) == []


def test_the_legacy_timestamps_key_is_ignored_in_favour_of_words():
    """Batch output always has a `timestamps` key, often null. Read `words`."""
    payload = dict(WORD_OUTPUT, timestamps=None)

    assert len(spoken_words_from_batch_output(payload)) == 4


# --------------------------------------------------------------------------
# A fake batch job, so the whole flow is exercised without a key
# --------------------------------------------------------------------------


class FakeJob:
    def __init__(self, output: dict | None, *, failed: list | None = None):
        self.output = output
        self.failed = failed or []
        self.uploaded: list[str] = []
        self.started = False
        self.waited: dict | None = None

    def upload_files(self, file_paths):
        self.uploaded = list(file_paths)

    def start(self):
        self.started = True

    def wait_until_complete(self, poll_interval=5, timeout=600):
        self.waited = {"poll_interval": poll_interval, "timeout": timeout}

    def get_file_results(self):
        if self.failed:
            return {"successful": [], "failed": self.failed}
        return {"successful": [{"file_name": "reading.wav"}], "failed": []}

    def download_outputs(self, output_dir):
        Path(output_dir).mkdir(parents=True, exist_ok=True)
        (Path(output_dir) / "0.json").write_text(
            json.dumps(self.output, ensure_ascii=False), encoding="utf-8"
        )


class FakeJobApi:
    def __init__(self, job: FakeJob, *, raises: Exception | None = None):
        self.job = job
        self.raises = raises
        self.kwargs: dict | None = None

    def create_job(self, **kwargs):
        self.kwargs = kwargs
        if self.raises is not None:
            raise self.raises
        return self.job


class FakeClient:
    def __init__(self, job_api: FakeJobApi):
        self.speech_to_text_job = job_api


def write_wav(path: Path, seconds: float = 40.0) -> Path:
    """A long-enough 8 kHz mono WAV, so the batch route is the one chosen."""
    rate = 8_000
    t = np.linspace(0, seconds, int(seconds * rate), endpoint=False)
    sf.write(str(path), (0.3 * np.sin(2 * np.pi * 300 * t)).astype(np.float32), rate)
    return path


def test_the_job_asks_for_verbatim_word_timestamps_and_keyterms(tmp_path):
    job = FakeJob(WORD_OUTPUT)
    api = FakeJobApi(job)
    wav = write_wav(tmp_path / "reading.wav", seconds=5.0)

    spoken, notes = transcribe_whole_reading(
        wav,
        "hi-IN",
        ["बाग", "चिड़िया"],
        ScoringConfig(),
        tmp_path / "out",
        client=FakeClient(api),
    )

    assert api.kwargs == {
        "model": "saaras:v4",
        "mode": "verbatim",
        "language_code": "hi-IN",
        "timestamp_granularity": "word",
        "keyterms": ["बाग", "चिड़िया"],
    }
    assert job.uploaded == [str(wav)]
    assert job.started
    assert len(spoken) == 4
    assert any("verbatim" in note for note in notes)


def test_no_more_than_fifty_keyterms_are_sent(tmp_path):
    api = FakeJobApi(FakeJob(WORD_OUTPUT))
    wav = write_wav(tmp_path / "reading.wav", seconds=5.0)

    transcribe_whole_reading(
        wav,
        "hi-IN",
        [f"शब्द{i}" for i in range(80)],
        ScoringConfig(),
        tmp_path / "out",
        client=FakeClient(api),
    )

    assert api.kwargs is not None
    assert len(api.kwargs["keyterms"]) == 50


def test_keyterms_are_not_sent_to_a_model_that_rejects_them(tmp_path):
    api = FakeJobApi(FakeJob(WORD_OUTPUT))
    wav = write_wav(tmp_path / "reading.wav", seconds=5.0)

    transcribe_whole_reading(
        wav,
        "hi-IN",
        ["बाग"],
        ScoringConfig(stt_model="saaras:v3"),
        tmp_path / "out",
        client=FakeClient(api),
    )

    assert api.kwargs is not None
    assert "keyterms" not in api.kwargs


def test_the_configured_poll_and_timeout_are_used(tmp_path):
    job = FakeJob(WORD_OUTPUT)
    wav = write_wav(tmp_path / "reading.wav", seconds=5.0)

    transcribe_whole_reading(
        wav,
        "hi-IN",
        [],
        ScoringConfig(batch_poll_seconds=7.0, batch_timeout_seconds=1800.0),
        tmp_path / "out",
        client=FakeClient(FakeJobApi(job)),
    )

    assert job.waited == {"poll_interval": 7, "timeout": 1800}


def test_untimed_words_are_reported_to_the_teacher(tmp_path):
    output = {
        "transcript": "नमस्ते ठीक",
        "words": [
            {"text": "नमस्ते", "start": 0.1, "end": 0.6},
            {"text": "ठीक", "start": None, "end": None},
        ],
    }
    wav = write_wav(tmp_path / "reading.wav", seconds=5.0)

    _, notes = transcribe_whole_reading(
        wav,
        "hi-IN",
        [],
        ScoringConfig(),
        tmp_path / "out",
        client=FakeClient(FakeJobApi(FakeJob(output))),
    )

    assert any("without a timestamp" in note for note in notes)
    assert any("never wrong" in note for note in notes)


def test_a_job_that_times_out_says_how_to_change_it(tmp_path):
    class TimingOutJob(FakeJob):
        def wait_until_complete(self, poll_interval=5, timeout=600):
            raise TimeoutError("job 123 is still Running")

    wav = write_wav(tmp_path / "reading.wav", seconds=5.0)

    with pytest.raises(SarvamCallFailed) as raised:
        transcribe_whole_reading(
            wav,
            "hi-IN",
            [],
            ScoringConfig(),
            tmp_path / "out",
            client=FakeClient(FakeJobApi(TimingOutJob(WORD_OUTPUT))),
        )

    assert "PAATHSHAAM_BATCH_TIMEOUT_SECONDS" in str(raised.value)


def test_a_file_saaras_could_not_transcribe_is_reported(tmp_path):
    job = FakeJob(None, failed=[{"file_name": "reading.wav", "error_message": "too quiet"}])
    wav = write_wav(tmp_path / "reading.wav", seconds=5.0)

    with pytest.raises(SarvamCallFailed, match="too quiet"):
        transcribe_whole_reading(
            wav,
            "hi-IN",
            [],
            ScoringConfig(),
            tmp_path / "out",
            client=FakeClient(FakeJobApi(job)),
        )


def test_a_job_that_downloads_nothing_is_an_error_not_an_empty_reading(tmp_path):
    class SilentJob(FakeJob):
        def download_outputs(self, output_dir):
            Path(output_dir).mkdir(parents=True, exist_ok=True)

    wav = write_wav(tmp_path / "reading.wav", seconds=5.0)

    with pytest.raises(SarvamCallFailed, match="no JSON output"):
        transcribe_whole_reading(
            wav,
            "hi-IN",
            [],
            ScoringConfig(),
            tmp_path / "out",
            client=FakeClient(FakeJobApi(SilentJob(WORD_OUTPUT))),
        )


# --------------------------------------------------------------------------
# Choosing the route
# --------------------------------------------------------------------------


def test_a_long_reading_goes_to_the_batch_api(tmp_path):
    api = FakeJobApi(FakeJob(WORD_OUTPUT))
    wav = write_wav(tmp_path / "phone.wav", seconds=40.0)

    spoken, notes = transcribe_reading(
        wav,
        40.0,
        "hi-IN",
        ["बाग"],
        ScoringConfig(),
        tmp_path,
        client=FakeClient(api),
    )

    assert api.kwargs is not None  # the job was created
    assert len(spoken) == 4
    assert any("batch job" in note for note in notes)


def test_a_short_reading_stays_on_the_synchronous_route(tmp_path, monkeypatch):
    """Under 30 seconds fits in one synchronous request, so no job is needed."""
    api = FakeJobApi(FakeJob(WORD_OUTPUT))
    wav = write_wav(tmp_path / "phone.wav", seconds=5.0)

    calls: list[str] = []
    monkeypatch.setattr(
        "paathshaam.scoring.transcribe_chunks",
        lambda *args, **kwargs: (calls.append("sync") or ([], [])),
    )

    _, notes = transcribe_reading(
        wav, 5.0, "hi-IN", [], ScoringConfig(), tmp_path, client=FakeClient(api)
    )

    assert api.kwargs is None  # no batch job was created
    assert calls == ["sync"]
    assert any("synchronous" in note for note in notes)


def test_turning_the_batch_route_off_falls_back_to_splitting(tmp_path, monkeypatch):
    api = FakeJobApi(FakeJob(WORD_OUTPUT))
    wav = write_wav(tmp_path / "phone.wav", seconds=40.0)
    monkeypatch.setattr(
        "paathshaam.scoring.transcribe_chunks", lambda *args, **kwargs: ([], [])
    )

    _, notes = transcribe_reading(
        wav,
        40.0,
        "hi-IN",
        [],
        ScoringConfig(use_batch=False),
        tmp_path,
        client=FakeClient(api),
    )

    assert api.kwargs is None
    assert any("synchronous" in note for note in notes)


def test_a_failed_batch_job_falls_back_to_splitting_rather_than_losing_the_reading(
    tmp_path, monkeypatch
):
    api = FakeJobApi(FakeJob(None), raises=RuntimeError("queue is full"))
    wav = write_wav(tmp_path / "phone.wav", seconds=40.0)
    monkeypatch.setattr(
        "paathshaam.scoring.transcribe_chunks", lambda *args, **kwargs: ([], [])
    )

    _, notes = transcribe_reading(
        wav, 40.0, "hi-IN", [], ScoringConfig(), tmp_path, client=FakeClient(api)
    )

    assert any("falling back" in note for note in notes)
    assert any("synchronous" in note for note in notes)
