import json
from types import SimpleNamespace

import pytest

from scripts.swarm_ledger import ledger, ledger_artifacts, ledger_plans, ledger_publish, ledger_tasks
from scripts.swarm_ledger import ledger_core as core
from tests.swarm_ledger import test_plan_kind
from tests.swarm_ledger.test_plan_kind import add, update
from tests.swarm_ledger.test_plan_publish import cli, task

plan_ledger = test_plan_kind.plan_ledger

PLAN = "# Plan\n\n## Build\n<!-- slice: first -->\n### First\nOne\n<!-- slice: second -->\n### Second\nTwo\n<!-- slice: third -->\n### Third\nThree\n## Ship\nOther\n"


UNSLICED = (
    "phase p1 has a plan with slice anchors: name the task's slice with --plan-slice on task add or plan_slice= "
    "on task set, one of first, second, third"
)


@pytest.fixture
def published(plan_ledger, tmp_path, monkeypatch, capsys):
    return publish(plan_ledger, tmp_path, monkeypatch, capsys)


def publish(plan_ledger, tmp_path, monkeypatch, capsys):
    core.sync(plan_ledger, ops=[{"op": "join", "id": "join", "by": "planner", "role": "member"}])
    path = tmp_path / "plan.md"
    path.write_text(PLAN)
    monkeypatch.delenv("AGENTIHOOKS_SWARM_TASK", raising=False)
    monkeypatch.setattr(ledger.ledger_publish, "has_issues", lambda repo, run=None: False)
    monkeypatch.setattr(
        ledger,
        "upload_artifact",
        lambda slug, name, path, request: ledger_artifacts.store(slug, "plan.md", PLAN.encode()),
    )
    cli(monkeypatch, plan_ledger, "publish-plan", str(path), "--phase", "p1")
    capsys.readouterr()
    return plan_ledger


def test_issue_publication_always_stores_artifact():
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(
            returncode=0,
            stderr="",
            stdout=json.dumps({"hasIssuesEnabled": True})
            if argv[1] == "repo"
            else "[]"
            if argv[2] == "list"
            else "https://github.com/acme/app/issues/1\n",
        )

    saved = []
    ledger_publish.publish(
        "plan.md",
        "Build",
        "acme/app",
        lambda *args: saved.append(args) or "http://localhost/artifacts/demo/file.md",
        run,
        issue_title="Build",
    )
    assert saved == [("plan.md", "Build")]
    assert calls[2] == [
        "gh",
        "issue",
        "create",
        "--title",
        "Build",
        "--body",
        "Build\n\nhttp://localhost/artifacts/demo/file.md",
        "--repo",
        "acme/app",
    ]


def test_publication_and_three_computed_ranges(published, monkeypatch):
    state = core.sync(published)[0]
    [artifact] = state["artifacts"]
    assert artifact["plan"] is True
    ref = state["phases"][0]["plan_ref"]
    assert ref == {"artifact": f"{ledger.BASE}/artifacts/{published}/{artifact['file']['id']}", "lines": "3-12"}
    for name, expected in [("first", "4-6"), ("second", "7-9"), ("third", "10-12")]:
        cli(monkeypatch, published, "task", "add", name, name.title(), "--phase", "p1", "--plan-slice", name)
        state = core.sync(published)[0]
        assert task(state, name)["plan_lines"] == expected
        assert task(state, name)["plan_slice"] == name
    add(published, "plan", lane="plan", kind="plan")
    state, rejected = update(published, state="done", proof={"slice": "first,second,third"})
    assert rejected == []
    assert task(state, "plan")["state"] == "done"


def test_explicit_no_plan_lines_normalizes_slice_metadata_only():
    fields = {"plan_slice": "none", "slice": "slices/old", "description": "Independent work", "phase": "p1"}
    assert ledger_plans.with_plan_slice({}, fields) == {
        "description": "Independent work",
        "phase": "p1",
        "follow_up": True,
    }
    assert fields["plan_slice"] == "none"
    assert fields["slice"] == "slices/old"


