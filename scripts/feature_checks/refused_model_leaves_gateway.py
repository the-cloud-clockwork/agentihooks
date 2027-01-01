"""Live check that a model the gateway refuses slows no later question, asked of the installed classifier with a stand
in gateway and a home of its own."""

import json
import os
from collections.abc import Collection
from email.message import Message
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request

SERVED = ("liquid-d1", "jev-1.13")
DROPPED = "dropped-model"
LONG = "x" * 4 * 40_000


def _sources(refused: Collection[str], states: tuple[str, ...], models: str = "") -> list[str | None]:
    from hooks import classifier
    from hooks.classifier import ClassifierUnavailable, YesNo

    ask = cast(Any, classifier).decide

    def answer(request: Request, timeout: float | None = None) -> BytesIO:
        assert isinstance(request.data, bytes)
        if json.loads(request.data)["model"] in refused:
            raise HTTPError(request.full_url, 403, "refused", Message(), BytesIO(b"{}"))
        return BytesIO(json.dumps({"answers": {"small": {"type": "noul", "noul": 1.0}}}).encode())

    settings = {"URL": "https://gateway.invalid", "LITELLM_KEY": "stand-in", "MODELS": models}
    found: list[str | None] = []
    with (
        TemporaryDirectory() as folder,
        patch("hooks.config.AGENTIHOOKS_HOME", Path(folder)),
        patch("hooks.classifier.api.urlopen", answer),
        patch.dict(os.environ, {f"AGENTIHOOKS_CLASSIFIER_{name}": value for name, value in settings.items()}),
    ):
        for state in states:
            try:
                question = {"small": YesNo("Is it small?", true="yes", false="no")}
                found.append(ask(state, question, purpose="probe", fallbacks=()).source)
            except ClassifierUnavailable:
                found.append(None)
        found.append("marked" if (Path(folder) / "classifier" / "api-down").exists() else "up")
    return found


def holds() -> bool:
    """Whether only served models are asked by default, a refused model leaves the gateway up for the others, and a key
    refused for every model marks it down."""
    from hooks.classifier.settings import DEFAULT_MODELS

    first, second = SERVED
    return (
        DEFAULT_MODELS == SERVED
        and _sources((), (LONG, "typo")) == [None, first, "up"]
        and _sources((DROPPED,), (LONG, "typo"), ",".join((*SERVED, DROPPED))) == [None, first, "up"]
        and _sources((first,), ("typo",)) == [second, "up"]
        and _sources(SERVED, ("typo",)) == [None, "marked"]
    )
