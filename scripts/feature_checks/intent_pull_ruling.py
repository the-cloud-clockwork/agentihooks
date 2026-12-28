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
    pr: dict[str, Any] = {
        "title": "Deliver a change",
        "body": "Completes the task.",
        "files": ["scripts/gates/intent.py"],
        "head": "same",
    }

    def decide(state: dict[str, Any], questions: dict[str, Any], purpose: str) -> DecisionResult:
        calls.append(state)
        ruled = state.get("scope_rulings") == [RULING] and "scope_rulings" in questions["aligned"].instructions
        values = {"usable": 0.9 if ruled else 0.1, "aligned": 0.9 if ruled else 0.1, "weakens": 0.1, **found}
        return DecisionResult({name: Answer("noul", noul=values.get(name, 0.9)) for name in questions}, "probe")

    def ask(state: dict[str, Any]) -> dict[str, Any]:
        return intent.judged(state, decide=decide)

    ledger = SimpleNamespace(update_task=lambda *args, **kwargs: None, comment=lambda *args, **kwargs: None)
    mail = SimpleNamespace(
        master=build("master", "a1b2c3", 1), engineer=lambda task: "", send=lambda *args, **kwargs: []
    )
    with TemporaryDirectory() as folder:
        home = Path(folder)
        check = intent.Check(
            SLUG,
            mode,
            1,
            ledger,
            mail,
            lambda url: pr,
            ask,
            home=home,
            head=(lambda url: "same") if fast else None,
            text=(lambda url: intent.text_key(pr["title"], pr["body"])) if fast else None,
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
        for found in ({}, {"delivers": 0.1}, {"weakens": 0.9})
    )


if __name__ == "__main__":
    raise SystemExit(0 if check() else 1)
