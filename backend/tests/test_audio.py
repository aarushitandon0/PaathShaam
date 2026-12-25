"""Phone-quality conversion and splitting at pauses. No API key needed.

Test audio is generated, so these tests need no recordings.
"""

from __future__ import annotations

import numpy as np
import pytest
import soundfile as sf

from paathshaam.audio import (
    PHONE_SAMPLE_RATE,
    AudioError,
    clarity_db_for_span,
    find_silences,
    frame_rms,
    load_audio,
    noise_floor_db,
    plan_chunks,
    split_for_transcription,
    to_phone_audio,
)


def write_tone(
    path, seconds: float = 1.0, sample_rate: int = 44_100, channels: int = 1
) -> None:
    """A quiet 220 Hz tone: stands in for speech well enough for energy tests."""
    t = np.linspace(0, seconds, int(seconds * sample_rate), endpoint=False)
    wave = (0.3 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
    data = np.column_stack([wave] * channels) if channels > 1 else wave
    sf.write(str(path), data, sample_rate, subtype="PCM_16")


def write_speech_and_pauses(
    path,
    pattern: list[tuple[float, bool]],
    sample_rate: int = PHONE_SAMPLE_RATE,
) -> None:
    """Write alternating loud and quiet stretches: (seconds, is_speech) pairs."""
    pieces = []
    rng = np.random.default_rng(7)
    for seconds, is_speech in pattern:
        n = int(seconds * sample_rate)
        if is_speech:
            t = np.linspace(0, seconds, n, endpoint=False)
            pieces.append(0.4 * np.sin(2 * np.pi * 300 * t))
        else:
            pieces.append(0.0005 * rng.standard_normal(n))  # line noise, not silence
    sf.write(str(path), np.concatenate(pieces).astype(np.float32), sample_rate,
             subtype="PCM_16")


# --- conversion -------------------------------------------------------------


def test_conversion_gives_8k_mono(tmp_path):
    source = tmp_path / "in.wav"
    write_tone(source, seconds=2.0, sample_rate=44_100, channels=2)

    out = to_phone_audio(source, tmp_path / "out.wav")
    info = sf.info(str(out))

    assert info.samplerate == PHONE_SAMPLE_RATE
    assert info.channels == 1
    assert info.subtype == "PCM_16"
    assert 1.9 < info.duration < 2.1  # length is preserved


def test_conversion_from_8k_mono_is_a_no_op_in_shape(tmp_path):
    source = tmp_path / "in.wav"
    write_tone(source, seconds=1.0, sample_rate=PHONE_SAMPLE_RATE)
    out = to_phone_audio(source, tmp_path / "out.wav")
    assert sf.info(str(out)).samplerate == PHONE_SAMPLE_RATE


def test_upsampling_from_a_low_rate_also_works(tmp_path):
    source = tmp_path / "in.wav"
    write_tone(source, seconds=1.0, sample_rate=16_000)
    out = to_phone_audio(source, tmp_path / "out.wav")
    assert sf.info(str(out)).samplerate == PHONE_SAMPLE_RATE


def test_the_telephone_filter_can_be_turned_on(tmp_path):
    source = tmp_path / "in.wav"
    write_tone(source, seconds=1.0, sample_rate=16_000)
    out = to_phone_audio(source, tmp_path / "filtered.wav", telephone_filter=True)
    samples, rate = load_audio(out)
    assert rate == PHONE_SAMPLE_RATE
    assert np.max(np.abs(samples)) <= 1.0


def test_a_missing_file_says_so(tmp_path):
    with pytest.raises(AudioError, match="no such audio file"):
        load_audio(tmp_path / "nope.wav")


def test_an_unreadable_file_says_what_formats_work(tmp_path):
    bad = tmp_path / "bad.wav"
    bad.write_bytes(b"this is not audio")
    with pytest.raises(AudioError, match="convert other formats to WAV"):
        load_audio(bad)


# --- energy, noise floor and clarity ----------------------------------------


def test_frame_rms_returns_db_per_frame():
    sample_rate = PHONE_SAMPLE_RATE
    loud = 0.5 * np.ones(sample_rate, dtype=np.float32)
    db, frame_seconds = frame_rms(loud, sample_rate)
    assert frame_seconds == pytest.approx(0.02)
    assert db.size == 50  # one second of 20 ms frames
    assert np.all(db > -10)


def test_the_noise_floor_follows_the_call_not_absolute_silence():
    rng = np.random.default_rng(1)
    quiet = (0.001 * rng.standard_normal(PHONE_SAMPLE_RATE)).astype(np.float32)
    db, _ = frame_rms(quiet, PHONE_SAMPLE_RATE)
    floor = noise_floor_db(db)
    assert -80 < floor < -40  # near the hiss, not at -100


def test_clarity_is_measured_above_the_floor():
    sample_rate = PHONE_SAMPLE_RATE
    rng = np.random.default_rng(2)
    quiet = 0.001 * rng.standard_normal(sample_rate)
    loud = 0.4 * np.sin(2 * np.pi * 300 * np.linspace(0, 1, sample_rate))
    samples = np.concatenate([quiet, loud]).astype(np.float32)

    db, frame_seconds = frame_rms(samples, sample_rate)
    floor = noise_floor_db(db)

    over_speech = clarity_db_for_span(db, frame_seconds, floor, 1.2, 1.6)
    over_noise = clarity_db_for_span(db, frame_seconds, floor, 0.2, 0.6)

    assert over_speech > 30  # clearly audible
    assert over_noise < 10  # barely above the line noise
    assert over_speech > over_noise


def test_clarity_is_none_for_an_impossible_span():
    db, frame_seconds = frame_rms(np.ones(8000, dtype=np.float32), PHONE_SAMPLE_RATE)
    assert clarity_db_for_span(db, frame_seconds, -60.0, 5.0, 5.0) is None
    assert clarity_db_for_span(np.array([]), 0.02, -60.0, 0.0, 1.0) is None


def test_clarity_beyond_the_end_of_the_audio_is_none():
    db, frame_seconds = frame_rms(np.ones(8000, dtype=np.float32), PHONE_SAMPLE_RATE)
    assert clarity_db_for_span(db, frame_seconds, -60.0, 99.0, 99.5) is None


# --- silence detection and chunk planning -----------------------------------


def test_pauses_are_found_between_stretches_of_speech(tmp_path):
    path = tmp_path / "reading.wav"
    write_speech_and_pauses(
        path, [(2.0, True), (0.8, False), (2.0, True), (0.6, False), (1.5, True)]
    )
    samples, rate = load_audio(path)
    silences = find_silences(samples.mean(axis=1), rate)

    assert len(silences) >= 2
    first = silences[0]
    assert 1.8 < first[0] < 2.3  # the pause starts where the speech stops
    assert first[1] - first[0] > 0.5


def test_a_short_reading_is_one_chunk():
    assert plan_chunks(20.0, [], max_chunk_seconds=28.0) == [(0.0, 20.0, False, False)]


def test_a_long_reading_is_cut_at_a_pause():
    # A pause at 25-26 seconds, inside the 28-second window.
    plan = plan_chunks(50.0, [(25.0, 26.0)], max_chunk_seconds=28.0)
    assert len(plan) == 2
    assert plan[0] == (0.0, 25.5, False, False)  # cut in the middle of the pause
    assert plan[1][0] == 25.5
    assert plan[1][1] == 50.0
    assert not any(p[2] or p[3] for p in plan)  # no hard cuts


def test_every_chunk_stays_under_the_saaras_limit():
    silences = [(float(s), float(s) + 0.5) for s in range(10, 200, 17)]
    plan = plan_chunks(200.0, silences, max_chunk_seconds=28.0)
    for start, end, _, _ in plan:
        assert end - start <= 28.0 + 1e-6


def test_the_chunks_cover_the_whole_reading_with_no_gaps():
    plan = plan_chunks(100.0, [(30.0, 30.6), (60.0, 60.5)], max_chunk_seconds=28.0)
    assert plan[0][0] == 0.0
    assert plan[-1][1] == 100.0
    for earlier, later in zip(plan, plan[1:]):
        assert earlier[1] == later[0]  # one chunk ends exactly where the next starts


def test_speech_with_no_pause_at_all_is_cut_hard_and_flagged():
    plan = plan_chunks(60.0, [], max_chunk_seconds=28.0)
    assert len(plan) == 3
    assert plan[0][3] is True  # cut off at the end without a pause
    assert plan[1][2] is True  # and cut into at the start
    assert plan[-1][1] == 60.0


def test_splitting_writes_chunks_that_keep_their_offsets(tmp_path):
    path = tmp_path / "long.wav"
    write_speech_and_pauses(
        path,
        [(20.0, True), (1.0, False), (20.0, True), (1.0, False), (10.0, True)],
    )
    chunks = split_for_transcription(path, tmp_path / "chunks", max_chunk_seconds=28.0)

    assert len(chunks) >= 2
    assert chunks[0].offset_seconds == 0.0
    for chunk in chunks:
        assert chunk.duration_seconds <= 28.0 + 0.1
        assert sf.info(chunk.path).samplerate == PHONE_SAMPLE_RATE
    # Offsets run in order and the chunks join up.
    for earlier, later in zip(chunks, chunks[1:]):
        assert later.offset_seconds == pytest.approx(earlier.end_seconds, abs=0.01)


def test_a_short_recording_is_not_split(tmp_path):
    path = tmp_path / "short.wav"
    write_speech_and_pauses(path, [(5.0, True)])
    chunks = split_for_transcription(path, tmp_path / "chunks")
    assert len(chunks) == 1
    assert chunks[0].offset_seconds == 0.0
    assert not chunks[0].hard_cut_start and not chunks[0].hard_cut_end