@pytest.mark.parametrize("existing", [False, True])
def test_task_cli_accepts_explicit_no_plan_lines(published, monkeypatch, capsys, existing):
    if existing:
        add(published, "loose", plan_slice="first")
        cli(monkeypatch, published, "task", "set", "loose", "plan_slice=none", "description=Independent work")
    else:
        cli(
            monkeypatch,
            published,
            "task",
            "add",
            "loose",
            "Independent work",
            "--phase",
            "p1",
            "--plan-slice",
            "none",
            "--description",
            "Independent work",
        )
    row = task(core.sync(published)[0], "loose")
    assert row["description"] == "Independent work"
    assert row["follow_up"] is True
    assert not row.get("plan_slice")
    assert not row.get("plan_lines")
    assert not row.get("slice")


def test_missing_anchor_refused(published):
    state, rejected = add(published, "missing", plan_slice="missing")
    assert rejected == ["add-missing"]
    assert "slice anchor missing is missing" in state["_meta"]["warnings"][0]
    assert not any(t["id"] == "missing" for t in state["tasks"])


def test_a_task_without_a_slice_is_refused_in_a_phase_whose_plan_has_anchors(published):
    state, rejected = add(published, "loose")
    assert rejected == ["add-loose"]
    assert state["_meta"]["warnings"] == [UNSLICED]
    state, rejected = add(published, "mastered", by="master@abcdef-0001")
    assert (rejected, state["_meta"]["warnings"]) == (["add-mastered"], [UNSLICED])
    assert not any(t["id"] in ("loose", "mastered") for t in state["tasks"])


@pytest.mark.feature("plan-shared-phase-single-repair")
def test_a_shared_phase_takes_a_single_repair_after_a_plan_and_still_asks_a_planner_for_its_slice(
    plan_ledger, tmp_path, monkeypatch, capsys
):
    add(plan_ledger, "earlier", by="master@abcdef-0001")
    publish(plan_ledger, tmp_path, monkeypatch, capsys)
    state, rejected = add(plan_ledger, "repair", by="master@abcdef-0001")
    assert rejected == []
    assert not task(state, "repair").get("plan_slice")
    assert ledger_tasks.unsliced_refusal(state, {"phase": "p1"}, "planner@abcdef-0002") == UNSLICED


@pytest.mark.feature("plan-shared-phase-single-repair")
def test_a_plan_phase_with_a_follow_up_refuses_a_task_without_a_slice_whatever_another_phase_holds(published):
    later = {"op": "phase_add", "id": "add-p2", "by": "planner", "phase": "p2", "title": "Later"}
    core.check_op(later)
    assert core.sync(published, ops=[later])[1] == []
    for name, fields in {
        "plan": {"lane": "plan", "kind": "plan"},
        "built": {"plan_slice": "first"},
        "found": {"follow_up": True},
        "elsewhere": {"phase": "p2"},
    }.items():
        assert add(published, name, **fields)[1] == []
    state, rejected = add(published, "loose", by="master@abcdef-0001")
    assert (rejected, state["_meta"]["warnings"]) == (["add-loose"], [UNSLICED])
    assert not any(t["id"] == "loose" for t in state["tasks"])


def test_a_task_moved_without_a_slice_into_an_anchored_phase_drops_its_slice_as_a_follow_up(published):
    later = {"op": "phase_add", "id": "add-p2", "by": "planner", "phase": "p2", "title": "Later"}
    core.check_op(later)
    assert core.sync(published, ops=[later])[1] == []
    add(published, "elsewhere", phase="p2")
    op = {"op": "task_update", "id": "move", "by": "planner", "item": "tasks/elsewhere", "fields": {"phase": "p1"}}
    core.check_op(op)
    state, rejected = core.sync(published, ops=[op])
    assert rejected == []
    moved = task(state, "elsewhere")
    assert (moved["phase"], moved["follow_up"]) == ("p1", True)
    assert (moved.get("plan_slice", ""), moved.get("plan_lines", ""), moved.get("slice", "")) == ("", "", "")
    sliced = {**op, "id": "move-sliced", "fields": {"phase": "p2"}}
    core.check_op(sliced)
    assert core.sync(published, ops=[sliced])[1] == []
    named = {**op, "id": "move-named", "fields": {"phase": "p1", "plan_slice": "second"}}
    core.check_op(named)
    state, rejected = core.sync(published, ops=[named])
    assert rejected == []
    moved = task(state, "elsewhere")
    assert (moved["phase"], moved["plan_slice"], moved["plan_lines"], moved["follow_up"]) == (
        "p1",
        "second",
        "7-9",
        False,
    )
    wrong = {**op, "id": "move-wrong", "fields": {"phase": "p2", "plan_slice": "missing"}}
    core.check_op(wrong)
    state, rejected = core.sync(published, ops=[wrong])
    assert rejected == ["move-wrong"]
    assert (task(state, "elsewhere")["phase"], task(state, "elsewhere")["plan_lines"]) == ("p1", "7-9")


