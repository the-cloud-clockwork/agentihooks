import json
import sys
from types import SimpleNamespace

import pytest

from scripts.swarm_ledger import ledger
from scripts.swarm_ledger.api import routes
from scripts.swarm_ledger.repository import sqlite as store
from tests.swarm_ledger.api_fakes import as_services

SLUG = "item-reads"
COMMENTS = [
    {"id": "c0", "by": "eng", "at": 1798421000000, "text": "", "deleted": True},
    *({"id": f"c{n}", "by": "eng", "at": 1798421000000 + n * 1000, "text": f"step {n}"} for n in range(1, 22)),
    {"id": "c22", "by": "master", "at": 1798421079380, "text": "land it", "edited_at": 1798421080000},
]
STATE = {
    "phases": [{"id": "p1", "title": "Build"}],
    "followups": [{"id": "f1", "text": "Speed up the shard"}],
    "priorities": [{"id": "r1", "text": "Pick a hive"}],
    "tasks": [
        {"id": "t1", "title": "Hive placement", "lane": "eng", "state": "open"},
        {"id": "t2", "title": "Queue speed", "lane": "ci", "state": "claimed", "comments": COMMENTS},
        {"id": "t3", "title": "Hive drain", "lane": "eng", "state": "claimed"},
        {"id": "t4", "title": "Hive docs", "lane": "eng", "state": "done"},
        {"id": "t5", "title": "Hive chart", "lane": "eng", "state": "open", "out_of_scope": True},
    ],
    "freezes": [{"id": "z1", "verb": "focus", "target": "phases/p1", "by": "operator", "at": 1, "reason": ""}],
    "_meta": {"rev": 1},
}


@pytest.fixture
def reads(tmp_path, monkeypatch):
    repo = store.SQLiteLedgerRepository(tmp_path / store.DATABASE)
    repo.import_document(SLUG, STATE)
    services = as_services(SimpleNamespace(repository=repo))
    seen = []

    def resource(slug, path, collection=False):
        seen.append((slug, path, collection))
        return routes.ledger_read(services, slug, path, {})["data"]

    def whole(*_args, **_kwargs):
        raise AssertionError("an item read never loads the whole ledger")

    monkeypatch.setattr(ledger, "resource", resource)
    monkeypatch.setattr(ledger, "call", whole)
    return seen


@pytest.mark.parametrize(
    ("item", "field", "expected"),
    [
        ("tasks/t2", "title", "Queue speed"),
        ("phases/p1", "title", "Build"),
        ("followups/f1", "text", "Speed up the shard"),
        ("priorities/r1", "text", "Pick a hive"),
    ],
)
@pytest.mark.feature("ledger-item-reads")
def test_get_prints_one_item_read_through_the_ledger_api(reads, capsys, monkeypatch, item, field, expected):
    monkeypatch.setattr(sys, "argv", ["ledger", "--slug", SLUG, "get", item])
    ledger.main()
    assert json.loads(capsys.readouterr().out)[field] == expected
    assert reads == [(SLUG, item, False)]


@pytest.mark.feature("ledger-item-reads")
def test_get_tasks_prints_every_task_row_as_json_through_the_collection_read(
    reads: list[tuple[str, str, bool]], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "argv", ["ledger", "--slug", SLUG, "get", "tasks"])
    ledger.main()
    rows = json.loads(capsys.readouterr().out)
    assert [row["id"] for row in rows] == ["t1", "t2", "t3", "t4", "t5"]
    assert {key: value for key, value in rows[3].items() if key != "revision"} == STATE["tasks"][3]
    assert reads == [(SLUG, "tasks", True)]


def got(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, *argv: str) -> tuple[list[dict], str]:
    monkeypatch.setattr(sys, "argv", ["ledger", "--slug", SLUG, "get", *argv])
    ledger.main()
    out, err = capsys.readouterr()
    return json.loads(out), err


