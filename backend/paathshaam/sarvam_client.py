"""The one place a Sarvam client is built.

Keeps the key in a single function, gives every call a timeout, and turns the
SDK's errors into messages that say what to do next. The key is never logged
and never appears in an exception message.
"""

from __future__ import annotations

from typing import Any

from .config import get_api_key

#: Default seconds to wait on a Sarvam call before giving up.
DEFAULT_TIMEOUT_SECONDS = 60.0


class SarvamCallFailed(RuntimeError):
    """A Sarvam API call failed. The message never contains the API key."""


def build_client(*, timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS) -> Any:
    """Build a `sarvamai.SarvamAI` client from `SARVAM_API_KEY`."""
    try:
        from sarvamai import SarvamAI
    except ImportError as exc:  # pragma: no cover - requirements.txt installs it
        raise SarvamCallFailed(
            "the sarvamai package is not installed: pip install -r "
            "backend/requirements.txt"
        ) from exc

    return SarvamAI(api_subscription_key=get_api_key(), timeout=timeout_seconds)


def describe_api_error(exc: Exception) -> str:
    """A short, safe description of a Sarvam failure, with no key in it."""
    status = getattr(exc, "status_code", None)
    hints = {
        401: "the API key was rejected: check SARVAM_API_KEY in .env",
        403: "the API key is not allowed to use this model",
        402: "the Sarvam account is out of credits",
        422: "Sarvam could not process this input (too long, or wrong language)",
        429: "Sarvam rate limit hit: wait and try again",
    }
    if status in hints:
        return f"{hints[status]} (HTTP {status})"
    if status is not None:
        return f"Sarvam returned HTTP {status}"
    return f"{type(exc).__name__}: {exc}"
