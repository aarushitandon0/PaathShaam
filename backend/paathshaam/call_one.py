"""One real evening reading call, end to end, to a single phone number.

    python -m paathshaam.call_one --phone +919876543210 --child "Aarav" \
        --passage ../samples/hindi_class3_baag.txt

What it does, in order:

1. Starts the webhook endpoint on a local port, in a background thread.
2. Places one instant outbound call through Sarvam Voice Agents, passing the
   child's name, the teacher's and school's names, the page and the passage id
   as agent variables.
3. Waits for Sarvam to POST the finished call to the webhook. If that never
   arrives - a tunnel that dropped, say - it falls back to looking the attempt
   up in the Analytics interactions list.
4. Downloads the stitched stereo recording, keeps **only the caller's channel**
   so the agent's voice is not scored, and runs it through the existing scorer.
5. Prints the page in colour with the words correct per minute, writes the JSON
   result, and **deletes the audio**.

The webhook has to be reachable from the internet. For one test call, run a
tunnel next to this script, for example:

    cloudflared tunnel --url http://localhost:8787
    # or: ngrok http 8787

then pass the public address with --webhook-url. See agent/README.md for the
dashboard setup this needs first.
"""

from __future__ import annotations

import argparse
import json
import secrets
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from .audio import AudioError, extract_caller_channel
from .call_webhook import WEBHOOK_PATH, WebhookInbox, build_app
from .calls import QUESTION_VARIABLES
from .config import MissingAPIKey, ScoringConfig
from .sarvam_client import SarvamCallFailed
from .score import _enable_ansi_and_utf8, _legend, render_passage, render_summary
from .voice_agent import (
    CallOutcome,
    MissingCallConfig,
    VoiceAgentConfig,
    VoiceAgentError,
    download_recording,
    find_interaction_for_attempt,
    place_reading_call,
)

#: How long to wait for the webhook before falling back to the interactions list.
DEFAULT_WAIT_SECONDS = 420.0
#: The recording is written only after the call ends, so the first fetch can 404.
RECORDING_RETRIES = 6
RECORDING_RETRY_SECONDS = 10.0


class _BackgroundServer:
    """A uvicorn server on a thread, so one script can place and receive."""

    def __init__(self, app: Any, *, host: str, port: int) -> None:
        import uvicorn

        self._config = uvicorn.Config(
            app, host=host, port=port, log_level="warning", access_log=False
        )
        self._server = uvicorn.Server(self._config)
        self._thread = threading.Thread(target=self._server.run, daemon=True)

    def start(self, *, timeout_seconds: float = 10.0) -> None:
        self._thread.start()
        deadline = time.monotonic() + timeout_seconds
        while not self._server.started and time.monotonic() < deadline:
            if not self._thread.is_alive():
                raise VoiceAgentError(
                    "the local webhook server stopped before it was ready; is "
                    "the port already in use?"
                )
            time.sleep(0.05)
        if not self._server.started:
            raise VoiceAgentError("the local webhook server did not start in time")

    def stop(self) -> None:
        self._server.should_exit = True
        self._thread.join(timeout=5.0)


def build_agent_variables(
    *,
    child_name: str,
    teacher_name: str,
    school_name: str,
    page: str | None,
    passage_id: str,
    passage_text: str = "",
    questions: list[Any] | None = None,
) -> dict[str, str]:
    """The per-call detail the agent's prompt reads out.

    `page` is left out when it is not given, so the agent falls back to the
    default value declared on its own `page` variable rather than reading out an
    empty string.

    `passage_text` is tonight's page itself, which the agent needs to practise
    the hard words with the child after the reading.  It is left out when it is
    empty, for the same reason: an agent handed an empty page has nothing to
    compare and its own default says so.

    `questions` are the two questions about the page, which the agent asks after
    the practice.  Same rule again: a question that is not given is not sent, so
    the agent skips that part of the call rather than asking a blank question.
    A single test call has no recall question - there is no earlier evening
    behind it - so `recall_question` is never sent from here; the teacher's own
    runs send it through :func:`paathshaam.calls.agent_variables_for`.
    """
    variables = {
        "child_name": child_name,
        "teacher_name": teacher_name,
        "school_name": school_name,
        "passage_id": passage_id,
    }
    if page:
        variables["page"] = page
    if passage_text:
        variables["passage_text"] = passage_text
    for index, question in enumerate(questions or []):
        if index >= len(QUESTION_VARIABLES):
            break
        asked, answer = QUESTION_VARIABLES[index]
        text = str(getattr(question, "question", "") or "").strip()
        expected = str(getattr(question, "expected_answer", "") or "").strip()
        if text and expected:
            variables[asked] = text
            variables[answer] = expected
    return variables


