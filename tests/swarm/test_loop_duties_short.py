"""The master loop duties message names what is new or changed since the last one, counts the rest and stays under
forty lines, shown on a saved pass of 26 December 2026."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from scripts.swarm import fresh_proof, master_loop, promotion_watch
from scripts.swarm.ledger_events import PullRequest

pytestmark = pytest.mark.unit

SLUG = "sw"
NOW = 1_798_297_740_000
SAVED = Path(__file__).resolve().parents[1] / "fixtures" / "loop_duties_pass.json"
FIELDS = ("id", "state", "phase", "rank", "claimed_by", "pr_url")
FRESH = "New or changed since the last message:"
REST = "Unchanged since the last message, or only counted:"
RUNNING = PullRequest("OPEN", None, None, False, resolved=True, required_pending=True)
GREEN = PullRequest("OPEN", None, None, False, resolved=True)
TEXT = master_loop.text


def saved() -> dict[str, Any]:
    kept = json.loads(SAVED.read_text())
    tasks = [{key: value for key, value in zip(FIELDS, row, strict=True) if value} for row in kept["tasks"]]
    records = [{"id": target, "verb": "focus", "target": target} for target in kept["focus"]]
    return {"tasks": tasks, "freezes": records}


def digest(doc: dict[str, Any], gone: str = "", green: str = "") -> master_loop.Digest:
    """The duties of ``doc`` with every pull request running its checks but the one of task ``green``, and every owner
    live but the one of task ``gone``."""
    held = [task for task in doc["tasks"] if task.get("pr_url")]
    pulls = {task["pr_url"]: GREEN if task["id"] == green else RUNNING for task in held}
    live = frozenset(task["claimed_by"] for task in held if task["id"] != gone)
    return master_loop.digest(
        master_loop.Snapshot(doc, pulls, [], live, lambda name, key: None, NOW, lambda name: None)
    )


def urgent(*rows: tuple[str, str, str]) -> master_loop.Digest:
    return master_loop.Digest((), tuple(master_loop.Urgent(*row) for row in rows), (), (), ())


def blocks(body: str) -> tuple[list[str], list[str]]:
    """The lines under the heading of what is new and those under the heading of the rest."""
    lines = body.splitlines()
    cut = lines.index(REST) if REST in lines else len(lines)
    assert lines[:2] == [master_loop.HEADER.format(slug=SLUG), FRESH]
    return lines[2:cut], lines[cut + 1 :]


@pytest.mark.feature("master-loop-duties-short")
def test_the_first_message_of_the_saved_pass_is_under_forty_lines_and_names_every_unowned_urgent_task() -> None:
    found = digest(saved())
    fresh, rest = blocks(master_loop.text(SLUG, found))
    assert len(fresh) + len(rest) + 3 < 40
    unowned = [row.task for row in found.urgent if not row.owner and not row.task.startswith("promo-")]
    assert len(unowned) > 40
    assert [task for task in unowned if f"{task} " not in "\n".join(fresh)] == []
    assert fresh[0] == "- Tasks of red dev gates: 26, the newest gate 51948315773"
    assert rest == ["- Focus records whose tasks are all done: 145"]


@pytest.mark.feature("master-loop-duties-short")
def test_the_next_message_of_the_same_pass_only_counts() -> None:
    found = digest(saved())
    fresh, rest = blocks(master_loop.text(SLUG, found, master_loop.told(found)))
    assert fresh == ["- none"]
    assert rest == [
        "- Tasks of red dev gates: 26, the newest gate 51948315773",
        f"- {master_loop.SECTIONS[0]}: 11",
        f"- {master_loop.SECTIONS[1]}: 70",
        f"- {master_loop.SECTIONS[2]}: 6",
        "- Focus records whose tasks are all done: 145",
    ]


@pytest.mark.feature("master-loop-duties-short")
def test_a_new_and_a_changed_task_come_first_and_the_unowned_one_leads() -> None:
    before = urgent(("t1", "open", ""), ("t2", "open", ""))
    after = urgent(("t1", "claimed", "engineer@one"), ("t2", "open", ""), ("t3", "open", ""))
    fresh, rest = blocks(master_loop.text(SLUG, after, master_loop.told(before)))
    assert fresh == [f"2. {master_loop.SECTIONS[1]}:", "- t3 open, owner none", "- t1 claimed, owner engineer@one"]
    assert rest == [f"- {master_loop.SECTIONS[1]}: 1"]


@pytest.mark.feature("master-loop-duties-short")
def test_a_green_pull_request_and_a_lost_owner_stay_named_in_every_message() -> None:
    doc = {
        "tasks": [
            {"id": "t1", "state": "pr", "rank": "urgent", "claimed_by": "engineer@one", "pr_url": "https://x/1"},
            {"id": "t2", "state": "pr", "claimed_by": "engineer@two", "pr_url": "https://x/2"},
        ]
    }
    found = digest(doc, gone="t2", green="t1")
    first, _ = blocks(master_loop.text(SLUG, found))
    assert first[2:] == [
        f"4. {master_loop.SECTIONS[3]}:",
        "- t1 https://x/1",
        f"5. {master_loop.SECTIONS[4]}:",
        "- t2 https://x/2, owner engineer@two",
    ]
    fresh, rest = blocks(master_loop.text(SLUG, found, master_loop.told(found)))
    assert fresh == ["- none"]
    assert rest == [
        f"- {master_loop.SECTIONS[1]}: 1",
        f"- {master_loop.SECTIONS[3]}: t1 https://x/1",
        f"- {master_loop.SECTIONS[4]}: t2 https://x/2, owner engineer@two",
    ]


@pytest.mark.feature("master-loop-duties-short")
def test_a_flood_of_rows_in_every_section_stays_under_forty_lines_and_names_each_one() -> None:
    names = [f"t{n}" for n in range(200)]
    flood = master_loop.Digest(
        tuple(master_loop.Focus(f"tasks/{name}", ((name, "pr"),)) for name in names),
        tuple(master_loop.Urgent(name, "open", "") for name in names),
        tuple(master_loop.Pull(name, f"https://x/{name}", ("draft",)) for name in names),
        tuple(master_loop.Green(name, f"https://x/{name}") for name in names),
        tuple(master_loop.Gone(name, f"https://x/{name}", "") for name in names),
    )
    old = master_loop.Digest(
        flood.focus[:100], flood.urgent[:100], flood.pulls[:100], flood.green[:100], flood.gone[:100]
    )
    body = master_loop.text(SLUG, flood, master_loop.told(old))
    assert len(body.splitlines()) < 40
    fresh, rest = blocks(body)
    assert [name for name in names[100:] if f"{name} open, owner none" not in "\n".join(fresh)] == []
    assert [name for name in names if f"{name} https://x/{name}, owner none" not in body] == []
    assert rest[:3] == [f"- {title}: 100" for title in master_loop.SECTIONS[:3]]


@pytest.mark.feature("master-loop-duties-short")
def test_a_new_red_gate_comes_first_as_one_line_under_the_highest_run_and_is_counted_once_told() -> None:
    ids = [f"{promotion_watch.TASK_PREFIX}{run}-{n}" for run, n in ((99, 4), (100, 0), (98, 11))]
    before, after = (urgent(*((task, "open", "") for task in named)) for named in (ids[:1], ids))
    line = "- Tasks of red dev gates: 3, the newest gate 100"
    assert blocks(master_loop.text(SLUG, after, master_loop.told(before))) == ([line], [])
    assert blocks(master_loop.text(SLUG, after, master_loop.told(after))) == (["- none"], [line])


@pytest.mark.feature("master-loop-duties-short")
def test_a_focus_record_counts_its_done_tasks_and_names_the_others() -> None:
    row = master_loop.Focus("phases/p1", (("t1", "pr"), ("t2", "done"), ("t3", "claimed"), ("t4", "done")))
    fresh, _ = blocks(master_loop.text(SLUG, master_loop.Digest((row,), (), (), (), ())))
    assert fresh == [f"1. {master_loop.SECTIONS[0]}:", "- phases/p1: t1 pr, t3 claimed, 2 done"]


def _everything(slug: str, found: master_loop.Digest, told: frozenset[str] = frozenset()) -> str:
    rows = [f"- {row.task} {row.state}" for row in found.urgent]
    return "\n".join([master_loop.HEADER.format(slug=slug), *(f"- {row.target}" for row in found.focus), *rows])


def _forgetful(slug: str, found: master_loop.Digest, told: frozenset[str] = frozenset()) -> str:
    return TEXT(slug, found)


@pytest.mark.feature("master-loop-duties-short")
@pytest.mark.parametrize("broken", [_everything, _forgetful])
def test_the_fresh_session_check_fails_once_the_message_lists_everything_again(broken: Callable[..., str]) -> None:
    check = fresh_proof.CHECKS["loop-duties-short"]
    assert check()
    with patch.object(master_loop, "text", broken):
        assert not check()
