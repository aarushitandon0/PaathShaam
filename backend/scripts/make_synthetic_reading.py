"""Make one labelled synthetic reading with Bulbul, then score it for real.

    cd backend
    python scripts/make_synthetic_reading.py --budget 2

What it does, in order:

1. Builds the child's version of ``samples/hindi_class3_baag.txt`` from the
   answer key in :mod:`paathshaam.synthetic` - one skipped word, one word
   misread as a similar one, one repeated word, and a hesitation marker - and
   writes the key to ``samples/readings/synthetic_mistakes.json``.
2. **One Bulbul call** reads that version slowly at 8 kHz mono.  The audio is
   then shaped with numpy and scipy (no ffmpeg or sox needed, and none is
   installed here): the pitch is raised a little so it sounds younger, about two
   seconds of silence is spliced into the break before the hard word, and light
   band-limited phone-line noise is mixed in.  The result is
   ``samples/readings/synthetic_child_reading.wav``.
3. **One Saaras run** through the real path - ``paathshaam.scoring.score_reading``,
   so verbatim mode, keyterms, word timestamps, the batch API, Mayura if the
   scripts disagree, the alignment, the unsure rule and words correct per
   minute, with nothing special-cased for this file.
4. Marks the engine against the answer key and prints, for each planted
   mistake, whether it was caught, missed or left unsure.  Nothing is tuned to
   make it pass.

Every call is priced from the published rate card first, counted in the same
ledger ``smoke_sarvam.py`` keeps, refused if it would take this step past
``--budget``, and cached: running the script again reuses the WAV and the saved
score and spends nothing.  There are no retries and no loops.

Prices are the pay-as-you-go rates at
https://docs.sarvam.ai/api-reference-docs/pricing (read 28 Dec 2026), in rupees,
GST excluded; Sarvam's FAQ states one credit is one rupee.
"""

from __future__ import annotations

import argparse
import base64
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np  # noqa: E402
import soundfile as sf  # noqa: E402
from scipy.signal import butter, resample_poly, sosfiltfilt  # noqa: E402

from paathshaam.audio import PHONE_SAMPLE_RATE, frame_rms, noise_floor_db  # noqa: E402
from paathshaam.config import MissingAPIKey, ScoringConfig  # noqa: E402
from paathshaam.sarvam_client import (  # noqa: E402
    SarvamCallFailed,
    build_client,
    describe_api_error,
)
from paathshaam.synthetic import (  # noqa: E402
    OUTCOMES,
    PAUSE_SECONDS,
    PLANTED,
    SYNTHETIC_CHECK,
    SYNTHETIC_DIR,
    SYNTHETIC_LANGUAGE,
    SYNTHETIC_MISTAKES,
    SYNTHETIC_PASSAGE,
    SYNTHETIC_REPORT,
    SYNTHETIC_TEXT,
    SYNTHETIC_WAV,
    build_child_version,
    mark_report,
    tally,
)

from scripts.smoke_sarvam import (  # noqa: E402
    RATES,
    OverBudget,
    record_spend,
    read_ledger,
)

# ---------------------------------------------------------------------------
# Bulbul's side of it.
# ---------------------------------------------------------------------------

#: The voice.  The v4 catalog's persona IDs are ``name_language_style``, and
#: the Hindi catalog's only child-facing style is ``kids``
#: (https://docs.sarvam.ai/api/api-guides-tutorials/text-to-speech/voices, read
#: 28 Dec 2026).  **The docs publish no age for any persona**, and a "kids"
#: style is a voice for speaking *to* children as much as one that sounds like a
#: child, so this is the closest the catalog gets rather than a documented
#: child's voice - which is exactly why the pitch is raised afterwards.
SPEAKER = "chhavi_hi_kids"
TTS_MODEL = "bulbul:v4-flash"

#: Bulbul's own pace, before the pitch shift shortens everything by 1/PITCH.
#: 0.8 is the docs' "relaxed, measured" band, and 0.8 x 1.12 lands near 0.9,
#: which is a Class 3 child reading aloud rather than an adult at full speed.
PACE = 0.8

#: How much the pitch is raised.  Resampling shortens the audio by the same
#: factor, which is why Bulbul is asked to read slowly in the first place.
PITCH = 1.12

#: Light phone-line noise: band-limited hiss this many dB below the speech.
NOISE_SNR_DB = 26.0

#: The band a phone line carries, which the noise is limited to so it sounds
#: like a line rather than like tape hiss.
NOISE_BAND_HZ = (300.0, 3400.0)


def _ledger_step_total(step: str) -> float:
    """Credits this step has already spent, by its ledger prefix."""
    return round(
        sum(
            float(entry["credits"])
            for entry in read_ledger().get("entries", [])
            if str(entry.get("product", "")).startswith(step)
        ),
        4,
    )