def test_plan_tasks_and_tasks_the_swarm_queues_need_no_slice(published):
    state, rejected = add(published, "plan", lane="plan", kind="plan")
    assert rejected == []
    state, rejected = add(published, "release", kind="ops", by="swarm")
    assert rejected == []
    assert [t["id"] for t in state["tasks"]] == ["plan", "release"]


def test_a_phase_without_anchors_takes_tasks_without_a_slice(plan_ledger):
    state, rejected = add(plan_ledger, "free", plan_url="https://github.com/acme/app/issues/1")
    assert rejected == []
    assert [t["id"] for t in state["tasks"]] == ["free"]


def test_anchors_are_read_inside_the_phase_range_or_from_a_stored_plan_link(published):
    from scripts.swarm_ledger import plan_ranges

    state = core.sync(published)[0]
    phase = state["phases"][0]
    ref = phase["plan_ref"]
    assert plan_ranges.anchors(state, phase) == ["first", "second", "third"]
    assert plan_ranges.anchors(state, {"plan_ref": {**ref, "lines": "13-14"}}) == []
    assert plan_ranges.anchors(state, {"plan_url": ref["artifact"]}) == ["first", "second", "third"]
    for other in ({}, {"plan_url": "https://github.com/acme/app/issues/1"}):
        assert plan_ranges.anchors(state, other) == []
    assert plan_ranges.anchors(state, {"plan_ref": {**ref, "lines": "4-6"}}) == ["first"]
    assert plan_ranges.anchors(state, {"plan_ref": {**ref, "lines": "4-4"}}) == ["first"]
    lead = ledger_artifacts.store(published, "lead.md", b"<!-- slice: lead -->\nLead\n")
    doc = {"artifacts": [{"plan": True, "file": lead}]}
    linked = {"plan_url": f"{ref['artifact'].rsplit('/', 1)[0]}/{lead['id']}"}
    assert plan_ranges.anchors(doc, linked) == ["lead"]


def test_slice_without_range_refused(plan_ledger):
    add(plan_ledger, "plan", lane="plan", kind="plan")
    add(plan_ledger, "first", plan_url="https://github.com/acme/app/issues/1")
    state, rejected = update(plan_ledger, state="done", proof={"slice": "first"})
    assert rejected == ["finish-plan"]
    assert task(state, "plan")["state"] == "open"


def lines_of(text, name, phase_range=None):
    from scripts.swarm_ledger import plan_ranges

    return plan_ranges.slice_lines(text, name, phase_range or f"1-{len(text.splitlines())}")


def test_anchor_after_its_heading_runs_to_the_next_heading_of_that_level():
    text = "## Build\n### First\n<!-- slice: first -->\nOne\n\n### Second\n<!-- slice: second -->\nTwo\n"
    assert lines_of(text, "first") == "3-4"
    assert lines_of(text, "second") == "7-8"


def test_plain_text_sections_run_to_the_next_anchor_or_phase_heading():
    text = "## Build\n<!-- slice: a -->\nAlpha\n#### Detail\nmore\n<!-- slice: b -->\nBeta\n\n## Ship\n"
    assert lines_of(text, "a") == "2-5"
    assert lines_of(text, "b") == "6-7"


