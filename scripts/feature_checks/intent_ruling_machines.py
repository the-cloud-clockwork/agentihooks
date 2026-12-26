"""Live check that a ruling judged on one machine closes the task on another, played by the installed code over a store
held in memory and two made up homes."""

import tempfile
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

SLUG, AGENT, TASK, OTHER = "probe", "engineer@abcdef-0001", "t1", "t2"
RULING = {"id": "c1", "by": "master@abcdef-0002", "at": 2, "text": "In scope: a probe"}
COMMIT = f"https://github.com/probe/probe/commit/{'0' * 40}"
PIECE = {"what": "a probe", "areas": ["probe.py"], "why": "a probe", "kept": True}
TRACED: dict[str, Any] = {"plan_hash": "h1", "pieces": [PIECE]}


def _memory() -> Any:
    """A store that keeps its keys in this process."""
    kept: dict[str, str] = {}

    def put(name: str, value: str, ex: int) -> None:
        kept[name] = value

    def key(*parts: str) -> str:
        return ":".join(parts)

    return SimpleNamespace(key=key, redis=SimpleNamespace(set=put, get=kept.get))


def _machines(root: Path) -> tuple[Callable[..., None], Callable[[str, str], bool]]:
    """A trace of the plan of a task on a machine, with the comments on the task, and whether its close passes there."""
    from scripts.gates import intent
    from scripts.gates.base import Call, Who
    from scripts.gates.verdicts import Verdicts

    def trace(machine: str, task: str, at: int, *comments: dict[str, Any]) -> None:
        row = {"id": task, "title": "a probe", "description": "a probe", "comments": [*comments]}
        doc = {"overview": "a probe", "phases": [], "tasks": [row]}
        with patch.object(Path, "home", return_value=root / machine):
            intent.plan_check(SLUG, doc, task, TRACED, "enforce", at)

    def closes(machine: str, task: str) -> bool:
        call = Call("Bash", {"command": f"agentihooks swarm {SLUG} done --commit {COMMIT}"})
        who = Who(name=AGENT, swarm=SLUG, task=task)
        state: Any = Verdicts(SLUG, intent.NAME)
        with patch.object(Path, "home", return_value=root / machine):
            return intent.IntentGate().decide(call, who, state).allowed

    return trace, closes


def reached() -> bool:
    """Whether a refusal two machines hold gives way on both once one of them judged the ruling, while the refusal of
    another task, judged again elsewhere with no ruling, stands."""
    from scripts.gates import intent, plan_verdicts

    answers = {"ruled": intent.PASS, "plain": intent.FAIL}

    def judged(state: dict[str, Any]) -> dict[str, str]:
        return {"verdict": answers["ruled" if state.get("scope_rulings") else "plain"], "reason": "a probe"}

    with tempfile.TemporaryDirectory() as root, patch.object(intent, "judged", judged):
        trace, closes = _machines(Path(root))
        with patch.object(plan_verdicts, "_store", return_value=_memory()):
            trace("one", OTHER, 1)
        with patch.object(plan_verdicts, "_store", return_value=_memory()):
            trace("one", TASK, 1)
            trace("two", TASK, 1)
            held = not closes("one", TASK) and not closes("two", TASK)
            trace("two", TASK, 3, RULING)
            answers["plain"] = intent.PASS
            trace("two", OTHER, 3)
            return held and closes("one", TASK) and closes("two", TASK) and not closes("one", OTHER)