def guard_step(estimate: float, budget: float, step: str, what: str) -> None:
    """Refuse a call that would take *this step* past its own budget."""
    spent = _ledger_step_total(step)
    if spent + estimate > budget + 1e-9:
        raise OverBudget(
            f"{what} would cost about {estimate:.3f} credits and this step has "
            f"already spent {spent:.3f} of its {budget:.2f}-credit budget. "
            "Nothing was called."
        )


def speak_child_version(
    text: str, wav_path: Path, *, budget: float, step: str, timeout: float = 90.0
) -> dict[str, Any]:
    """One Bulbul call: the corrupted passage, read slowly at 8 kHz mono.

    Cached on the WAV itself - if the file is already there, nothing is called.
    """
    estimate = len(text) / 1000.0 * RATES["tts_v4_flash_per_1000_chars"]
    if wav_path.exists():
        print(f"[cache] bulbul: reusing {wav_path} - no call made, 0 credits")
        return {"cached": True, "estimated_credits": 0.0, "characters": len(text)}

    print(
        f"[cost ] bulbul: {len(text)} characters, about {estimate:.3f} credits "
        f"(Rs {estimate:.3f})"
    )
    guard_step(estimate, budget, step, "the Bulbul call")

    client = build_client(timeout_seconds=timeout)
    try:
        response = client.text_to_speech.convert(
            text=text,
            language_code=SYNTHETIC_LANGUAGE,
            model=TTS_MODEL,
            speaker=SPEAKER,
            pace=PACE,
            speech_sample_rate=PHONE_SAMPLE_RATE,
            output_audio_codec="wav",
            enable_preprocessing=True,
        )
    except Exception as exc:  # noqa: BLE001 - re-raised with no key in it
        raise SarvamCallFailed(
            f"Bulbul refused the child's version: {describe_api_error(exc)}"
        ) from exc

    audios = list(getattr(response, "audios", None) or [])
    if not audios:
        raise SarvamCallFailed("Bulbul returned no audio")

    wav_path.parent.mkdir(parents=True, exist_ok=True)
    wav_path.write_bytes(base64.b64decode("".join(audios)))
    total = record_spend(
        f"{step}_bulbul", f"{len(text)} chars at {PHONE_SAMPLE_RATE} Hz", estimate
    )
    print(f"[spent] bulbul: {estimate:.3f} credits (ledger total {total:.3f})")
    return {
        "cached": False,
        "estimated_credits": round(estimate, 4),
        "characters": len(text),
        "speaker": SPEAKER,
        "model": TTS_MODEL,
        "request_id": getattr(response, "request_id", None),
    }


# ---------------------------------------------------------------------------
# Making it sound like a child on a phone line.
# ---------------------------------------------------------------------------


def raise_pitch(samples: np.ndarray, factor: float = PITCH) -> np.ndarray:
    """Raise the pitch by resampling, which also shortens the audio by ``factor``.

    This is the one-line pitch shift a phone-quality test needs: playing 8 kHz
    audio that has been resampled down by 1/factor at 8 kHz again raises every
    formant by ``factor``.  It is not a vocoder, so the reading gets faster too,
    which is why Bulbul was asked to read at ``PACE`` in the first place.
    """
    up, down = 100, int(round(100 * factor))
    return resample_poly(samples, up, down).astype(np.float32)


def find_pause_point(
    samples: np.ndarray,
    sample_rate: int,
    want_fraction: float,
    *,
    min_gap_seconds: float = 0.06,
    search_from: float = 0.5,
) -> tuple[float, list[tuple[float, float]]]:
    """Find the silence Bulbul left at the comma, as a time in seconds.

    Every silent run longer than ``min_gap_seconds`` in the back half of the
    reading is a candidate, and the one whose middle is nearest
    ``want_fraction`` of the way through is chosen - which is where the comma
    sits in the text.  Returns the chosen time and every candidate, so the run
    can be checked by eye rather than trusted.
    """
    frame_db, frame_seconds = frame_rms(samples, sample_rate)
    floor = noise_floor_db(frame_db)
    quiet = frame_db < floor + 6.0

    gaps: list[tuple[float, float]] = []
    start: int | None = None
    for index, is_quiet in enumerate(quiet):
        if is_quiet and start is None:
            start = index
        elif not is_quiet and start is not None:
            gaps.append((start * frame_seconds, index * frame_seconds))
            start = None
    if start is not None:
        gaps.append((start * frame_seconds, len(quiet) * frame_seconds))

    duration = len(samples) / sample_rate
    gaps = [
        (a, b)
        for a, b in gaps
        if b - a >= min_gap_seconds and a > duration * search_from and b < duration
    ]
    if not gaps:
        raise SarvamCallFailed(
            "no pause was found in the back half of the reading to splice the "
            "hesitation into"
        )

    want = duration * want_fraction
    chosen = min(gaps, key=lambda g: abs((g[0] + g[1]) / 2.0 - want))
    return (chosen[0] + chosen[1]) / 2.0, gaps


