"""The Saaras Batch API: one job for a whole reading, in verbatim mode.

This is the default route for any reading longer than 30 seconds, which is every
real reading of a textbook page.

Verified against https://docs.sarvam.ai/api/api-guides-tutorials/speech-to-text/batch-api
and .../speech-to-text/how-to/word-level-timestamps (read 25 Dec 2026). What the
docs say, and what this module therefore does:

* The job flow is ``client.speech_to_text_job.create_job(...)`` ->
  ``job.upload_files(file_paths=[...])`` -> ``job.start()`` ->
  ``job.wait_until_complete(poll_interval=..., timeout=...)`` ->
  ``job.get_file_results()`` -> ``job.download_outputs(output_dir=...)``.
  ``wait_until_complete`` defaults to a 5-second poll and a 600-second timeout
  and raises ``TimeoutError``; both are passed explicitly here.
* ``create_job`` takes ``model``, ``mode``, ``language_code``, ``keyterms`` and
  ``timestamp_granularity`` as flat keyword arguments. ``mode="verbatim"`` is
  supported in batch, so a child's mistakes are kept rather than corrected away.
* ``timestamp_granularity="word"`` is ``saaras:v4`` only and is **not** allowed
  with ``mode="translate"``; for batch that is validated at job creation,
  before the upload. It is allowed with verbatim, which is what we use.
* One file holds **up to two hours** of audio and a job up to 20 files, so a
  whole reading goes in one piece. Word times come back "on the full file's
  timeline", so unlike the synchronous route there are no chunk offsets to add
  back and no cut words to forgive.
* Each output file is downloaded as JSON named after
  ``job_details[].outputs[].file_name`` (``0.json`` for the first input) and
  carries ``transcript``, ``words`` (``{text, start, end}``) and
  ``language_code``. A word Saaras could not time has ``start`` and ``end`` as
  ``null``, and the text is still returned.
* Batch output always has a ``timestamps`` key, which is ``null`` unless the
  legacy ``with_timestamps`` is also set. The docs say to read ``words``, not
  ``timestamps``, which is what ``spoken_words_from_batch_output`` does.
* Latency is "minutes, depending on queue and duration" - no turnaround figure
  is published - so the timeout is a config value rather than a guess in code.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .config import ScoringConfig
from .models import SpokenWord
from .sarvam_client import SarvamCallFailed, build_client, describe_api_error
from .transcribe import MAX_KEYTERMS

#: Saaras returns word times in seconds on the file's own timeline.
TIMESTAMP_GRANULARITY_WORD = "word"


def spoken_words_from_batch_output(payload: dict[str, Any]) -> list[SpokenWord]:
    """Turn one downloaded batch output JSON into the words the child said.

    Pure, so it is unit-tested against the documented response shape with no
    API key. Works on the synchronous response shape too, since both carry the
    same ``words`` list.

    A word with no timing is kept with ``start`` and ``end`` as ``None``; the
    scorer treats an untimed word as unclear and so never marks it wrong.
    """
    words = payload.get("words")
    if words:
        spoken: list[SpokenWord] = []
        for word in words:
            text = str(word.get("text") or "").strip()
            if not text:
                continue
            start = word.get("start")
            end = word.get("end")
            spoken.append(
                SpokenWord(
                    text=text,
                    start=None if start is None else float(start),
                    end=None if end is None else float(end),
                    chunk_index=0,
                )
            )
        if spoken:
            return spoken

    # No word list at all: keep the transcript so the reading is still scored,
    # without timings and therefore without a words-per-minute figure.
    transcript = str(payload.get("transcript") or "").strip()
    return [
        SpokenWord(text=word, start=None, end=None)
        for word in transcript.split()
        if word
    ]


def _read_output_json(output_dir: Path) -> dict[str, Any]:
    """Read the single output file a one-file job downloads.

    The file is named after the job's ``outputs[].file_name`` (``0.json`` for
    the first input), so the directory is searched rather than the name guessed.
    """
    candidates = sorted(output_dir.glob("*.json"))
    if not candidates:
        raise SarvamCallFailed(
            f"the Saaras batch job reported success but no JSON output was "
            f"downloaded to {output_dir}"
        )
    try:
        return json.loads(candidates[0].read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SarvamCallFailed(
            f"could not read the Saaras batch output {candidates[0].name}: {exc}"
        ) from exc


def transcribe_whole_reading(
    phone_wav: str | Path,
    language_code: str,
    keyterms: list[str],
    config: ScoringConfig,
    output_dir: str | Path,
    *,
    client: Any | None = None,
) -> tuple[list[SpokenWord], list[str]]:
    """Transcribe a whole reading in one Saaras batch job.

    `phone_wav` is the child's channel, already converted to 8 kHz mono.
    `output_dir` is where the job's JSON lands; the caller owns it and is
    expected to delete it, as a child's audio and transcript are not kept.

    Returns the words in time order plus any notes for the teacher's report.
    Raises `SarvamCallFailed` on anything the caller should fall back from.
    """
    client = client or build_client()
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    notes: list[str] = []

    kwargs: dict[str, Any] = {
        "model": config.stt_model,
        "mode": "verbatim",
        "language_code": language_code,
        "timestamp_granularity": TIMESTAMP_GRANULARITY_WORD,
    }
    # keyterms and word timestamps are saaras:v4 only; the batch endpoint
    # rejects them on an older model at job creation.
    if keyterms and config.stt_model == "saaras:v4":
        kwargs["keyterms"] = keyterms[:MAX_KEYTERMS]

    try:
        job = client.speech_to_text_job.create_job(**kwargs)
        job.upload_files(file_paths=[str(phone_wav)])
        job.start()
        job.wait_until_complete(
            poll_interval=int(config.batch_poll_seconds),
            timeout=int(config.batch_timeout_seconds),
        )
    except TimeoutError as exc:
        raise SarvamCallFailed(
            f"the Saaras batch job did not finish within "
            f"{config.batch_timeout_seconds:.0f}s "
            "(raise PAATHSHAAM_BATCH_TIMEOUT_SECONDS, or set "
            "PAATHSHAAM_USE_BATCH=0 to split the reading into synchronous "
            f"requests instead): {exc}"
        ) from exc
    except Exception as exc:  # noqa: BLE001 - re-raised with a safe message
        raise SarvamCallFailed(
            f"the Saaras batch job failed: {describe_api_error(exc)}"
        ) from exc

    try:
        results = job.get_file_results()
        failed = list(results.get("failed") or [])
        if failed or not results.get("successful"):
            reason = failed[0].get("error_message", "no reason given") if failed else (
                "no file succeeded"
            )
            raise SarvamCallFailed(f"Saaras could not transcribe the reading: {reason}")
        job.download_outputs(output_dir=str(output_dir))
    except SarvamCallFailed:
        raise
    except Exception as exc:  # noqa: BLE001
        raise SarvamCallFailed(
            f"could not collect the Saaras batch result: {describe_api_error(exc)}"
        ) from exc

    payload = _read_output_json(output_dir)
    spoken = spoken_words_from_batch_output(payload)
    if not spoken:
        notes.append("Saaras returned no words for this reading")
    untimed = sum(1 for w in spoken if w.start is None)
    if untimed:
        notes.append(
            f"{untimed} of {len(spoken)} words came back without a timestamp; "
            "those are unsure, never wrong"
        )
    notes.append(
        f"transcribed as one Saaras batch job in verbatim mode "
        f"({len(spoken)} words, one unbroken timeline)"
    )
    return spoken, notes