def test_anchor_ranges_stay_inside_their_phase_and_skip_fenced_text():
    text = "## Build\n<!-- slice: a -->\n```\n## not a heading\n<!-- slice: b -->\n```\n## Ship\n<!-- slice: b -->\nB\n"
    assert lines_of(text, "a", "1-6") == "2-6"
    with pytest.raises(ValueError, match="slice anchor b is missing or repeated in its phase"):
        lines_of(text, "b", "1-6")
    assert lines_of(text, "b", "7-9") == "8-9"


def test_a_fence_closes_only_on_a_bare_marker_and_heading_titles_keep_inner_hashes():
    from scripts.swarm_ledger import plan_ranges

    text = "# C#\n````\n```python\n## Inside\n```\n````\n# Ship ##\n"
    assert [(n, level, title) for n, level, title in plan_ranges.sections(text) if level] == [
        (1, 1, "C#"),
        (7, 1, "Ship"),
    ]
    assert plan_ranges.phase_lines(text, [{"id": "p1", "title": "C#"}, {"id": "p2", "title": "Ship"}]) == {
        "p1": "1-6",
        "p2": "7-7",
    }


def test_a_range_past_the_plan_end_is_clamped():
    assert lines_of("## Build\n<!-- slice: a -->\nmore\n", "a", "1-99") == "2-3"


def test_a_shallower_heading_inside_the_phase_ends_a_deeper_task_section():
    text = "# Build\n## Parser\n### First\n<!-- slice: first -->\nOne\n## Pages\nOther\n# Ship\n"
    phase_range = "1-7"
    assert lines_of(text, "first", phase_range) == "4-5"


def test_repeated_anchor_is_refused():
    with pytest.raises(ValueError, match="missing or repeated"):
        lines_of("<!-- slice: a -->\nx\n<!-- slice: a -->\n", "a")


@pytest.mark.parametrize("bad", ["", "0-3", "4-2", "a-b", "3", 7, None])
def test_plan_lines_must_be_an_ordered_range(bad):
    from scripts.swarm_ledger import plan_ranges

    with pytest.raises(ValueError, match="plan lines must be an ordered inclusive range"):
        plan_ranges.bounds(bad)


@pytest.mark.parametrize(
    "ref",
    [
        None,
        {"artifact": "http://h/artifacts/s/x.md"},
        {"artifact": "plan", "lines": "1-2"},
        {"artifact": "http://h/a", "lines": "1-2", "x": 1},
    ],
)
def test_plan_ref_is_checked_as_a_phase_field(ref):
    from scripts.swarm_ledger import ledger_phases

    with pytest.raises(ValueError):
        ledger_phases.check_fields({"plan_ref": ref})


def test_slice_needs_a_published_plan_artifact(plan_ledger):
    state, rejected = add(plan_ledger, "early", plan_slice="early")
    assert rejected == ["add-early"]
    assert state["_meta"]["warnings"][0] == "publish a plan artifact for the phase before adding a plan slice"


def test_typed_phase_lines_are_refused(published):
    ref = core.sync(published)[0]["phases"][0]["plan_ref"]
    op = {"op": "phase_update", "id": "typed", "by": "planner", "item": "phases/p1"}
    op["fields"] = {"plan_ref": {**ref, "lines": "1-5"}}
    core.check_op(op)
    state, rejected = core.sync(published, ops=[op])
    assert rejected == ["typed"]
    assert state["_meta"]["warnings"][0] == "plan_ref lines for phase p1 must be the range computed from its plan"
    assert state["phases"][0]["plan_ref"] == ref


def test_an_appended_phase_with_a_correct_plan_ref_is_stored(published):
    ref = core.sync(published)[0]["phases"][0]["plan_ref"]
    op = {
        "op": "phase_append",
        "id": "append-ship",
        "by": "planner",
        "phases": [{"phase": "p2", "title": "Ship", "plan_ref": {**ref, "lines": "13-14"}}],
    }
    core.check_op(op)
    state, rejected = core.sync(published, ops=[op])
    assert rejected == []
    added = next(p for p in state["phases"] if p["id"] == "p2")
    assert added["plan_ref"] == {**ref, "lines": "13-14"}