def splice_pause(
    samples: np.ndarray, sample_rate: int, at_seconds: float, seconds: float
) -> np.ndarray:
    """Insert ``seconds`` of room tone at ``at_seconds``.

    The inserted stretch is not digital silence: it is a copy of the quietest
    part of the recording, so the hesitation sounds like a line staying open
    rather than like the audio being cut.
    """
    index = int(round(at_seconds * sample_rate))
    length = int(round(seconds * sample_rate))
    window = max(1, int(0.02 * sample_rate))
    quietest = min(
        range(0, max(1, len(samples) - window), window),
        key=lambda i: float(np.abs(samples[i : i + window]).mean()),
    )
    tone = np.tile(samples[quietest : quietest + window], length // window + 1)[:length]
    return np.concatenate([samples[:index], tone.astype(np.float32), samples[index:]])


def add_line_noise(
    samples: np.ndarray,
    sample_rate: int,
    *,
    snr_db: float = NOISE_SNR_DB,
    seed: int = 32,
) -> np.ndarray:
    """Mix in light hiss, band-limited to what a phone line carries.

    Seeded, so the same reading is produced every run and the measured scores
    do not move between takes.
    """
    speech = float(np.sqrt(np.mean(np.square(samples))))
    if speech <= 0:
        return samples
    rng = np.random.default_rng(seed)
    noise = rng.standard_normal(len(samples)).astype(np.float32)
    nyquist = sample_rate / 2.0
    sos = butter(
        4,
        [NOISE_BAND_HZ[0] / nyquist, min(NOISE_BAND_HZ[1], nyquist * 0.99) / nyquist],
        btype="bandpass",
        output="sos",
    )
    noise = sosfiltfilt(sos, noise).astype(np.float32)
    noise *= (speech / (10.0 ** (snr_db / 20.0))) / float(
        np.sqrt(np.mean(np.square(noise)))
    )
    return np.clip(samples + noise, -1.0, 1.0).astype(np.float32)


def shape_like_a_child(
    raw_wav: Path, out_wav: Path, pause_fraction: float
) -> dict[str, Any]:
    """Pitch up, splice the hesitation in, add line noise, save 8 kHz mono."""
    samples, sample_rate = sf.read(str(raw_wav), dtype="float32", always_2d=True)
    mono = samples.mean(axis=1)

    shifted = raise_pitch(mono)
    at, gaps = find_pause_point(shifted, sample_rate, pause_fraction)
    paused = splice_pause(shifted, sample_rate, at, PAUSE_SECONDS)
    noisy = add_line_noise(paused, sample_rate)

    out_wav.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(out_wav), noisy, sample_rate, subtype="PCM_16")

    return {
        "sample_rate": sample_rate,
        "seconds_from_bulbul": round(len(mono) / sample_rate, 2),
        "seconds_after_pitch": round(len(shifted) / sample_rate, 2),
        "seconds_final": round(len(noisy) / sample_rate, 2),
        "pitch_factor": PITCH,
        "pause_spliced_at_seconds": round(at, 2),
        "pause_seconds": PAUSE_SECONDS,
        "noise_snr_db": NOISE_SNR_DB,
        "candidate_pauses": [[round(a, 2), round(b, 2)] for a, b in gaps],
    }


# ---------------------------------------------------------------------------
# Scoring it through the real path.
# ---------------------------------------------------------------------------


def score_it(
    wav: Path, config: ScoringConfig, *, budget: float, step: str
) -> dict[str, Any]:
    """Score the synthetic reading with the real engine, once, and cache it."""
    if SYNTHETIC_REPORT.exists():
        print(f"[cache] saaras: reusing {SYNTHETIC_REPORT} - no call made, 0 credits")
        return json.loads(SYNTHETIC_REPORT.read_text(encoding="utf-8"))

    seconds = sf.info(str(wav)).duration
    estimate = seconds / 60.0 * RATES["stt_per_minute"]
    print(
        f"[cost ] saaras: {seconds:.1f}s of audio, about {estimate:.3f} credits "
        f"(Rs {estimate:.3f})"
    )
    guard_step(estimate, budget, step, "the Saaras run")

    from paathshaam.scoring import score_reading

    report = score_reading(wav, SYNTHETIC_PASSAGE, SYNTHETIC_LANGUAGE, config)
    total = record_spend(f"{step}_saaras", f"{seconds:.1f}s at 8000 Hz", estimate)
    print(f"[spent] saaras: {estimate:.3f} credits (ledger total {total:.3f})")

    payload = report.to_dict()
    payload["notes"] = [
        "SYNTHETIC TEST READING: this is Bulbul reading a deliberately corrupted "
        "copy of the page, pitch-raised and mixed with phone-line noise. It is "
        "not a child, and it is never shown as a real reading.",
        *payload["notes"],
    ]
    SYNTHETIC_REPORT.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return payload