def _await_outcome(
    inbox: WebhookInbox | None,
    attempt_id: str,
    config: VoiceAgentConfig,
    *,
    wait_seconds: float,
) -> CallOutcome:
    """Wait for the webhook, then fall back to the interactions list."""
    if inbox is not None:
        print(f"  waiting up to {wait_seconds:.0f}s for the call to finish...")
        outcome = inbox.wait_for(attempt_id, wait_seconds)
        if outcome is not None:
            return outcome
        print(
            "  no webhook arrived; looking the attempt up in the interactions "
            "list instead"
        )

    interaction_id = find_interaction_for_attempt(config, attempt_id)
    if interaction_id:
        return CallOutcome(
            attempt_id=attempt_id,
            status="connected",
            interaction_id=interaction_id,
        )
    raise VoiceAgentError(
        f"no outcome for attempt {attempt_id}: no webhook arrived and no "
        "interaction has been recorded for it. If the call did connect, the "
        "webhook URL was probably not reachable - check the tunnel - and the "
        "recording can still be scored with --interaction-id."
    )


def _fetch_recording(
    config: VoiceAgentConfig, interaction_id: str, destination: Path
) -> Path:
    """Download the recording, retrying while Sarvam is still writing it."""
    last: VoiceAgentError | None = None
    for attempt in range(1, RECORDING_RETRIES + 1):
        try:
            return download_recording(config, interaction_id, destination)
        except VoiceAgentError as exc:
            last = exc
            if attempt == RECORDING_RETRIES:
                break
            print(
                f"  the recording is not ready yet (try {attempt} of "
                f"{RECORDING_RETRIES}); waiting {RECORDING_RETRY_SECONDS:.0f}s"
            )
            time.sleep(RECORDING_RETRY_SECONDS)
    raise last if last else VoiceAgentError("the recording could not be downloaded")


