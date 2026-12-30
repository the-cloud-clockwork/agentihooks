from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any

from hooks.classifier.result import Answer, DecisionResult
from scripts.gates import intent
from scripts.swarm.naming import build

SLUG, TASK = "pull-ruling", "probe"
URL = "https://github.com/probe/repo/pull/1"
RULING = "In scope: the pull request delivers the approved task."


def _record(check: intent.Check, doc: dict[str, Any], at: int, home: Path) -> dict[str, Any]:
    replace(check, now_ms=at).run(doc)
    return intent.pull_verdict(SLUG, TASK, URL, home) or {}


def _ignore(*args: Any, **kwargs: Any) -> None:
    return None


def _engineer(task: dict[str, Any]) -> str:
    return build("engineer", "a1b2c3", 2)


def _send(*args: Any, **kwargs: Any) -> list[str]:
    return []


def _view(url: str) -> dict[str, Any]:
    return {
        "title": "Deliver a change",
        "body": "Completes the task.",
        "files": ["scripts/gates/intent.py"],
        "head": "same",
    }


def _head(url: str) -> str:
    return "same"


def _text(url: str) -> str:
    pr = _view(url)
    return intent.text_key(pr["title"], pr["body"])


def _scenario(mode: str, fast: bool, found: dict[str, float]) -> bool:
    calls: list[dict[str, Any]] = []
    task: dict[str, Any] = {
        "id": TASK,
        "title": "Deliver a change",
        "description": "Deliver the approved task.",
        "state": "pr",
        "pr_url": URL,
    }
    doc = {"overview": "Deliver approved work.", "phases": [], "tasks": [task]}

    def decide(state: dict[str, Any], questions: dict[str, Any], purpose: str) -> DecisionResult:
        calls.append(state)
        ruled = state.get("scope_rulings") == [RULING] and "scope_rulings" in questions["aligned"].instructions
        values = {"usable": 0.9 if ruled else 0.1, "aligned": 0.9 if ruled else 0.1, "weakens": 0.1, **found}
        return DecisionResult({name: Answer("noul", noul=values.get(name, 0.9)) for name in questions}, "probe")

    def ask(state: dict[str, Any]) -> dict[str, Any]:
        return intent.judged(state, decide=decide)

    sink = SimpleNamespace(
        master=build("master", "a1b2c3", 1), engineer=_engineer, send=_send, update_task=_ignore, comment=_ignore
    )
    with TemporaryDirectory() as folder:
        home = Path(folder)
        check = intent.Check(
            SLUG,
            mode,
            1,
            sink,
            sink,
            _view,
            ask,
            home=home,
            head=_head if fast else None,
            text=_text if fast else None,
        )
        before = _record(check, doc, 1, home)
        unchanged = _record(check, doc, 2, home)
        if before.get("verdict") != "fail" or unchanged.get("verdict") != "fail" or len(calls) != 1:
            return False
        task["comments"] = [{"id": "engineer", "by": build("engineer", "a1b2c3", 2), "at": 3, "text": RULING}]
        if _record(check, doc, 4, home).get("verdict") != "fail" or len(calls) != 1:
            return False
        task["comments"].append({"id": "master", "by": build("master", "a1b2c3", 1), "at": 5, "text": RULING})
        after = _record(check, doc, 6, home)
        expected = "fail" if found else "pass"
        cached = _record(check, doc, 7, home)
        return (
            after.get("verdict") == cached.get("verdict") == expected
            and after.get("ruled") == 5
            and len(calls) == 2
            and calls[-1].get("scope_rulings") == [RULING]
        )


def check() -> bool:
    return all(
        _scenario(mode, fast, found)
        for mode, fast in (("observe", False), ("coach", False), ("coach", True))
        for found in ({}, {"usable": 0.1, "delivers": 0.1}, {"weakens": 0.9})
    )


if __name__ == "__main__":
    raise SystemExit(0 if check() else 1)
