import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.inbox import seen
from scripts.swarm import delivery
from scripts.swarm_ledger import ledger_core as core
from scripts.swarm_ledger import new_ledger
from scripts.swarm_ledger.storage import default as default_repository
from tests.swarm_ledger import legacy_page

MODULES = Path(__file__).resolve().parents[2] / "scripts" / "swarm_ledger" / "static" / "js"

repository = default_repository()

SLUG = "replythread-2026-01-01"
MASTER = "replythread-master-1"


def no_marks(slug: str, environ: object = None) -> None:
    return None


@pytest.fixture
def ledger(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(seen, "marks_for", no_marks)
    content = {"title": "Demo", "overview": "o", "sources": [], "phases": [{"title": "one", "description": "d"}]}
    html_path, json_path = legacy_page.paths(SLUG, core)
    html_path.write_text(legacy_page.render(new_ledger.build_doc(content), SLUG, 8765), encoding="utf-8")
    json_path.unlink(missing_ok=True)
    core.sync(SLUG)
    core.sync(
        SLUG,
        ops=[
            {"op": "join", "id": "j-1", "by": MASTER, "role": "orchestrator"},
            {
                "op": "task_add",
                "id": "t-1",
                "by": MASTER,
                "task": "t1",
                "title": "Do it",
                "lane": "eng",
                "description": "word " * 40 + "\nProof: the stored outcome passes.",
            },
        ],
    )
    core.sync(SLUG, ops=[{"op": "add", "thread": "tasks/t1/comments", "id": "c-ask", "text": "when is this ready"}])


def comments() -> dict[str, dict[str, Any]]:
    return {c["id"]: c for c in repository.get_document(SLUG)["tasks"][0]["comments"]}


def answer(reply_to: str) -> dict[str, Any]:
    op = {"op": "add", "thread": "tasks/t1/comments", "id": f"r-{reply_to or 'none'}", "by": MASTER}
    return {**op, "text": "It is ready now.", "to": "operator", **({"reply_to": reply_to} if reply_to else {})}


@pytest.mark.feature("operator-answer-threads-under-his-comment")
def test_the_delivery_pass_relays_an_entry_answer_naming_the_comment_it_answers() -> None:
    calls: list[tuple[object, ...]] = []

    def record(*args: object) -> None:
        calls.append(args)

    ledger_stub = SimpleNamespace(relay_comment=record, relay=record)
    item = SimpleNamespace(text="It is ready now.", id="item-1")
    delivery.show(ledger_stub, SLUG, item, MASTER, "tasks/t1", "c-ask")
    assert calls == [(SLUG, "tasks/t1", "It is ready now.", MASTER, "item-1", "c-ask")]


@pytest.mark.feature("operator-answer-threads-under-his-comment")
def test_an_answer_to_his_comment_keeps_the_id_of_the_comment_it_answers(ledger: None) -> None:
    core.sync(SLUG, ops=[answer("c-ask")])
    assert comments()["r-c-ask"]["reply_to"] == "c-ask"


@pytest.mark.feature("operator-answer-threads-under-his-comment")
def test_an_answer_naming_no_comment_of_his_stays_unthreaded(ledger: None) -> None:
    core.sync(SLUG, ops=[answer("c-missing"), answer("")])
    assert "reply_to" not in comments()["r-c-missing"] and "reply_to" not in comments()["r-none"]


def run_node(source: str, body: str) -> dict[str, Any]:
    script = f"{source}\nconst out = {{}};\n{body}\nprocess.stdout.write(JSON.stringify(out));"
    return json.loads(subprocess.run(["node", "-e", script], check=True, capture_output=True, text=True).stdout)


def function_source(module: str, name: str) -> str:
    text = (MODULES / module).read_text(encoding="utf-8")
    body = text.split(f"export function {name}(", 1)[1].split("\n}\n", 1)[0]
    return f"function {name}({body}\n}}\n"


@pytest.mark.feature("operator-answer-threads-under-his-comment")
def test_the_page_shows_an_answer_right_under_the_line_it_answers() -> None:
    source = "const answers = new WeakSet();\n" + function_source("threads.js", "threaded")
    body = """
const rows = [{id: "a"}, {id: "b"}, {id: "r", reply_to: "a"}, {id: "x", reply_to: "gone"}, {id: "rr", reply_to: "r"}];
const order = threaded(rows);
out.order = order.map((e) => e.id);
out.answers = order.filter((e) => answers.has(e)).map((e) => e.id);
"""
    out = run_node(source, body)
    assert out == {"order": ["a", "r", "b", "x", "rr"], "answers": ["r"]}


@pytest.mark.feature("paged-done-rows-refresh-on-late-events")
def test_paged_rows_wait_for_the_newest_event_revision_not_the_frame_revision() -> None:
    body = """
out.stale = newestEvent({rev: 9, events: [{rev: 3}, {rev: 5}]}, 5);
out.fresh = newestEvent({rev: 9, events: [{rev: 5}, {rev: 9}]}, 5);
out.empty = newestEvent({rev: 9}, 4);
"""
    assert run_node(function_source("sync.js", "newestEvent"), body) == {"stale": 5, "fresh": 9, "empty": 4}