def _score_recording(
    recording: Path,
    passage: Path,
    language_code: str,
    config: ScoringConfig,
    work_dir: Path,
) -> tuple[Any, int]:
    """Keep the caller's channel of a recording and score it.

    Returns the report and how many channels the recording turned out to have,
    so the result can say whether the agent really was on its own channel.
    """
    from .scoring import score_reading  # late, so --help needs no audio deps

    caller_wav, channels = extract_caller_channel(
        recording, work_dir / "caller_channel.wav"
    )
    report = score_reading(
        caller_wav,
        passage,
        language_code,
        config,
        work_dir=work_dir / "scoring",
    )
    if channels == 1:
        report.notes.append(
            "the recording had only one channel, so the agent's voice could not "
            "be separated from the child's; check that this workspace records "
            "calls in stereo"
        )
    else:
        report.notes.append(
            f"kept the caller's channel of a {channels}-channel recording; the "
            "agent's voice was not scored"
        )
    return report, channels


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m paathshaam.call_one",
        description=(
            "Place one evening reading call, score the child's reading, and "
            "delete the recording. Needs SARVAM_API_KEY and the SARVAM_ORG_ID, "
            "SARVAM_WORKSPACE_ID, SARVAM_AGENT_ID, SARVAM_AGENT_VERSION, "
            "SARVAM_CONNECTION_ID and SARVAM_AGENT_PHONE_NUMBER settings in .env."
        ),
    )
    parser.add_argument(
        "--phone", help="the family's number in E.164 form, e.g. +919876543210"
    )
    parser.add_argument("--child", help="the child's first name, as the agent says it")
    parser.add_argument(
        "--passage", required=True, help="UTF-8 text file of tonight's page"
    )
    parser.add_argument(
        "--page",
        help=(
            "the page as the agent should say it, e.g. 32. Left out, the agent "
            "uses the default on its own page variable."
        ),
    )
    parser.add_argument(
        "--teacher", default="Sunita madam", help="the teacher's name the agent uses"
    )
    parser.add_argument(
        "--school",
        default="Zilla Parishad School",
        help="the school's name the agent uses",
    )
    parser.add_argument(
        "--lang", default="hi-IN", help="language of the reading (default: hi-IN)"
    )
    parser.add_argument(
        "--webhook-url",
        help=(
            "the public address of this script's webhook, e.g. "
            "https://abc.trycloudflare.com - the tunnel's address, without a path"
        ),
    )
    parser.add_argument("--port", type=int, default=8787, help="local webhook port")
    parser.add_argument(
        "--host", default="127.0.0.1", help="local webhook host (default: 127.0.0.1)"
    )
    parser.add_argument(
        "--wait",
        type=float,
        default=DEFAULT_WAIT_SECONDS,
        help=f"seconds to wait for the call to finish (default: {DEFAULT_WAIT_SECONDS:.0f})",
    )
    parser.add_argument(
        "--interaction-id",
        help=(
            "score an interaction that has already happened instead of calling, "
            "e.g. 20261225/9f1c2a7e-... Useful when a webhook was missed."
        ),
    )
    parser.add_argument(
        "--recording",
        help=(
            "score a stereo recording already on disk instead of calling, for "
            "testing the channel split and the scorer without using a minute"
        ),
    )
    parser.add_argument("--json", help="where to write the JSON result")
    parser.add_argument(
        "--keep-audio",
        action="store_true",
        help=(
            "do not delete the recording afterwards. It holds a child's voice, "
            "so only for debugging a single call."
        ),
    )
    parser.add_argument(
        "--no-colour", action="store_true", help="plain text, no ANSI colours"
    )
    return parser


def _default_json_path(args: argparse.Namespace) -> Path:
    name = (args.child or "reading").strip().replace(" ", "_").lower()
    return Path("out") / f"{name}_{time.strftime('%Y%m%d_%H%M%S')}.json"


