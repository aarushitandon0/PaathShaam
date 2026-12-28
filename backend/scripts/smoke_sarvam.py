"""One cheap, cached, budget-counted call per Sarvam product.

Why this exists: before the demo is rebuilt from a real reading, we need to
know which Sarvam products actually answer this key, using the shortest input
that proves each one works, and spending as little as possible.

Rules this script enforces so a smoke test can never cost twice:

* **Every response is cached** under ``out/sarvam_cache/`` and reused. Calling
  the same product again is a no-op unless ``--force`` is given.
* **Every call is priced first** from the published rate card (see ``RATES``)
  and added to a running ledger in ``out/sarvam_cache/spend.json``. A call that
  would take the total past ``--budget`` credits is refused, not made.
* **No retries and no loops.** One call per product per run; on failure the
  error is printed with no key in it and that product stops.

Prices are the pay-as-you-go rates published at
https://docs.sarvam.ai/api-reference-docs/pricing (read 28 Dec 2026), in
rupees, GST excluded. Sarvam's own FAQ states one credit is one rupee, so the
rupee figures below are credits.

Usage::

    cd backend
    python scripts/smoke_sarvam.py bulbul      # say the teacher's sentence
    python scripts/smoke_sarvam.py saaras      # write it back down
    python scripts/smoke_sarvam.py chat        # class + page + time out of it
    python scripts/smoke_sarvam.py mayura      # one word into one script
    python scripts/smoke_sarvam.py docai --pdf ../textbooks/x.pdf --page 32
    python scripts/smoke_sarvam.py ledger      # what has been spent so far
"""

from __future__ import annotations

import argparse
import base64
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from paathshaam.config import MissingAPIKey, ScoringConfig  # noqa: E402
from paathshaam.sarvam_client import (  # noqa: E402
    SarvamCallFailed,
    build_client,
    describe_api_error,
)

#: Where responses and the spend ledger are kept. ``out/`` is in .gitignore.
CACHE_DIR = Path(__file__).resolve().parents[2] / "out" / "sarvam_cache"
LEDGER_PATH = CACHE_DIR / "spend.json"

#: Pay-as-you-go rates, in rupees == credits.
RATES = {
    "stt_per_minute": 0.49,
    "tts_v4_flash_per_1000_chars": 2.00,
    "transliteration_per_1000_chars": 2.00,
    "doc_ai_parse_per_page": 0.50,
    "doc_ai_extract_basic_per_page": 1.00,
    "chat_105b_input_per_1m_tokens": 10.0,
    "chat_105b_output_per_1m_tokens": 25.0,
    "voice_agent_per_60s_pulse": 3.50,
    "sarvam_telephony_per_30s_pulse": 0.20,
}

#: The sentence the teacher says. Short on purpose: it is the Bulbul test, the
#: Saaras test and the Sarvam 105B test all at once.
TEACHER_SENTENCE = "कक्षा तीन बी, हिंदी, पेज बत्तीस, शाम सात बजे"

#: One English word to put into Devanagari: the shortest honest Mayura test.
MAYURA_WORD = "baag"


# ---------------------------------------------------------------------------
# The ledger
# ---------------------------------------------------------------------------


def read_ledger() -> dict[str, Any]:
    """The spend ledger, or an empty one."""
    if LEDGER_PATH.exists():
        return json.loads(LEDGER_PATH.read_text(encoding="utf-8"))
    return {"entries": [], "total_credits": 0.0}


def total_spent() -> float:
    """Credits spent on real calls so far, as this script has recorded them."""
    return float(read_ledger().get("total_credits", 0.0))


def record_spend(product: str, detail: str, credits: float) -> float:
    """Add one call to the ledger and return the new total."""
    ledger = read_ledger()
    ledger["entries"].append(
        {
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "product": product,
            "detail": detail,
            "credits": round(credits, 4),
        }
    )
    ledger["total_credits"] = round(
        sum(float(e["credits"]) for e in ledger["entries"]), 4
    )
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    LEDGER_PATH.write_text(json.dumps(ledger, indent=2), encoding="utf-8")
    return float(ledger["total_credits"])


class OverBudget(RuntimeError):
    """A call was refused because it would take the total past the budget."""


def guard_budget(estimate: float, budget: float, product: str) -> None:
    """Refuse a call whose cost would push the running total past ``budget``."""
    already = total_spent()
    if already + estimate > budget + 1e-9:
        raise OverBudget(
            f"{product} would cost about {estimate:.3f} credits and "
            f"{already:.3f} are already spent, which is past the "
            f"{budget:.2f}-credit budget. Nothing was called."
        )


# ---------------------------------------------------------------------------
# The cache
# ---------------------------------------------------------------------------


