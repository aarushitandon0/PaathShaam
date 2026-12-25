"""Phone-quality audio: 8 kHz mono, split at pauses.

Real reading calls arrive as 8 kHz mono telephone audio, so every test
recording is converted to the same thing before anything is measured
(METHODOLOGY.md step 1). Saaras accepts at most 30 seconds per synchronous
request, so longer readings are cut at natural pauses and each piece keeps the
offset it had in the recording.

Only numpy, scipy and soundfile are used, so no ffmpeg install is needed.
soundfile reads WAV, FLAC, OGG, OPUS and MP3; for anything else (M4A, AMR,
WMA) convert to WAV first.
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy.signal import butter, resample_poly, sosfiltfilt

from .models import AudioChunk

#: What a phone line gives us.
PHONE_SAMPLE_RATE = 8_000

#: The analysis frame used for silence detection and word clarity.
_FRAME_SECONDS = 0.02


class AudioError(RuntimeError):
    """Raised when a recording cannot be read or is unusable."""


def load_audio(path: str | Path) -> tuple[np.ndarray, int]:
    """Read any soundfile-supported recording as float32 samples.

    Multi-channel audio is kept as-is here; `to_phone_audio` mixes it down.
    """
    path = Path(path)
    if not path.exists():
        raise AudioError(f"no such audio file: {path}")
    try:
        samples, sample_rate = sf.read(str(path), dtype="float32", always_2d=True)
    except Exception as exc:  # noqa: BLE001 - surface a readable message
        raise AudioError(
            f"could not read {path.name} ({exc}). soundfile handles WAV, FLAC, "
            "OGG, OPUS and MP3; convert other formats to WAV first."
        ) from exc
    if samples.size == 0:
        raise AudioError(f"{path.name} contains no audio")
    return samples, sample_rate


def _telephone_band(samples: np.ndarray, sample_rate: int) -> np.ndarray:
    """Band-pass to 300-3400 Hz, the band a phone line actually carries."""
    nyquist = sample_rate / 2.0
    high = min(3400.0, nyquist * 0.99)
    if high <= 300.0:  # pragma: no cover - only for absurdly low rates
        return samples
    sos = butter(4, [300.0 / nyquist, high / nyquist], btype="bandpass", output="sos")
    return sosfiltfilt(sos, samples).astype(np.float32)


def to_phone_audio(
    source: str | Path,
    destination: str | Path,
    *,
    telephone_filter: bool = False,
) -> Path:
    """Convert a recording to 8 kHz mono 16-bit WAV, like a reading call.

    With `telephone_filter` the 300-3400 Hz band-pass of a real line is applied
    too, which is the harsher test; plain 8 kHz mono is the default.
    """
    samples, sample_rate = load_audio(source)

    mono = samples.mean(axis=1)  # a phone line carries one channel

    if sample_rate != PHONE_SAMPLE_RATE:
        gcd = math.gcd(int(sample_rate), PHONE_SAMPLE_RATE)
        mono = resample_poly(mono, PHONE_SAMPLE_RATE // gcd, sample_rate // gcd)

    if telephone_filter:
        mono = _telephone_band(mono, PHONE_SAMPLE_RATE)

    peak = float(np.max(np.abs(mono))) if mono.size else 0.0
    if peak > 1.0:  # resampling can overshoot slightly
        mono = mono / peak

    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(destination), mono.astype(np.float32), PHONE_SAMPLE_RATE, subtype="PCM_16")
    return destination


def frame_rms(
    samples: np.ndarray, sample_rate: int, frame_seconds: float = _FRAME_SECONDS
) -> tuple[np.ndarray, float]:
    """Root-mean-square energy per short frame, and the frame length in seconds.

    Returns dB values relative to full scale.
    """
    frame = max(1, int(round(sample_rate * frame_seconds)))
    usable = (samples.size // frame) * frame
    if usable == 0:
        return np.array([], dtype=np.float32), frame_seconds
    frames = samples[:usable].reshape(-1, frame)
    rms = np.sqrt(np.mean(np.square(frames, dtype=np.float64), axis=1))
    db = 20.0 * np.log10(np.maximum(rms, 1e-10))
    return db.astype(np.float32), frame / sample_rate


def noise_floor_db(frame_db: np.ndarray) -> float:
    """The call's noise floor: the 10th percentile of frame energy.

    A phone line is never silent, so "quiet" has to be measured against the
    hiss of this particular call rather than against absolute zero.
    """
    if frame_db.size == 0:
        return -100.0
    return float(np.percentile(frame_db, 10))


def clarity_db_for_span(
    frame_db: np.ndarray,
    frame_seconds: float,
    floor_db: float,
    start: float,
    end: float,
) -> float | None:
    """How far a word's audio sits above the call's noise floor, in dB.

    This is the stand-in for the per-word confidence Saaras does not return:
    a word spoken into noise, or barely audible, is one the app should not
    judge.
    """
    if frame_db.size == 0 or end <= start:
        return None
    first = int(start / frame_seconds)
    last = max(first + 1, int(math.ceil(end / frame_seconds)))
    window = frame_db[first : min(last, frame_db.size)]
    if window.size == 0:
        return None
    # The loudest part of the word: a word is audible if any of it is.
    return float(np.max(window) - floor_db)


def find_silences(
    samples: np.ndarray,
    sample_rate: int,
    *,
    min_silence_seconds: float = 0.25,
    silence_db_above_floor: float = 4.0,
) -> list[tuple[float, float]]:
    """Find the pauses in a reading, as (start, end) second pairs.

    Quiet means "close to this call's own noise floor", not absolute silence.
    """
    frame_db, frame_seconds = frame_rms(samples, sample_rate)
    if frame_db.size == 0:
        return []
    threshold = noise_floor_db(frame_db) + silence_db_above_floor
    quiet = frame_db <= threshold

    silences: list[tuple[float, float]] = []
    run_start: int | None = None
    for index, is_quiet in enumerate(quiet):
        if is_quiet and run_start is None:
            run_start = index
        elif not is_quiet and run_start is not None:
            _append_silence(silences, run_start, index, frame_seconds, min_silence_seconds)
            run_start = None
    if run_start is not None:
        _append_silence(
            silences, run_start, quiet.size, frame_seconds, min_silence_seconds
        )
    return silences


def _append_silence(
    silences: list[tuple[float, float]],
    start_frame: int,
    end_frame: int,
    frame_seconds: float,
    min_silence_seconds: float,
) -> None:
    duration = (end_frame - start_frame) * frame_seconds
    if duration >= min_silence_seconds:
        silences.append((start_frame * frame_seconds, end_frame * frame_seconds))


def plan_chunks(
    total_seconds: float,
    silences: list[tuple[float, float]],
    *,
    max_chunk_seconds: float = 28.0,
    min_chunk_seconds: float = 1.0,
) -> list[tuple[float, float, bool, bool]]:
    """Decide where to cut a reading.

    Returns (start, end, cut_into_the_start, cut_off_at_the_end) tuples covering
    the whole recording. Each cut is made in the middle of the last pause that
    still fits inside `max_chunk_seconds`; when a stretch of speech runs longer
    than that with no pause in it at all, it is cut hard and flagged, so the
    words either side of the cut are treated as unclear rather than wrong.
    """
    if total_seconds <= max_chunk_seconds:
        return [(0.0, total_seconds, False, False)]

    midpoints = [(s + e) / 2.0 for s, e in silences]
    chunks: list[tuple[float, float, bool, bool]] = []
    start = 0.0
    hard_start = False

    while total_seconds - start > max_chunk_seconds:
        limit = start + max_chunk_seconds
        candidates = [m for m in midpoints if start + min_chunk_seconds <= m <= limit]
        if candidates:
            cut = max(candidates)
            hard_end = False
        else:
            cut = limit
            hard_end = True
        chunks.append((start, cut, hard_start, hard_end))
        start = cut
        hard_start = hard_end

    chunks.append((start, total_seconds, hard_start, False))
    return chunks


def split_for_transcription(
    phone_wav: str | Path,
    output_dir: str | Path,
    *,
    max_chunk_seconds: float = 28.0,
) -> list[AudioChunk]:
    """Split an 8 kHz mono WAV into chunks Saaras will accept.

    Each chunk is written next to the others and carries the offset it had in
    the recording, so the word timestamps can be put back on one timeline.
    """
    samples, sample_rate = load_audio(phone_wav)
    mono = samples.mean(axis=1)
    total_seconds = mono.size / sample_rate

    silences = find_silences(mono, sample_rate)
    plan = plan_chunks(total_seconds, silences, max_chunk_seconds=max_chunk_seconds)

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    chunks: list[AudioChunk] = []
    for index, (start, end, hard_start, hard_end) in enumerate(plan):
        first = int(round(start * sample_rate))
        last = min(int(round(end * sample_rate)), mono.size)
        piece = mono[first:last]
        if piece.size == 0:
            continue
        path = output_dir / f"chunk_{index:03d}.wav"
        sf.write(str(path), piece.astype(np.float32), sample_rate, subtype="PCM_16")
        chunks.append(
            AudioChunk(
                index=index,
                offset_seconds=start,
                duration_seconds=piece.size / sample_rate,
                path=str(path),
                hard_cut_start=hard_start,
                hard_cut_end=hard_end,
            )
        )
    return chunks


#: A Sarvam Voice Agents recording is one stitched stereo WAV with the caller
#: (the family's phone) on the left channel and the agent on the right. Verified
#: against https://docs.sarvam.ai/voice-agents/monitor/call-recordings (read
#: 25 Dec 2026), where the StitchedAudioCompleted event logs
#: ``channel_layout: {"left": "user", "right": "agent"}``.
CALLER_CHANNEL = 0
AGENT_CHANNEL = 1


def extract_caller_channel(
    source: str | Path,
    destination: str | Path,
    *,
    channel: int = CALLER_CHANNEL,
) -> tuple[Path, int]:
    """Keep only the caller's channel of a call recording.

    The agent's voice is on its own channel, so taking the caller's channel -
    rather than mixing the two down - leaves the child's reading on its own.
    Mixing would put the agent's greeting into the transcript and could have a
    child marked wrong for words the agent said.

    A mono recording is passed through unchanged, because there is nothing to
    separate. The returned channel count lets the caller say so in the report.

    Returns the mono WAV (at the recording's own sample rate; converting to
    8 kHz is `to_phone_audio`'s job) and how many channels the recording had.
    """
    samples, sample_rate = load_audio(source)
    channels = samples.shape[1]

    if channel < channels:
        # A mono recording has only channel 0, which is the caller's by default,
        # so it passes straight through.
        picked = samples[:, channel]
    else:
        raise AudioError(
            f"{Path(source).name} has {channels} channel(s), so there is no "
            f"channel {channel} to take the caller from"
        )

    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    sf.write(
        str(destination), picked.astype(np.float32), sample_rate, subtype="PCM_16"
    )
    return destination, channels
