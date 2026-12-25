"""Keeping only the caller's channel of a call recording. No API key needed.

A Sarvam Voice Agents recording is one stitched stereo WAV with the caller on
the left channel and the agent on the right. These tests build such a recording
out of two different tones, so "the agent's voice did not end up in the
transcript" is something a test can actually check.
"""

from __future__ import annotations

import numpy as np
import pytest
import soundfile as sf

from paathshaam.audio import (
    AGENT_CHANNEL,
    CALLER_CHANNEL,
    PHONE_SAMPLE_RATE,
    AudioError,
    extract_caller_channel,
    load_audio,
    to_phone_audio,
)

#: Two tones far enough apart that one can be told from the other in a spectrum.
CALLER_HZ = 300.0
AGENT_HZ = 900.0


def write_two_channel_call(
    path,
    seconds: float = 2.0,
    sample_rate: int = 11_025,
    *,
    caller_level: float = 0.4,
    agent_level: float = 0.4,
) -> None:
    """A stereo call recording: the child on the left, the agent on the right.

    11.025 kHz because that is the rate Voice Agents keeps telephony audio at.
    """
    t = np.linspace(0, seconds, int(seconds * sample_rate), endpoint=False)
    caller = caller_level * np.sin(2 * np.pi * CALLER_HZ * t)
    agent = agent_level * np.sin(2 * np.pi * AGENT_HZ * t)
    sf.write(
        str(path),
        np.column_stack([caller, agent]).astype(np.float32),
        sample_rate,
        subtype="PCM_16",
    )


def dominant_hz(samples: np.ndarray, sample_rate: int) -> float:
    """The loudest frequency in a signal, for telling the two tones apart."""
    spectrum = np.abs(np.fft.rfft(samples))
    return float(np.fft.rfftfreq(samples.size, 1.0 / sample_rate)[spectrum.argmax()])


def test_the_caller_channel_is_the_left_one(tmp_path):
    call = tmp_path / "call_stereo.wav"
    write_two_channel_call(call)

    caller_wav, channels = extract_caller_channel(call, tmp_path / "caller.wav")

    assert channels == 2
    samples, sample_rate = load_audio(caller_wav)
    assert samples.shape[1] == 1
    assert dominant_hz(samples[:, 0], sample_rate) == pytest.approx(CALLER_HZ, abs=5)


def test_the_agent_is_left_out_rather_than_mixed_in(tmp_path):
    """Mixing the channels would put the agent's greeting into the transcript."""
    call = tmp_path / "call_stereo.wav"
    write_two_channel_call(call)

    caller_wav, _ = extract_caller_channel(call, tmp_path / "caller.wav")
    mixed = tmp_path / "mixed.wav"
    to_phone_audio(call, mixed)  # what mixing down would have given us

    caller_samples, rate = load_audio(caller_wav)
    mixed_samples, mixed_rate = load_audio(mixed)

    # The caller's channel has one tone in it; the mix has both.
    caller_spectrum = np.abs(np.fft.rfft(caller_samples[:, 0]))
    caller_freqs = np.fft.rfftfreq(caller_samples.shape[0], 1.0 / rate)
    agent_in_caller = caller_spectrum[np.argmin(np.abs(caller_freqs - AGENT_HZ))]
    caller_in_caller = caller_spectrum[np.argmin(np.abs(caller_freqs - CALLER_HZ))]
    assert agent_in_caller < caller_in_caller / 100

    mixed_spectrum = np.abs(np.fft.rfft(mixed_samples[:, 0]))
    mixed_freqs = np.fft.rfftfreq(mixed_samples.shape[0], 1.0 / mixed_rate)
    agent_in_mix = mixed_spectrum[np.argmin(np.abs(mixed_freqs - AGENT_HZ))]
    assert agent_in_mix > agent_in_caller * 10


def test_the_agent_channel_can_be_taken_too_for_checking_a_call(tmp_path):
    call = tmp_path / "call_stereo.wav"
    write_two_channel_call(call)

    agent_wav, _ = extract_caller_channel(
        call, tmp_path / "agent.wav", channel=AGENT_CHANNEL
    )

    samples, sample_rate = load_audio(agent_wav)
    assert dominant_hz(samples[:, 0], sample_rate) == pytest.approx(AGENT_HZ, abs=5)


def test_a_quiet_caller_channel_is_kept_rather_than_boosted_from_the_agent(tmp_path):
    """A shy child must not be rescued by the agent's louder channel."""
    call = tmp_path / "call_stereo.wav"
    write_two_channel_call(call, caller_level=0.05, agent_level=0.6)

    caller_wav, _ = extract_caller_channel(call, tmp_path / "caller.wav")

    samples, _ = load_audio(caller_wav)
    assert float(np.max(np.abs(samples))) < 0.1


def test_the_length_and_rate_of_the_recording_are_untouched(tmp_path):
    call = tmp_path / "call_stereo.wav"
    write_two_channel_call(call, seconds=3.0, sample_rate=11_025)

    caller_wav, _ = extract_caller_channel(call, tmp_path / "caller.wav")

    samples, sample_rate = load_audio(caller_wav)
    # Converting to 8 kHz is to_phone_audio's job, not this one's.
    assert sample_rate == 11_025
    assert samples.shape[0] == pytest.approx(3.0 * 11_025, rel=0.01)


def test_a_mono_recording_passes_straight_through(tmp_path):
    """Some providers may hand back one channel; that is a note, not a crash."""
    mono = tmp_path / "call_mono.wav"
    t = np.linspace(0, 1.0, 11_025, endpoint=False)
    sf.write(
        str(mono),
        (0.4 * np.sin(2 * np.pi * CALLER_HZ * t)).astype(np.float32),
        11_025,
        subtype="PCM_16",
    )

    caller_wav, channels = extract_caller_channel(mono, tmp_path / "caller.wav")

    assert channels == 1
    samples, sample_rate = load_audio(caller_wav)
    assert dominant_hz(samples[:, 0], sample_rate) == pytest.approx(CALLER_HZ, abs=5)


def test_asking_for_a_channel_that_is_not_there_says_so(tmp_path):
    mono = tmp_path / "call_mono.wav"
    t = np.linspace(0, 0.5, 5_512, endpoint=False)
    sf.write(str(mono), (0.4 * np.sin(t)).astype(np.float32), 11_025, subtype="PCM_16")

    with pytest.raises(AudioError, match="channel 1"):
        extract_caller_channel(mono, tmp_path / "x.wav", channel=1)


def test_a_missing_recording_says_so(tmp_path):
    with pytest.raises(AudioError, match="no such audio file"):
        extract_caller_channel(tmp_path / "nope.wav", tmp_path / "x.wav")


def test_the_caller_channel_feeds_the_normal_phone_conversion(tmp_path):
    """The split is a first step, not a replacement for the 8 kHz conversion."""
    call = tmp_path / "call_stereo.wav"
    write_two_channel_call(call, seconds=2.0)

    caller_wav, _ = extract_caller_channel(call, tmp_path / "caller.wav")
    phone = to_phone_audio(caller_wav, tmp_path / "phone.wav")

    samples, sample_rate = load_audio(phone)
    assert sample_rate == PHONE_SAMPLE_RATE
    assert samples.shape[1] == 1
    assert dominant_hz(samples[:, 0], sample_rate) == pytest.approx(CALLER_HZ, abs=5)


def test_the_caller_channel_is_channel_zero():
    """Documented layout: {"left": "user", "right": "agent"}."""
    assert CALLER_CHANNEL == 0
    assert AGENT_CHANNEL == 1