def cache_path(name: str) -> Path:
    return CACHE_DIR / f"{name}.json"


def cached(name: str) -> dict[str, Any] | None:
    path = cache_path(name)
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return None


def save_cache(name: str, payload: dict[str, Any]) -> Path:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path = cache_path(name)
    path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return path


def run_once(
    name: str,
    *,
    estimate: float,
    budget: float,
    force: bool,
    call: Callable[[], dict[str, Any]],
) -> dict[str, Any]:
    """Call ``call`` at most once ever, inside the budget, caching the result."""
    hit = cached(name)
    if hit is not None and not force:
        print(f"[cache] {name}: reusing {cache_path(name)} - no call made, 0 credits")
        return hit

    print(f"[cost ] {name}: about {estimate:.3f} credits (₹{estimate:.3f})")
    guard_budget(estimate, budget, name)
    result = call()
    new_total = record_spend(name, result.get("_detail", ""), estimate)
    result["_estimated_credits"] = round(estimate, 4)
    save_cache(name, result)
    print(f"[spent] {name}: running total {new_total:.3f} of {budget:.2f} credits")
    return result


# ---------------------------------------------------------------------------
# One call per product
# ---------------------------------------------------------------------------


def smoke_bulbul(args: argparse.Namespace) -> dict[str, Any]:
    """Bulbul says the teacher's sentence, at phone sample rate."""
    text = args.text or TEACHER_SENTENCE
    estimate = len(text) / 1000.0 * RATES["tts_v4_flash_per_1000_chars"]
    wav_path = CACHE_DIR / "teacher_sentence.wav"

    def call() -> dict[str, Any]:
        client = build_client(timeout_seconds=60.0)
        response = client.text_to_speech.convert(
            text=text,
            language_code="hi-IN",
            model="bulbul:v4-flash",
            speaker="ritu_hi_conversation",
            speech_sample_rate=8000,
            output_audio_codec="wav",
            enable_preprocessing=True,
        )
        audios = list(getattr(response, "audios", None) or [])
        if not audios:
            raise SarvamCallFailed("Bulbul returned no audio")
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        wav_path.write_bytes(base64.b64decode("".join(audios)))
        return {
            "product": "Bulbul text-to-speech",
            "model": "bulbul:v4-flash",
            "speaker": "ritu_hi_conversation",
            "text": text,
            "characters": len(text),
            "sample_rate": 8000,
            "wav_path": str(wav_path),
            "wav_bytes": wav_path.stat().st_size,
            "request_id": getattr(response, "request_id", None),
            "_detail": f"{len(text)} chars at 8 kHz",
        }

    return run_once(
        "bulbul", estimate=estimate, budget=args.budget, force=args.force, call=call
    )


def smoke_saaras(args: argparse.Namespace) -> dict[str, Any]:
    """Saaras writes the teacher's sentence back down."""
    audio = Path(args.audio) if args.audio else CACHE_DIR / "teacher_sentence.wav"
    if not audio.exists():
        raise SarvamCallFailed(
            f"no audio at {audio}. Run 'python scripts/smoke_sarvam.py bulbul' first."
        )

    import soundfile as sf

    info = sf.info(str(audio))
    estimate = info.duration / 60.0 * RATES["stt_per_minute"]

    def call() -> dict[str, Any]:
        config = ScoringConfig.from_env()
        client = build_client(timeout_seconds=90.0)
        try:
            with open(audio, "rb") as handle:
                response = client.speech_to_text.transcribe(
                    file=(audio.name, handle, "audio/wav"),
                    model=config.stt_model,
                    mode="transcribe",
                    language_code="hi-IN",
                )
        except Exception as exc:  # noqa: BLE001
            raise SarvamCallFailed(
                f"Saaras refused the sentence: {describe_api_error(exc)}"
            ) from exc
        return {
            "product": "Saaras speech-to-text",
            "model": config.stt_model,
            "mode": "transcribe",
            "audio": str(audio),
            "seconds": round(info.duration, 2),
            "sample_rate": info.samplerate,
            "transcript": (getattr(response, "transcript", "") or "").strip(),
            "language_code": getattr(response, "language_code", None),
            "request_id": getattr(response, "request_id", None),
            "_detail": f"{info.duration:.1f}s at {info.samplerate} Hz",
        }

    return run_once(
        "saaras", estimate=estimate, budget=args.budget, force=args.force, call=call
    )