def main(argv: list[str] | None = None) -> int:  # noqa: C901 - one linear script
    args = build_parser().parse_args(argv)
    colour = _enable_ansi_and_utf8() and not args.no_colour

    passage = Path(args.passage)
    if not passage.exists():
        print(f"error: no such passage file: {passage}", file=sys.stderr)
        return 1
    # The same text the scoring aligns against is what the agent is handed, so
    # the words it practises at the end of the call can only come off this page.
    passage_text = passage.read_text(encoding="utf-8")
    offline = bool(args.recording)
    if not offline and not args.interaction_id and not (args.phone and args.child):
        print(
            "error: --phone and --child are needed to place a call. Use "
            "--interaction-id or --recording to score something that already "
            "exists.",
            file=sys.stderr,
        )
        return 1

    scoring_config = ScoringConfig.from_env()
    call_config: VoiceAgentConfig | None = None
    if not offline:
        try:
            call_config = VoiceAgentConfig.from_env()
        except (MissingCallConfig, MissingAPIKey) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2

    server: _BackgroundServer | None = None
    inbox: WebhookInbox | None = None
    work_dir = Path(tempfile.mkdtemp(prefix="paathshaam_call_"))
    outcome: CallOutcome | None = None
    recording: Path | None = None

    try:
        if args.recording:
            recording = Path(args.recording)
            if not recording.exists():
                print(f"error: no such recording: {recording}", file=sys.stderr)
                return 1
            print(f"Scoring {recording.name} without placing a call.")

        elif args.interaction_id:
            assert call_config is not None
            print(f"Fetching the recording for interaction {args.interaction_id}...")
            recording = _fetch_recording(
                call_config, args.interaction_id, work_dir / "call_stereo.wav"
            )
            outcome = CallOutcome(
                attempt_id="(not placed by this run)",
                status="connected",
                interaction_id=args.interaction_id,
            )

        else:
            assert call_config is not None
            token = secrets.token_urlsafe(16)
            webhook_url: str | None = None
            if args.webhook_url:
                inbox = WebhookInbox()
                server = _BackgroundServer(
                    build_app(inbox, token=token),
                    host=args.host,
                    port=args.port,
                )
                server.start()
                webhook_url = (
                    f"{args.webhook_url.rstrip('/')}{WEBHOOK_PATH}?token={token}"
                )
                print(
                    f"Webhook listening on http://{args.host}:{args.port}"
                    f"{WEBHOOK_PATH}, told to Sarvam as "
                    f"{args.webhook_url.rstrip('/')}{WEBHOOK_PATH}"
                )
            else:
                print(
                    "No --webhook-url given, so the attempt will be looked up in "
                    "the interactions list once the call has had time to finish."
                )

            variables = build_agent_variables(
                child_name=args.child,
                teacher_name=args.teacher,
                school_name=args.school,
                page=args.page,
                passage_id=passage.stem,
                passage_text=passage_text,
            )
            print(f"Calling {args.phone} for {args.child}...")
            attempt_id = place_reading_call(
                call_config,
                to_number=args.phone,
                agent_variables=variables,
                webhook_url=webhook_url,
                webhook_metadata={"child_name": args.child, "passage_id": passage.stem},
            )
            print(f"  attempt {attempt_id}")

            if inbox is None:
                # Nothing will tell us when the call ended, so give it the full
                # wait before asking the interactions list.
                time.sleep(min(args.wait, DEFAULT_WAIT_SECONDS))
            outcome = _await_outcome(
                inbox, attempt_id, call_config, wait_seconds=args.wait
            )
            print(f"  {outcome.describe()}")

            if not outcome.has_recording:
                result = {
                    "child_name": args.child,
                    "passage_id": passage.stem,
                    "call": outcome.to_dict(),
                    "reading": None,
                    "not_reached_reason": outcome.describe(),
                }
                _write_json(args, result)
                print("\nNo reading to score: " + outcome.describe())
                return 0

            assert outcome.interaction_id is not None
            print("Downloading the recording...")
            recording = _fetch_recording(
                call_config, outcome.interaction_id, work_dir / "call_stereo.wav"
            )

        assert recording is not None
        print("Keeping the caller's channel and scoring the reading...")
        report, channels = _score_recording(
            recording, passage, args.lang, scoring_config, work_dir
        )

        print()
        print(_legend(colour))
        print()
        print(render_passage(report, colour=colour))
        print()
        print(render_summary(report, colour=colour))

        result = {
            "child_name": args.child,
            "passage_id": passage.stem,
            "call": outcome.to_dict() if outcome else None,
            "recording_channels": channels,
            "reading": report.to_dict(),
        }
        _write_json(args, result)
        return 0

    except (MissingAPIKey, MissingCallConfig) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except (VoiceAgentError, SarvamCallFailed, AudioError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:  # pragma: no cover - a person pressing Ctrl-C
        print("\nstopped", file=sys.stderr)
        return 130
    finally:
        if server is not None:
            server.stop()
        _clean_up(work_dir, downloaded=not offline, keep_audio=args.keep_audio)


def _write_json(args: argparse.Namespace, result: dict[str, Any]) -> None:
    """Write the one thing that is kept: the result, with no audio in it."""
    path = Path(args.json) if args.json else _default_json_path(args)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"\nJSON written to {path}")


def _clean_up(work_dir: Path, *, downloaded: bool, keep_audio: bool) -> None:
    """Delete the child's audio, keeping only the JSON result.

    CLAUDE.md: recordings are deleted after scoring, and a child's audio is
    never kept longer than it takes to score it. Everything this run produced -
    the downloaded stereo recording, the caller's channel, the 8 kHz copy and
    any Saaras batch output - lives in the one work directory, so removing it
    removes all of them. A recording the owner passed in with --recording is
    theirs and is left where it is.
    """
    if keep_audio:
        print(
            f"warning: --keep-audio left a child's recording in {work_dir}. "
            "Delete it when you are done."
        )
        return
    shutil.rmtree(work_dir, ignore_errors=True)
    if downloaded:
        print("Recording deleted; only the JSON result was kept.")


if __name__ == "__main__":
    raise SystemExit(main())