def test_an_appended_phase_with_a_wrong_plan_ref_is_refused_and_adds_nothing(published):
    before = core.sync(published)[0]
    ref = before["phases"][0]["plan_ref"]
    op = {
        "op": "phase_append",
        "id": "append-ship",
        "by": "planner",
        "phases": [{"phase": "p2", "title": "Ship", "plan_ref": {**ref, "lines": "1-5"}}],
    }
    core.check_op(op)
    state, rejected = core.sync(published, ops=[op])
    assert rejected == ["append-ship"]
    assert state["phases"] == before["phases"]
    assert "plan_ref lines for phase p2 must be the range computed from its plan" in state["_meta"]["warnings"]


def test_an_appended_phase_sees_a_plan_add_and_a_prior_artifact_in_the_same_batch(published):
    ref = core.sync(published)[0]["phases"][0]["plan_ref"]
    ops = [
        {
            "op": "plan_add",
            "id": "add-plan2",
            "by": "planner",
            "plan": "plan2",
            "title": "Second",
            "artifact": ref["artifact"],
        },
        {
            "op": "phase_append",
            "id": "append-ship",
            "by": "planner",
            "phases": [{"phase": "p2", "title": "Ship", "plan": "plans/plan2", "plan_ref": {**ref, "lines": "13-14"}}],
        },
    ]
    for op in ops:
        core.check_op(op)
    state, rejected = core.sync(published, ops=ops)
    assert rejected == []
    added = next(p for p in state["phases"] if p["id"] == "p2")
    assert added["plan"] == "plans/plan2"
    assert added["plan_ref"] == {**ref, "lines": "13-14"}


def refusal(call, *args):
    with pytest.raises(ValueError) as raised:
        call(*args)
    return str(raised.value)


def test_plan_range_checks_name_each_rule():
    from scripts.swarm_ledger import plan_ranges

    assert plan_ranges.bounds("3-3") == (3, 3)
    assert refusal(plan_ranges.bounds, "4-3") == "plan lines must be an ordered inclusive range"
    good = {"artifact": "https://h/artifacts/s/x.md", "lines": "1-2"}
    plan_ranges.check_ref(good)
    plan_ranges.check_ref({**good, "artifact": "http://h/artifacts/s/x.md"})
    assert refusal(plan_ranges.check_ref, {"artifact": good["artifact"]}) == "plan_ref needs artifact and lines"
    for link in (5, "ftp://h/x", "http:///x"):
        assert (
            refusal(plan_ranges.check_ref, {**good, "artifact": link}) == "plan artifact must be an http or https link"
        )


def test_phase_ranges_without_headings():
    from scripts.swarm_ledger import plan_ranges

    one, two = {"id": "p1", "title": "Build"}, {"id": "p2", "title": "Ship"}
    assert plan_ranges.phase_lines("intro\nmore\n", [one]) == {"p1": "1-2"}
    assert refusal(plan_ranges.phase_lines, "", [one]) == "plan needs one heading for phase Build"
    assert refusal(plan_ranges.phase_lines, "# Build\n", [one, two]) == "plan needs one heading for phase Ship"
    assert refusal(plan_ranges.phase_lines, "# Build\n# Build\n", [one]) == "plan needs one heading for phase Build"


def test_an_indented_fence_hides_its_headings():
    from scripts.swarm_ledger import plan_ranges

    text = "  ```\n## Inside\n  ```\n## Out\n"
    assert [(n, level) for n, level, _ in plan_ranges.sections(text) if level] == [(4, 2)]


def test_headings_and_fences_follow_markdown():
    from scripts.swarm_ledger import plan_ranges

    lines = ["####### seven", "#tight", "##", "## Ship ##", "# a #b", "# #", "  ### Indented", "###### Six", "# Box X"]
    text = "\n".join([*lines, "``", "## After two ticks", "~~~ text", "## Hidden", "~~~", "## Shown"]) + "\n"
    assert [(n, level, title) for n, level, title in plan_ranges.sections(text) if level] == [
        (4, 2, "Ship"),
        (5, 1, "a #b"),
        (6, 1, ""),
        (8, 6, "Six"),
        (9, 1, "Box X"),
        (11, 2, "After two ticks"),
        (15, 2, "Shown"),
    ]