def smoke_chat(args: argparse.Namespace) -> dict[str, Any]:
    """Sarvam 105B turns the sentence into a class, a page and a time."""
    from paathshaam.understand import ask_the_model, build_request

    heard = cached("saaras")
    transcript = args.text or (heard or {}).get("transcript") or TEACHER_SENTENCE
    # The prompt is about 700 tokens and the answer about 80.
    estimate = (
        700 / 1e6 * RATES["chat_105b_input_per_1m_tokens"]
        + 80 / 1e6 * RATES["chat_105b_output_per_1m_tokens"]
    )

    def call() -> dict[str, Any]:
        config = ScoringConfig.from_env()
        fields = ask_the_model(transcript, config)
        request = build_request(fields, transcript=transcript, config=config)
        return {
            "product": "Sarvam 105B",
            "model": config.chat_model,
            "heard": transcript,
            "fields": fields,
            "request": request.to_dict(),
            "_detail": f"{len(transcript)} chars in",
        }

    return run_once(
        "chat_105b", estimate=estimate, budget=args.budget, force=args.force, call=call
    )


def smoke_mayura(args: argparse.Namespace) -> dict[str, Any]:
    """Mayura puts one English word into Devanagari."""
    word = args.text or MAYURA_WORD
    estimate = len(word) / 1000.0 * RATES["transliteration_per_1000_chars"]

    def call() -> dict[str, Any]:
        client = build_client(timeout_seconds=30.0)
        try:
            response = client.text.transliterate(
                input=word,
                source_language_code="en-IN",
                target_language_code="hi-IN",
                numerals_format="native",
            )
        except Exception as exc:  # noqa: BLE001
            raise SarvamCallFailed(
                f"Mayura refused the word: {describe_api_error(exc)}"
            ) from exc
        return {
            "product": "Mayura transliteration",
            "input": word,
            "source_language_code": "en-IN",
            "target_language_code": "hi-IN",
            "transliterated_text": getattr(response, "transliterated_text", None),
            "request_id": getattr(response, "request_id", None),
            "_detail": f"{len(word)} chars",
        }

    return run_once(
        "mayura", estimate=estimate, budget=args.budget, force=args.force, call=call
    )


def smoke_docai(args: argparse.Namespace) -> dict[str, Any]:
    """Document AI Parse reads exactly one page of one PDF."""
    from paathshaam.doc_ai import parse_pdf_page

    if not args.pdf:
        raise SarvamCallFailed(
            "give --pdf <file.pdf> --page <printed page>. Document AI is billed "
            "per page, so this script will not guess which file to read."
        )
    pdf = Path(args.pdf)
    if not pdf.exists():
        raise SarvamCallFailed(f"no PDF at {pdf}")
    estimate = RATES["doc_ai_parse_per_page"]

    def call() -> dict[str, Any]:
        blocks = parse_pdf_page(
            pdf, args.page, args.lang, ScoringConfig.from_env()
        )
        texts = [getattr(b, "text", "") for b in blocks]
        return {
            "product": "Document AI Parse",
            "pdf": pdf.name,
            "pdf_page": args.page,
            "language_code": args.lang,
            "blocks": len(texts),
            "text": "\n".join(t for t in texts if t),
            "_detail": f"1 page of {pdf.name}",
        }

    return run_once(
        "doc_ai_parse",
        estimate=estimate,
        budget=args.budget,
        force=args.force,
        call=call,
    )


def show_ledger(args: argparse.Namespace) -> dict[str, Any]:
    """Print what has been spent, without calling anything."""
    ledger = read_ledger()
    for entry in ledger["entries"]:
        print(
            f"  {entry['at']}  {entry['product']:<14} "
            f"{entry['credits']:>7.3f}  {entry['detail']}"
        )
    print(f"  {'TOTAL':<36}{ledger['total_credits']:>7.3f} credits")
    return ledger


COMMANDS = {
    "bulbul": smoke_bulbul,
    "saaras": smoke_saaras,
    "chat": smoke_chat,
    "mayura": smoke_mayura,
    "docai": smoke_docai,
    "ledger": show_ledger,
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("product", choices=sorted(COMMANDS))
    parser.add_argument("--budget", type=float, default=5.0, help="credit ceiling")
    parser.add_argument("--force", action="store_true", help="call again, ignore cache")
    parser.add_argument("--text", help="override the input text")
    parser.add_argument("--audio", help="audio file for the saaras test")
    parser.add_argument("--pdf", help="PDF for the docai test")
    parser.add_argument("--page", type=int, default=1, help="printed page to parse")
    parser.add_argument("--lang", default="hi-IN", help="language code for docai")
    args = parser.parse_args(argv)

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):  # pragma: no cover
        pass

    try:
        result = COMMANDS[args.product](args)
    except (SarvamCallFailed, MissingAPIKey, OverBudget) as exc:
        print(f"FAILED {args.product}: {exc}")
        return 1

    if args.product != "ledger":
        printable = {k: v for k, v in result.items() if not k.startswith("_")}
        print(json.dumps(printable, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
