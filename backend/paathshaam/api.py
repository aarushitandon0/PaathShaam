"""The FastAPI app the teacher's page will talk to.

Only a health check so far. The teacher's page, the evening calls and the
morning list come in later steps; this exists so the backend has a front door
and `uvicorn paathshaam.api:app` already runs.
"""

from __future__ import annotations

import os

from fastapi import FastAPI

from . import __version__
from .config import ScoringConfig, load_env

app = FastAPI(
    title="Paathshaam",
    version=__version__,
    description="Every child reads tonight's page aloud on an ordinary phone call.",
)


@app.get("/health")
def health() -> dict[str, object]:
    """Is the service up, and is it configured?

    Reports only whether a key is present, never the key itself.
    """
    load_env()
    config = ScoringConfig.from_env()
    return {
        "status": "ok",
        "version": __version__,
        "sarvam_key_configured": bool(os.environ.get("SARVAM_API_KEY", "").strip()),
        "thresholds": config.as_dict(),
    }