def test_a_level_one_heading_ends_a_slice_and_a_deeper_heading_does_not_set_its_level():
    assert lines_of("<!-- slice: a -->\nx\n# Next\ny\n", "a") == "1-2"
    assert lines_of("## Build\n<!-- slice: a -->\nAlpha\n### Detail\nmore\n", "a") == "2-5"


def test_stored_text_names_each_refusal(published):
    from scripts.swarm_ledger import plan_ranges

    state = core.sync(published)[0]
    ref = state["phases"][0]["plan_ref"]
    assert plan_ranges.stored_text(ref, state) == PLAN
    base, file_id = ref["artifact"].rsplit("/", 1)
    for link in (f"{base}/{file_id}/extra", ref["artifact"].replace("/artifacts/", "/media/")):
        message = refusal(plan_ranges.stored_text, {**ref, "artifact": link}, state)
        assert message == "plan artifact must name a stored ledger artifact"
    unmarked = {"artifacts": [{**state["artifacts"][0], "plan": False}]}
    for doc in ({}, unmarked):
        assert refusal(plan_ranges.stored_text, ref, doc) == "plan artifact is missing or is not marked as a plan"


def test_slice_tasks_of_a_missing_phase_or_without_a_slice_are_invalid():
    from scripts.swarm_ledger import plan_ranges

    doc = {"phases": [], "artifacts": [], "tasks": [{"id": "a", "plan_slice": "a"}, {"id": "b"}, {"id": "c"}]}
    assert plan_ranges.invalid_tasks({"phase": "gone"}, doc, ["a", "b"]) == ["a", "b"]


SLICED = "## Build\n<!-- slice: one -->\nStep\n"
SLICED_URL = "http://127.0.0.1:8765/artifacts/s/f1"


def read_sliced(slug: str, file_id: str) -> bytes:
    return {("s", "f1"): SLICED.encode()}[(slug, file_id)]


