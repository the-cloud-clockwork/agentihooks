"""The ledger comment command and its write reply name the comment an author's new status comment amended."""

import itertools
import json
from typing import Any

import ledger_core as core  # pyright: ignore[reportMissingImports]
import pytest

from scripts.swarm_ledger import ledger, new_ledger

ENG = "eng-1@demo"
BOSS = "master@demo"
OTHER = "eng-2@demo"
COUNT = itertools.count(1)


@pytest.fixture
def phase(monkeypatch: pytest.MonkeyPatch) -> tuple[str, str]:
    monkeypatch.delenv("AGENTIHOOKS_SWARM", raising=False)
    slug = f"amend-{next(COUNT)}-2026-01-01"
    new_ledger.create(slug, {"title": "Amend", "overview": "o", "phases": [{"title": "one"}], "questions": []})
    ledger.call(slug, [{"op": "join", "id": "join-boss", "by": BOSS, "role": "orchestrator"}])
    state, _ = core.sync(slug)
    return slug, f"phases/{state['phases'][0]['id']}"


def run(capsys: pytest.CaptureFixture[str], slug: str, name: str, *argv: str) -> list[dict[str, Any]]:
    args = ledger.build_parser().parse_args(["--slug", slug, "--as", name, *argv])
    getattr(ledger, f"cmd_{args.command}")(args)
    return [json.loads(line) for line in capsys.readouterr().out.splitlines()]


def thread(slug: str) -> list[dict[str, Any]]:
    state, _ = core.sync(slug)
    return state["phases"][0]["comments"]


def comment(op_id: str, item: str, text: str) -> dict[str, Any]:
    return {"op": "add", "thread": f"{item}/comments", "id": op_id, "text": text, "by": ENG}


@pytest.mark.feature("ledger-comment-amend-reported")
def test_a_second_comment_by_its_author_prints_the_comment_it_amended(
    phase: tuple[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    slug, item = phase
    assert run(capsys, slug, ENG, "comment", item, "Building the first slice") == [{"posted": True}]
    first = thread(slug)[0]["id"]
    assert run(capsys, slug, ENG, "comment", item, "Merge queue passed") == [{"posted": True, "amended": first}]
    assert [(entry["id"], entry["text"]) for entry in thread(slug)] == [(first, "Merge queue passed")]


@pytest.mark.feature("ledger-comment-amend-reported")
def test_the_write_reply_maps_an_amending_op_to_the_comment_it_replaced(phase: tuple[str, str]) -> None:
    slug, item = phase
    appended = ledger.call(slug, [comment("c-first", item, "Building the first slice")])
    assert "amended" not in appended
    reply = ledger.call(slug, [comment("c-second", item, "Merge queue passed")])
    assert reply["applied"] == ["c-second"]
    assert reply.get("amended") == {"c-second": "c-first"}


@pytest.mark.feature("ledger-comment-amend-reported")
def test_a_comment_after_another_authors_comment_adds_a_row_and_names_no_amend(
    phase: tuple[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    slug, item = phase
    run(capsys, slug, ENG, "comment", item, "Building the first slice")
    run(capsys, slug, OTHER, "comment", item, "Take the second slice too")
    assert run(capsys, slug, ENG, "comment", item, "Second slice started") == [{"posted": True}]
    assert [entry["text"] for entry in thread(slug)] == [
        "Building the first slice",
        "Take the second slice too",
        "Second slice started",
    ]
