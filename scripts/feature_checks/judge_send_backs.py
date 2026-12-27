"""Live check that each biased judge case has its own count of send backs, asked of the installed bias filter with a
stand in decision and a home of its own."""

import os
from collections.abc import Mapping
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

FILTER = "pre-judge-bias.filter.yaml"
CUE = "obviously"
FIRST, SECOND, FAIR = "The cache is obviously right", "The queue is obviously right", "The cache keeps one entry"
SWARM = ("AGENTIHOOKS_SWARM", "AGENTIHOOKS_SWARM_TASK")


def counted_per_case() -> bool:
    """Whether one biased case is refused up to its limit, a different one after it is refused again, and a fair one
    passes at once."""
    from hooks.context import profile_chain
    from hooks.filters import runner, schema

    path = profile_chain.BUILT_IN_PROFILES / "package" / "conditions" / FILTER
    entry = {"path": str(path), "file": FILTER}
    ask = cast(Any, runner).run

    def decide(state: object, questions: Mapping[str, Any], **options: object) -> SimpleNamespace:
        scores = {name: float(CUE in asked.instructions) for name, asked in questions.items()}
        return SimpleNamespace(answers={name: SimpleNamespace(noul=score) for name, score in scores.items()})

    def refused(intent: str) -> bool:
        case = {"intent": intent, "points": ["it holds"]}
        judged: dict[str, Any] = {"case": case, "evidence": {"items": []}}
        payload = {"session_id": "probe", "tool_name": "judge", "tool_input": judged}
        return bool(ask(entry, "pre", payload)["returncode"])

    with (
        TemporaryDirectory() as folder,
        patch("hooks.config.AGENTIHOOKS_HOME", Path(folder)),
        patch("hooks.classifier.decide", decide),
        patch("hooks.common.log"),
        patch.dict(os.environ),
    ):
        for name in SWARM:
            os.environ.pop(name, None)
        limit = schema.load(str(path)).max_rounds
        first = [refused(FIRST) for _ in range(limit + 1)]
        return first == [True] * limit + [False] and refused(SECOND) and not refused(FAIR)


def clean_pass_resets() -> bool:
    from hooks.context import profile_chain
    from hooks.filters import runner, schema

    path = profile_chain.BUILT_IN_PROFILES / "package" / "conditions" / FILTER
    entry = {"path": str(path), "file": FILTER}
    ask = cast(Any, runner).run
    biased = True

    def decide(state: object, questions: Mapping[str, Any], **options: object) -> SimpleNamespace:
        return SimpleNamespace(answers={name: SimpleNamespace(noul=float(biased)) for name in questions})

    def refused() -> bool:
        case = {"intent": FIRST, "points": ["it holds"]}
        judged: dict[str, Any] = {"case": case, "evidence": {"items": []}}
        payload = {"session_id": "probe", "tool_name": "judge", "tool_input": judged}
        return bool(ask(entry, "pre", payload)["returncode"])

    with (
        TemporaryDirectory() as folder,
        patch("hooks.config.AGENTIHOOKS_HOME", Path(folder)),
        patch("hooks.classifier.decide", decide),
        patch("hooks.common.log"),
        patch.dict(os.environ, {"AGENTIHOOKS_FILTER_CACHE_TTL_S": "0"}),
    ):
        for name in SWARM:
            os.environ.pop(name, None)
        limit = schema.load(str(path)).max_rounds
        before = [refused(), refused()]
        biased = False
        clean = not refused()
        biased = True
        after = [refused() for _ in range(limit + 1)]
        return before == [True, True] and clean and after == [True] * limit + [False]