@pytest.mark.feature("plan-slice-task-plan-url")
def test_a_plan_task_without_a_phase_grades_a_slice_task_by_its_own_plan_url(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm_ledger import plan_ranges

    monkeypatch.setattr(ledger_artifacts, "read", read_sliced)
    task = {"id": "a", "plan_url": SLICED_URL, "plan_slice": "one", "plan_lines": "2-3"}
    doc = {"phases": [], "artifacts": [{"plan": True, "file": {"id": "f1"}}], "tasks": [task]}
    assert plan_ranges.invalid_tasks({"phase": ""}, doc, ["a"]) == []


@pytest.mark.feature("plan-slice-task-plan-url")
def test_a_phase_plan_url_grades_a_slice_task_without_its_own(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm_ledger import plan_ranges

    monkeypatch.setattr(ledger_artifacts, "read", read_sliced)
    tasks = [
        {"id": "a", "plan_slice": "one", "plan_lines": "2-3"},
        {"id": "b", "plan_url": None, "plan_slice": "one", "plan_lines": "2-3"},
    ]
    phase = {"id": "p1", "plan_url": SLICED_URL}
    doc = {"phases": [phase], "artifacts": [{"plan": True, "file": {"id": "f1"}}], "tasks": tasks}
    assert plan_ranges.invalid_tasks({"phase": "p1"}, doc, ["a", "b"]) == []


PHASE_PLAN = "## Build\n<!-- slice: one -->\nStep\n## Ship\n<!-- slice: one -->\nStep\n"
OWN = "## Own\n<!-- slice: own -->\nStep\n"
OWN_URL = "http://127.0.0.1:8765/artifacts/s/f2"
PHASE_ISSUE = "https://github.com/acme/app/issues/1"
OWN_ISSUE = "https://github.com/acme/app/issues/2"


def read_two_plans(slug: str, file_id: str) -> bytes:
    return {("s", "f1"): PHASE_PLAN.encode(), ("s", "f2"): OWN.encode()}[(slug, file_id)]


def two_plans(tasks: list[dict[str, str]]) -> dict[str, object]:
    phase = {"id": "p1", "plan_url": PHASE_ISSUE, "plan_ref": {"artifact": SLICED_URL, "lines": "1-3"}}
    plans = [
        {"id": "plan-a", "artifact": SLICED_URL, "url": PHASE_ISSUE},
        {"id": "plan-b", "artifact": OWN_URL, "url": OWN_ISSUE},
        {"id": "plan-c", "artifact": OWN_URL, "url": ""},
    ]
    artifacts = [{"plan": True, "file": {"id": "f1"}}, {"plan": True, "file": {"id": "f2"}}]
    return {"phases": [phase], "plans": plans, "artifacts": artifacts, "tasks": tasks}


@pytest.mark.feature("plan-slice-own-plan-before-phase-plan")
def test_a_phase_plan_reference_grades_a_slice_task_by_its_own_linked_plan(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm_ledger import plan_ranges

    monkeypatch.setattr(ledger_artifacts, "read", read_two_plans)
    tasks = [
        {"id": "b", "plan_url": OWN_ISSUE, "plan_slice": "own", "plan_lines": "2-3"},
        {"id": "c", "plan_url": OWN_URL, "plan_slice": "own", "plan_lines": "2-3"},
        {"id": "d", "plan_url": OWN_ISSUE, "plan_slice": "one", "plan_lines": "2-3"},
    ]
    assert plan_ranges.invalid_tasks({"phase": "p1"}, two_plans(tasks), ["b", "c", "d"]) == ["d"]


@pytest.mark.feature("plan-slice-own-plan-before-phase-plan")
def test_a_slice_task_on_the_phase_plan_or_an_unknown_link_keeps_the_phase_plan_reference(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.swarm_ledger import plan_ranges

    monkeypatch.setattr(ledger_artifacts, "read", read_two_plans)
    tasks = [
        {"id": "a", "plan_slice": "one", "plan_lines": "2-3"},
        {"id": "b", "plan_url": PHASE_ISSUE, "plan_slice": "one", "plan_lines": "2-3"},
        {"id": "c", "plan_url": SLICED_URL, "plan_slice": "one", "plan_lines": "2-3"},
        {"id": "d", "plan_url": "https://github.com/acme/app/issues/9", "plan_slice": "one", "plan_lines": "2-3"},
    ]
    assert plan_ranges.invalid_tasks({"phase": "p1"}, two_plans(tasks), ["a", "b", "c", "d"]) == []


MARKED = "## Build\n<!-- slice: one -->\n### A\n<!-- slice: two -->\n### B\n## Ship\n<!-- slice: three -->\n### C\n"


def test_slice_anchors_are_the_markers_inside_a_range():
    from scripts.swarm_ledger import plan_ranges

    assert plan_ranges.slice_anchors(MARKED, "1-5") == ["one", "two"]
    assert plan_ranges.slice_anchors(MARKED, "2-2") == ["one"]
    assert plan_ranges.slice_anchors(MARKED, "6-8") == ["three"]
    assert plan_ranges.slice_anchors(MARKED, "3-3") == []


@pytest.mark.parametrize(
    ("ranges", "repeated"),
    [
        ({"p1": "1-5", "p2": "6-8"}, ""),
        ({"p1": "1-5", "p2": "1-5"}, "one, two"),
        ({"p1": "1-3", "p2": "1-5"}, "one"),
    ],
)
def test_require_markers_refuses_a_slice_name_used_twice_across_phases(ranges, repeated):
    from scripts.swarm_ledger import plan_ranges

    if not repeated:
        assert plan_ranges.require_markers(MARKED, ranges) is None
        return
    with pytest.raises(ValueError) as raised:
        plan_ranges.require_markers(MARKED, ranges)
    assert str(raised.value) == f"each slice marker needs its own name across the plan's phases: {repeated}"