# ---------------------------------------------------------------------------
# The run.
# ---------------------------------------------------------------------------


def print_marking(verdicts: list[Any]) -> None:
    """The table the owner asked for: caught, missed or unsure, per mistake."""
    width = max(len(v.mistake.kind) for v in verdicts)
    print()
    print("Planted mistake vs what the engine said")
    print("-" * 72)
    for verdict in verdicts:
        print(
            f"  {verdict.mistake.kind:<{width}}  {verdict.mistake.word:<10} "
            f"{verdict.outcome.upper():<7} {verdict.engine_said}"
        )
    counts = tally(verdicts)
    print("-" * 72)
    print(
        "  caught {caught}   unsure {unsure}   missed {missed}   "
        "of {total} planted".format(**counts)
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--budget",
        type=float,
        default=2.0,
        help="credits this step may spend in total (default: 2)",
    )
    parser.add_argument(
        "--step",
        default="synthetic",
        help="ledger prefix this step's spend is counted under",
    )
    parser.add_argument(
        "--keep-raw",
        action="store_true",
        help="keep Bulbul's unshaped audio beside the finished reading",
    )
    args = parser.parse_args(argv)

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):  # pragma: no cover
        pass

    config = ScoringConfig.from_env()
    passage_text = SYNTHETIC_PASSAGE.read_text(encoding="utf-8")
    child = build_child_version(passage_text)

    SYNTHETIC_DIR.mkdir(parents=True, exist_ok=True)
    SYNTHETIC_MISTAKES.write_text(
        json.dumps(child.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    SYNTHETIC_TEXT.write_text(child.text + "\n", encoding="utf-8")
    print(f"answer key written to {SYNTHETIC_MISTAKES}")
    for mistake in PLANTED:
        print(f"  {mistake.kind:<10} {mistake.word:<10} {mistake.detail}")
    print()

    raw_wav = SYNTHETIC_DIR / "synthetic_bulbul_raw.wav"
    shaping: dict[str, Any] = {}
    try:
        spoken = speak_child_version(
            child.text, raw_wav, budget=args.budget, step=args.step
        )
        if not SYNTHETIC_WAV.exists() or not spoken.get("cached"):
            shaping = shape_like_a_child(raw_wav, SYNTHETIC_WAV, child.pause_fraction)
            print(f"audio written to {SYNTHETIC_WAV}")
            for key, value in shaping.items():
                if key != "candidate_pauses":
                    print(f"  {key}: {value}")
        else:
            print(f"[cache] audio: reusing {SYNTHETIC_WAV}")
        report = score_it(SYNTHETIC_WAV, config, budget=args.budget, step=args.step)
    except (SarvamCallFailed, MissingAPIKey, OverBudget) as exc:
        print(f"FAILED: {exc}")
        return 1
    finally:
        if raw_wav.exists() and not args.keep_raw:
            raw_wav.unlink()

    verdicts = mark_report(report, passage_text)
    print_marking(verdicts)

    counts = report["counts"]
    wcpm = "not measurable" if report["wcpm"] is None else f"{report['wcpm']:.0f}"
    print()
    print(
        f"  engine: correct {counts['correct']}  wrong {counts['wrong']}  "
        f"skipped {counts['skipped']}  unsure {counts['unsure']}  "
        f"of {counts['total']}"
    )
    print(f"  words correct per minute: {wcpm}")
    if report.get("extra_words"):
        print(f"  said but not on the page: {', '.join(report['extra_words'])}")

    SYNTHETIC_CHECK.write_text(
        json.dumps(
            {
                "what_this_is": (
                    "How the scoring engine did on a synthetic test reading "
                    "with four mistakes planted in it in advance. Bulbul voice, "
                    "not a child."
                ),
                "speaker": SPEAKER,
                "model": TTS_MODEL,
                "audio": shaping,
                "outcomes": {o: tally(verdicts)[o] for o in OUTCOMES},
                "mistakes": [v.to_dict() for v in verdicts],
                "engine_counts": counts,
                "wcpm": report["wcpm"],
                "extra_words": report.get("extra_words", []),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"\nmarking written to {SYNTHETIC_CHECK}")
    print(f"this step has spent {_ledger_step_total(args.step):.3f} credits")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