@pytest.mark.feature("ledger-item-reads")
def test_get_prints_the_newest_comments_of_a_task_newest_last_with_writer_and_time(
    reads: list[tuple[str, str, bool]], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    rows, err = got(capsys, monkeypatch, "tasks/t2/comments")
    assert [row["id"] for row in rows] == [f"c{n}" for n in range(3, 23)]
    assert rows[-1] == {
        "id": "c22",
        "by": "master",
        "at": "2026-12-28T01:24:39+00:00",
        "text": "land it",
        "edited_at": "2026-12-28T01:24:40+00:00",
    }
    assert err == "the newest 20 of 22 comments; --limit N prints more\n"
    assert reads == [(SLUG, "tasks/t2/comments", True)]


@pytest.mark.parametrize(("limit", "ids"), [("1", ["c22"]), ("2", ["c21", "c22"])])
@pytest.mark.feature("ledger-item-reads")
def test_get_comments_prints_as_many_as_the_limit_names(
    reads: list[tuple[str, str, bool]],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    limit: str,
    ids: list[str],
) -> None:
    rows, _ = got(capsys, monkeypatch, "tasks/t2/comments", "--limit", limit)
    assert [row["id"] for row in rows] == ids


@pytest.mark.feature("ledger-item-reads")
def test_get_comments_under_a_limit_no_comment_passes_prints_them_all_and_no_note(
    reads: list[tuple[str, str, bool]], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    rows, err = got(capsys, monkeypatch, "tasks/t2/comments", "--limit", "500")
    assert len(rows) == 22 and err == ""
    assert got(capsys, monkeypatch, "tasks/t1/comments") == ([], "")


@pytest.mark.parametrize(
    "argv", [["tasks/t2/comments", "--limit", "0"], ["tasks/t2/comments", "--limit", "x"], ["tasks/t2", "--limit", "5"]]
)
@pytest.mark.feature("ledger-item-reads")
def test_get_refuses_a_limit_that_is_no_count_or_names_no_comments(
    reads: list[tuple[str, str, bool]], monkeypatch: pytest.MonkeyPatch, argv: list[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["ledger", "--slug", SLUG, "get", *argv])
    with pytest.raises(SystemExit) as refused:
        ledger.main()
    assert refused.value.code
    assert reads == []


@pytest.mark.feature("ledger-item-reads")
def test_get_freezes_prints_every_freeze_and_focus_record_as_json(
    reads: list[tuple[str, str, bool]], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "argv", ["ledger", "--slug", SLUG, "get", "freezes"])
    ledger.main()
    rows = json.loads(capsys.readouterr().out)
    assert [{key: value for key, value in row.items() if key != "revision"} for row in rows] == STATE["freezes"]
    assert reads == [(SLUG, "freezes", True)]


@pytest.mark.parametrize(
    "item",
    [
        "chat",
        "phases",
        "followups",
        "priorities",
        "freezes/z1",
        "tasksx",
        "chat/c1",
        "tasks/",
        "tasks/a/b",
        "tasks/t1?state=done",
        "tasks/a#b",
        "tasks/.",
        "tasks/..",
    ],
)
@pytest.mark.feature("ledger-item-reads")
def test_get_refuses_an_item_outside_tasks_phases_followups_and_priorities(item):
    with pytest.raises(SystemExit):
        ledger.build_parser().parse_args(["--slug", SLUG, "get", item])


@pytest.mark.feature("ledger-item-reads")
def test_tasks_lists_open_tasks_one_line_each_from_the_tasks_collection(reads, capsys, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["ledger", "--slug", SLUG, "tasks"])
    ledger.main()
    assert capsys.readouterr().out.splitlines() == [
        "t1  open  eng  Hive placement",
        "t2  claimed  ci  Queue speed",
        "t3  claimed  eng  Hive drain",
    ]
    assert reads == [(SLUG, "tasks", True)]


@pytest.mark.parametrize(
    ("flags", "ids"),
    [
        (["--state", "claimed"], ["t2", "t3"]),
        (["--lane", "eng"], ["t1", "t3"]),
        (["--text", "hive"], ["t1", "t3"]),
        (["--state", "claimed", "--lane", "eng", "--text", "drain"], ["t3"]),
    ],
)
def test_tasks_filters_open_tasks_by_state_lane_and_title_text(reads, capsys, monkeypatch, flags, ids):
    monkeypatch.setattr(sys, "argv", ["ledger", "--slug", SLUG, "tasks", *flags])
    ledger.main()
    assert [line.split()[0] for line in capsys.readouterr().out.splitlines()] == ids


def test_tasks_prints_a_task_without_lane_or_title_with_empty_fields(monkeypatch, capsys):
    rows = [{"id": "t8", "state": "done"}, {"id": "t9"}]
    monkeypatch.setattr(ledger, "resource", lambda slug, path, collection=False: rows)
    ledger.cmd_tasks(SimpleNamespace(slug=SLUG, state=None, lane=None, text=None))
    assert capsys.readouterr().out == "t9  open    \n"


def test_get_names_the_item_forms_when_it_refuses_one(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        ledger.build_parser().parse_args(["--slug", SLUG, "get", "chat/c1"])
    err = capsys.readouterr().err
    assert (
        "argument item: name tasks/<id>, tasks/<id>/comments, phases/<id>, followups/<id>, priorities/<id>, "
        "focus/<target>, focus/<target>/tasks, tasks, freezes, focus, orders or diagnostics/store/<bucket>/<key>\n"
        in err
    )


def test_get_and_tasks_document_their_forms(capsys: pytest.CaptureFixture[str]) -> None:
    parser = ledger.build_parser()
    for argv in (["--help"], ["get", "--help"], ["tasks", "--help"]):
        with pytest.raises(SystemExit):
            parser.parse_args(argv)
    out = " ".join(capsys.readouterr().out.split())
    assert (
        "get print one task, phase, follow up, priority or focus target, the comments of a task, the tasks of a "
        "focus target, or every task, freeze or focus, through the ledger API" in out
    )
    assert (
        "item tasks/<id>, tasks/<id>/comments, phases/<id>, followups/<id>, priorities/<id>, focus/<target>, "
        "focus/<target>/tasks, tasks, freezes, focus, orders or diagnostics/store/<bucket>/<key>" in out
    )
    assert "how many of the newest comments of tasks/<id>/comments to print, 20 without it" in out
    assert "tasks list open tasks, one line each, filtered by state, lane or title text" in out
