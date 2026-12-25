from typing import Any

import pytest

from scripts.gates import intent
from scripts.swarm_ledger import plan_read
from tests.gates.test_intent import PR, chunk_classifier
from tests.swarm_ledger.test_plan_backfill_edges import context
from tests.swarm_ledger.test_plan_kind import add
from tests.swarm_ledger.test_plan_ranges import PLAN, plan_ledger, published  # noqa: F401

pytestmark = pytest.mark.unit

TABLE = (
    "# Plan\n"
    "## Build\n"
    "<!-- slice: table -->\n"
    "### Tasks\n"
    "| Task | Work |\n"
    "| --- | --- |\n"
    "| t1 | Cache the reads |\n"
    "| t2 | Batch the writes after t1 |\n"
    "| Drop the old index | Remove it after the batch lands |\n"
    "## Ship\n"
    "Other\n"
)
PADDED = (
    "# Plan\n"
    "## Intro\n" + "".join(f"Note {n}\n" for n in range(1, 11)) + "## Build\n"
    "<!-- slice: table -->\n"
    "### Tasks\n"
    "| Task | Work |\n"
    "| --- | --- |\n"
    "| t1 | Cache the reads, see [ship](#ship) |\n"
    "| t1 | Warm the cache |\n"
    "| t2 | Batch the writes after t1 |\n"
    "| t1 | Evict late |\n"
    "## Notes\n"
    "Keep it\n"
    '<a id="ship"></a>\n'
    "## Ship\n"
    "Other\n"
)
OWN = "# Own\nIntro\n<!-- slice: alpha -->\n## Alpha\nOwn\n<!-- slice: first -->\n## First\nMine\n"
PLANS = "https://github.com/acme/app/issues"
SHARED = (
    "plan slice first already belongs to open task a: give each task its own slice anchor, "
    "a <!-- slice: name --> line above its own row or section"
)


def row(task_id, title, **fields):
    return {
        "id": task_id,
        "title": title,
        "description": f"{title} as the plan row says.",
        "phase": "p1",
        "state": "open",
        "plan_slice": "table",
        "plan_lines": "3-9",
        **fields,
    }


def stored(tmp_path, monkeypatch, text, tasks):
    from scripts.swarm_ledger import HERE

    monkeypatch.syspath_prepend(str(HERE))
    from scripts.swarm_ledger import ledger_artifacts

    monkeypatch.setattr(ledger_artifacts.core, "LEDGER_DIR", tmp_path)
    file = ledger_artifacts.store("tables", "plan.md", text.encode())
    ref = {"artifact": f"http://127.0.0.1:8765/artifacts/tables/{file['id']}", "lines": "2-9"}
    phase = {"id": "p1", "title": "Build", "description": "Fast integration.", "plan_ref": ref}
    return {
        "overview": "Project intent",
        "artifacts": [{"plan": True, "file": file}],
        "phases": [phase],
        "tasks": tasks,
    }


@pytest.fixture
def table(tmp_path, monkeypatch):
    tasks = [row("t1", "Cache the reads"), row("t2", "Batch the writes"), row("t3", "Drop the old index")]
    return stored(tmp_path, monkeypatch, TABLE, tasks)


@pytest.fixture
def padded(tmp_path, monkeypatch):
    tasks = [row("t1", "Cache the reads", plan_lines="14-21"), row("t2", "Batch the writes", plan_lines="14-21")]
    return stored(tmp_path, monkeypatch, PADDED, tasks)


def task(doc, task_id):
    return next(t for t in doc["tasks"] if t["id"] == task_id)


def own_plan(slug: str, name: str, text: str = "") -> tuple[str, str]:
    from scripts.swarm_ledger import ledger_artifacts
    from scripts.swarm_ledger import ledger_core as core

    text = text or f"# Plan\n<!-- slice: {name} -->\nStep {name}\n"
    file = ledger_artifacts.store(slug, f"{name}.md", text.encode())
    issue, artifact = f"{PLANS}/{name}", f"http://127.0.0.1:8765/artifacts/{slug}/{file['id']}"
    stored = {"op": "artifact_add", "id": f"art-{name}", "by": "planner", "task": "", "title": name, "file": file}
    linked = {"op": "plan_add", "id": f"plan-{name}", "by": "planner", "plan": f"plan-{name}", "title": name}
    ops = [{**stored, "plan": True}, {**linked, "artifact": artifact, "url": issue}]
    for op in ops:
        core.check_op(op)
    assert core.sync(slug, ops=ops)[1] == []
    return issue, artifact


class TestRefusal:
    @pytest.mark.feature("plan-shared-slice")
    def test_adding_a_task_on_a_slice_another_open_task_holds_is_refused(self, published):  # noqa: F811
        assert add(published, "a", plan_slice="first")[1] == []
        state, rejected = add(published, "b", plan_slice="first")
        assert (rejected, state["_meta"]["warnings"]) == (["add-b"], [SHARED])
        assert not any(t["id"] == "b" for t in state["tasks"])

    @pytest.mark.feature("plan-shared-slice")
    def test_setting_a_task_onto_a_slice_another_open_task_holds_is_refused(self, published):  # noqa: F811
        from scripts.swarm_ledger import ledger_core as core

        add(published, "a", plan_slice="first")
        assert add(published, "b", plan_slice="second")[1] == []
        op = {"op": "task_update", "id": "move", "by": "planner", "item": "tasks/b", "fields": {"plan_slice": "first"}}
        core.check_op(op)
        state, rejected = core.sync(published, ops=[op])
        assert (rejected, state["_meta"]["warnings"]) == (["move"], [SHARED])
        assert (task(state, "b")["plan_slice"], task(state, "b")["plan_lines"]) == ("second", "7-9")

    def test_sharers_skip_done_tasks_and_members_of_the_same_group(self, table):
        table["tasks"][0]["group_members"] = ["t2"]
        table["tasks"][1]["merged_into"] = "t1"
        assert plan_read.sharers(table, task(table, "t1")) == ["t3"]
        assert plan_read.sharers(table, task(table, "t2")) == ["t3"]
        task(table, "t3")["state"] = "done"
        assert plan_read.sharers(table, task(table, "t1")) == []

    def test_resending_a_task_its_own_shared_slice_is_not_refused(self, table):
        from types import SimpleNamespace
        from typing import Any

        from scripts.swarm_ledger import ledger_tasks

        ctx: Any = SimpleNamespace(refused=[])
        op = {"item": "tasks/t1", "fields": {"plan_slice": "table"}}
        assert ledger_tasks._set_slice(table, op, ctx) is True
        assert ctx.refused == []

    def test_a_row_naming_another_task_after_its_first_cell_is_not_its_scope(self, table):
        assert plan_read.own_rows("| t2 | Batch the writes after t1 |\n", "8-8", task(table, "t1")) == []
        prose = "| Notes | Cache the reads before the batch |\n"
        assert plan_read.own_rows(prose, "8-8", task(table, "t1")) == []

    def test_the_refusal_names_every_open_task_holding_the_slice(self, table):
        from scripts.swarm_ledger import ledger_tasks

        assert ledger_tasks.shared_refusal(table, row("t4", "Rename the module")).startswith(
            "plan slice table already belongs to open task t1, t2, t3: give each task"
        )

    def test_a_ledger_without_tasks_has_no_sharers(self, table):
        assert plan_read.sharers({}, task(table, "t1")) == []

    def test_scope_is_the_first_run_of_rows_naming_the_task(self, padded):
        rows = [(18, "| t1 | Cache the reads, see [ship](#ship) |"), (19, "| t1 | Warm the cache |")]
        assert (
            plan_read.own_rows("".join(f"{r}\n" for r in PADDED.splitlines()[13:21]), "14-21", task(padded, "t1"))
            == rows
        )

    def test_a_listed_row_or_an_untitled_task_is_matched_by_its_id(self):
        assert plan_read.own_rows("- t1 cache the reads\n", "5-5", {"id": "t1"}) == [(5, "- t1 cache the reads")]
        assert plan_read.own_rows("| xxxx | Cache the reads |\n", "5-5", {"id": "t1"}) == []

    def test_a_line_outside_a_table_is_matched_by_its_whole_title(self):
        assert plan_read.own_rows("Drop index X\n", "5-5", {"id": "t9", "title": "Drop index X"}) == [
            (5, "Drop index X")
        ]

    def test_a_task_in_another_phase_or_on_other_lines_shares_nothing(self, table):
        task(table, "t2")["phase"] = "p2"
        task(table, "t3")["plan_lines"] = "9-9"
        assert plan_read.sharers(table, task(table, "t1")) == []

    @pytest.mark.feature("plan-shared-slice-own-document")
    def test_two_tasks_with_their_own_plans_of_equal_length_in_one_phase_are_both_added(
        self,
        published: str,  # noqa: F811
    ) -> None:
        (alpha, _), (beta, _) = own_plan(published, "alpha"), own_plan(published, "beta")
        assert add(published, "a", plan_url=alpha, plan_slice="alpha")[1] == []
        state, rejected = add(published, "b", plan_url=beta, plan_slice="beta")
        assert rejected == []
        assert [(t["id"], t["plan_url"], t["plan_lines"]) for t in state["tasks"]] == [
            ("a", alpha, "2-3"),
            ("b", beta, "2-3"),
        ]

    @pytest.mark.feature("plan-shared-slice-own-document")
    def test_two_own_plans_that_repeat_a_slice_name_of_the_phase_plan_on_its_lines_are_both_added(
        self,
        published: str,  # noqa: F811
    ) -> None:
        (alpha, _), (_, beta) = (own_plan(published, name, f"{PLAN}{name}\n") for name in ("alpha", "beta"))
        assert add(published, "phase", plan_slice="first")[1] == []
        assert add(published, "a", plan_url=alpha, plan_slice="first")[1] == []
        state, rejected = add(published, "b", plan_url=beta, plan_slice="first")
        assert rejected == []
        [held] = [f"slices/{row['id']}" for row in state["slices"] if row["anchor"] == "first"]
        assert {t["id"]: (t.get("slice", ""), t["plan_lines"]) for t in state["tasks"]} == {
            "phase": (held, "4-6"),
            "a": ("", "4-6"),
            "b": ("", "4-6"),
        }
        state, rejected = add(published, "c", plan_url=alpha, plan_slice="first")
        assert (rejected, state["_meta"]["warnings"]) == (["add-c"], [SHARED])

    @pytest.mark.feature("plan-shared-slice-own-document")
    def test_one_slice_of_an_own_plan_is_refused_whichever_link_of_the_plan_names_it(
        self,
        published: str,  # noqa: F811
    ) -> None:
        issue, artifact = own_plan(published, "alpha")
        assert add(published, "a", plan_url=issue, plan_slice="alpha")[1] == []
        state, rejected = add(published, "b", plan_url=artifact, plan_slice="alpha")
        assert (rejected, state["_meta"]["warnings"]) == (["add-b"], [SHARED.replace("first", "alpha")])

    @pytest.mark.feature("plan-shared-slice-own-document")
    def test_a_task_moved_to_a_newer_phase_plan_holds_its_slice_there_and_not_in_its_old_plan(self) -> None:
        doc = {
            "plans": [{"id": "old", "url": f"{PLANS}/old"}, {"id": "new", "url": f"{PLANS}/new"}],
            "phases": [{"id": "p1", "plan": "plans/new", "plan_url": f"{PLANS}/new"}],
            "tasks": [
                row("moved", "Moved", plan_url=f"{PLANS}/old", slice="slices/new.table"),
                row("linked", "Linked", plan_url=f"{PLANS}/new"),
                row("unlinked", "Unlinked"),
                row("stayed", "Stayed", plan_url=f"{PLANS}/old"),
            ],
        }
        assert plan_read.sharers(doc, task(doc, "moved")) == ["linked", "unlinked"]
        assert plan_read.sharers(doc, task(doc, "unlinked")) == ["moved", "linked"]
        assert plan_read.sharers(doc, task(doc, "stayed")) == []

    @pytest.mark.feature("plan-shared-slice-own-document")
    def test_a_phase_known_only_by_its_stored_plan_is_the_plan_a_task_link_names(self) -> None:
        doc = {
            "plans": [{"id": "old", "artifact": f"{PLANS}/old.md"}, {"id": "new", "artifact": f"{PLANS}/new.md"}],
            "phases": [{"id": "p1", "plan_ref": {"artifact": f"{PLANS}/new.md", "lines": "2-9"}}],
            "tasks": [
                row("linked", "Linked", plan_url=f"{PLANS}/new.md"),
                row("unlinked", "Unlinked"),
                row("other", "Other", plan_url=f"{PLANS}/old.md"),
            ],
        }
        assert plan_read.sharers(doc, task(doc, "linked")) == ["unlinked"]

    @pytest.mark.feature("plan-shared-slice-own-document")
    def test_setting_a_malformed_slice_with_a_plan_slice_is_refused_by_name(
        self,
        published: str,  # noqa: F811
    ) -> None:
        from scripts.swarm_ledger import ledger_core as core

        add(published, "a", plan_slice="first")
        add(published, "b", plan_slice="second")
        fields = {"plan_slice": "first", "slice": "bad"}
        op = {"op": "task_update", "id": "move", "by": "planner", "item": "tasks/b", "fields": fields}
        core.check_op(op)
        state, rejected = core.sync(published, ops=[op])
        assert (rejected, state["_meta"]["warnings"]) == (["move"], ["task b needs a slice as its parent, not bad"])


def relink(slug: str, **fields: str) -> tuple[dict[str, Any], list[str]]:
    from scripts.swarm_ledger import ledger_core as core

    op = {"op": "task_update", "id": "relink", "by": "planner", "item": "tasks/a", "fields": fields}
    core.check_op(op)
    state, rejected = core.sync(slug, ops=[op])
    return task(state, "a"), rejected


class TestRelink:
    @pytest.mark.feature("plan-shared-slice-own-document")
    @pytest.mark.parametrize("named", [{}, {"plan_slice": "alpha"}, {"plan_slice": "first"}])
    @pytest.mark.parametrize("link", [0, 1])
    @pytest.mark.parametrize("resent", [False, True])
    def test_a_task_linked_to_its_own_plan_later_drops_the_slice_record_of_its_phase_plan(
        self,
        published: str,  # noqa: F811
        link: int,
        resent: bool,
        named: dict[str, str],
    ) -> None:
        own = own_plan(published, "alpha", f"{PLAN}<!-- slice: alpha -->\n## Alpha\nOwn\n")[link]
        state, rejected = add(published, "a", plan_slice="first")
        held = task(state, "a")["slice"]
        assert (rejected, bool(held)) == ([], True)
        fields = {**named, "slice": held} if resent else named
        relinked, rejected = relink(published, plan_url=own, **fields)
        assert (rejected, relinked["plan_url"], relinked["slice"]) == ([], own, "")
        assert relinked["plan_slice"] == named.get("plan_slice", "first")

    @pytest.mark.feature("plan-shared-slice-own-document")
    def test_a_link_to_an_own_plan_gives_no_slice_record_the_same_write_names(
        self,
        published: str,  # noqa: F811
    ) -> None:
        issue, artifact = own_plan(published, "alpha", PLAN)
        state, _ = add(published, "a", plan_url=issue, plan_slice="first")
        [named] = [f"slices/{row['id']}" for row in state["slices"] if row["anchor"] == "first"]
        assert not task(state, "a").get("slice")
        relinked, rejected = relink(published, plan_url=artifact, slice=named)
        assert (rejected, relinked["plan_url"], relinked["slice"]) == ([], artifact, "")

    @pytest.mark.feature("plan-shared-slice-own-document")
    @pytest.mark.parametrize("unpublished", [False, True])
    def test_a_task_linked_to_its_phase_plan_or_to_no_published_plan_keeps_its_slice_record(
        self,
        published: str,  # noqa: F811
        unpublished: bool,
    ) -> None:
        own_plan(published, "alpha")
        state, _ = add(published, "a", plan_slice="first")
        held = task(state, "a")["slice"]
        link = f"{PLANS}/unpublished" if unpublished else state["plans"][0]["artifact"]
        assert f"plans/{state['plans'][0]['id']}" == state["phases"][0]["plan"]
        relinked, rejected = relink(published, plan_url=link)
        assert (rejected, relinked["plan_url"], relinked["slice"]) == ([], link, held)
        assert held

    @pytest.mark.feature("plan-shared-slice-own-document")
    @pytest.mark.parametrize("link", [0, 1])
    def test_a_link_to_another_plan_takes_the_lines_of_the_held_slice_in_that_plan(
        self,
        published: str,  # noqa: F811
        link: int,
    ) -> None:
        own = own_plan(published, "alpha", OWN)[link]
        state, _ = add(published, "a", plan_slice="first")
        assert task(state, "a")["plan_lines"] == "4-6"
        relinked, rejected = relink(published, plan_url=own)
        assert (rejected, relinked["plan_slice"], relinked["plan_lines"]) == ([], "first", "6-8")
        assert relinked["slice"] == ""

    @pytest.mark.feature("plan-shared-slice-own-document")
    @pytest.mark.parametrize("back", ["artifact", "cleared", "unpublished"])
    def test_a_link_back_to_the_phase_plan_gives_its_lines_and_its_slice_record(
        self,
        published: str,  # noqa: F811
        back: str,
    ) -> None:
        own, _ = own_plan(published, "alpha", OWN)
        state, _ = add(published, "a", plan_url=own, plan_slice="first")
        assert (task(state, "a")["plan_lines"], task(state, "a").get("slice")) == ("6-8", None)
        phase_plan = state["phases"][0]["plan"].removeprefix("plans/")
        links = {"artifact": state["phases"][0]["plan_ref"]["artifact"], "unpublished": f"{PLANS}/unpublished"}
        relinked, rejected = relink(published, plan_url=links.get(back, ""))
        assert (rejected, relinked["plan_slice"], relinked["plan_lines"]) == ([], "first", "4-6")
        assert relinked["slice"] == f"slices/{phase_plan}.first"

    @pytest.mark.feature("plan-shared-slice-own-document")
    def test_an_unpublished_link_gives_the_lines_of_a_phase_plan_known_only_by_its_link(
        self,
        published: str,  # noqa: F811
    ) -> None:
        from scripts.swarm_ledger import ledger_tasks

        own, _ = own_plan(published, "alpha", OWN)
        doc, _ = add(published, "a", plan_url=own, plan_slice="first")
        phase = doc["phases"][0]
        phase["plan_url"] = phase.pop("plan_ref")["artifact"]
        link = f"{PLANS}/unpublished"
        op = {"op": "task_update", "by": "planner", "item": "tasks/a", "fields": {"plan_url": link}}
        ctx = context()
        assert (ledger_tasks.apply(doc, op, ctx), ctx.refused) == (True, [])
        assert (task(doc, "a")["plan_url"], task(doc, "a")["plan_lines"]) == (link, "4-6")

    @pytest.mark.feature("plan-shared-slice-own-document")
    def test_a_link_to_a_plan_without_the_held_slice_is_refused_and_keeps_the_task(
        self,
        published: str,  # noqa: F811
    ) -> None:
        own, _ = own_plan(published, "alpha")
        state, _ = add(published, "a", plan_slice="first")
        assert relink(published, plan_url=own) == (task(state, "a"), ["relink"])

    @pytest.mark.feature("plan-shared-slice-own-document")
    def test_a_link_to_a_plan_whose_slice_another_open_task_holds_is_refused_and_keeps_the_task(
        self,
        published: str,  # noqa: F811
    ) -> None:
        own, _ = own_plan(published, "alpha", OWN)
        assert add(published, "b", plan_slice="first")[1] == []
        state, _ = add(published, "a", plan_url=own, plan_slice="first")
        assert relink(published, plan_url="") == (task(state, "a"), ["relink"])

    @pytest.mark.feature("plan-shared-slice-own-document")
    def test_a_link_that_names_its_slice_takes_the_lines_of_that_slice(
        self,
        published: str,  # noqa: F811
    ) -> None:
        own, _ = own_plan(published, "alpha", OWN)
        add(published, "a", plan_slice="first")
        relinked, rejected = relink(published, plan_url=own, plan_slice="alpha")
        assert (rejected, relinked["plan_slice"], relinked["plan_lines"]) == ([], "alpha", "3-5")
        assert relinked["slice"] == ""

    @pytest.mark.feature("plan-shared-slice-own-document")
    @pytest.mark.parametrize("back", ["artifact", "cleared", "unpublished"])
    def test_a_link_back_to_the_phase_plan_that_names_the_held_slice_gives_its_slice_record(
        self,
        published: str,  # noqa: F811
        back: str,
    ) -> None:
        own, _ = own_plan(published, "alpha", OWN)
        state, _ = add(published, "a", plan_url=own, plan_slice="first")
        phase_plan = state["phases"][0]["plan"].removeprefix("plans/")
        links = {"artifact": state["phases"][0]["plan_ref"]["artifact"], "unpublished": f"{PLANS}/unpublished"}
        relinked, rejected = relink(published, plan_url=links.get(back, ""), plan_slice="first")
        assert (rejected, relinked["plan_slice"], relinked["plan_lines"]) == ([], "first", "4-6")
        assert relinked.get("slice") == f"slices/{phase_plan}.first"

    @pytest.mark.feature("plan-shared-slice-own-document")
    @pytest.mark.parametrize("by_record", [False, True])
    def test_a_link_that_names_the_held_slice_is_refused_where_another_open_task_holds_it(
        self,
        published: str,  # noqa: F811
        by_record: bool,
    ) -> None:
        own, _ = own_plan(published, "alpha", OWN)
        state, _ = add(published, "b", plan_slice="first")
        named = {"slice": task(state, "b")["slice"]} if by_record else {"plan_slice": "first"}
        state, _ = add(published, "a", plan_url=own, plan_slice="first")
        assert relink(published, plan_url="", **named) == (task(state, "a"), ["relink"])


class TestIntent:
    def test_a_shared_table_slice_is_judged_only_on_the_row_naming_the_task(self, table):
        state = intent.state_of(table, task(table, "t2"), PR)
        assert (state["plan_lines"], state["plan_chunk"]) == ("8-8", "| t2 | Batch the writes after t1 |\n")
        assert intent.judge(state, decide=chunk_classifier()) == (
            "pass",
            "the phase can use it as delivered at probability 0.90, judged against plan lines 8-8; "
            "plan lines 3-9 are shared with tasks t1, t3; this task's scope is plan lines 8-8, the rows that name it",
        )

    def test_a_row_naming_the_task_title_is_its_scope(self, table):
        state = intent.state_of(table, task(table, "t3"), PR)
        assert (state["plan_lines"], state["plan_chunk"]) == (
            "9-9",
            "| Drop the old index | Remove it after the batch lands |\n",
        )

    def test_a_sharer_no_row_names_is_judged_on_its_task_text_and_says_so(self, table):
        table["tasks"].append(row("t4", "Rename the module"))
        state = intent.state_of(table, task(table, "t4"), PR)
        assert "plan_lines" not in state and "plan_chunk" not in state
        verdict, reason = intent.judge(state, decide=chunk_classifier())
        assert verdict == "pass"
        assert reason.endswith(
            "; plan lines 3-9 are shared with tasks t1, t2, t3, and no row names this task, so none of them is its scope"
        )

    def test_a_slice_one_open_task_holds_is_judged_whole(self, table):
        table["tasks"] = [table["tasks"][0]]
        state = intent.state_of(table, task(table, "t1"), PR)
        assert state["plan_lines"] == "3-9" and "shared_slice" not in state


class TestPlanRead:
    @pytest.mark.feature("plan-shared-slice")
    def test_plan_read_prints_the_task_row_as_scope_and_the_shared_slice_as_context(self, table):
        assert plan_read.read(table, "tables", "t1", None) == (
            "Scope: plan lines 3-9 are shared with tasks t2, t3; "
            "this task's scope is plan lines 7-7, the rows that name it.\n"
            "| t1 | Cache the reads |\n"
            "\nContext only, not scope:\n" + TABLE.replace("| t1 | Cache the reads |\n", "")
        )

    def test_plan_read_of_a_sharer_no_row_names_prints_its_description_as_scope(self, table):
        table["tasks"].append(row("t4", "Rename the module"))
        assert plan_read.read(table, "tables", "t4", None) == (
            "Scope: plan lines 3-9 are shared with tasks t1, t2, t3, and no row names this task, "
            "so none of them is its scope.\n"
            "Rename the module as the plan row says.\n"
            "\nContext only, not scope:\n" + TABLE
        )

    def test_plan_read_context_keeps_the_margin_and_skips_linked_sections_already_printed(self, padded):
        context = (
            "".join(f"Note {n}\n" for n in range(2, 11))
            + "## Build\n<!-- slice: table -->\n### Tasks\n| Task | Work |\n| --- | --- |\n"
            "| t2 | Batch the writes after t1 |\n| t1 | Evict late |\n## Notes\nKeep it\n"
            '<a id="ship"></a>\n## Ship\nOther\n'
        )
        assert plan_read.read(padded, "tables", "t1", None) == (
            "Scope: plan lines 14-21 are shared with tasks t2; "
            "this task's scope is plan lines 18-19, the rows that name it.\n"
            "| t1 | Cache the reads, see [ship](#ship) |\n| t1 | Warm the cache |\n"
            "\nContext only, not scope:\n" + context
        )

    def test_plan_read_context_ends_ten_lines_after_the_slice(self, tmp_path, monkeypatch):
        text = PADDED + "## End\n" + "".join(f"Tail {n}\n" for n in range(1, 9))
        tasks = [row("t1", "Cache the reads", plan_lines="14-21"), row("t2", "Batch the writes", plan_lines="14-21")]
        doc = stored(tmp_path, monkeypatch, text, tasks)
        assert plan_read.read(doc, "tables", "t1", None).endswith("## End\nTail 1\nTail 2\nTail 3\nTail 4\n")

    def test_plan_read_of_an_undescribed_sharer_no_row_names_prints_an_empty_scope(self, table):
        table["tasks"].append(row("t4", "Rename the module"))
        del table["tasks"][-1]["description"]
        assert plan_read.read(table, "tables", "t4", None) == (
            "Scope: plan lines 3-9 are shared with tasks t1, t2, t3, and no row names this task, "
            "so none of them is its scope.\n\n\nContext only, not scope:\n" + TABLE
        )

    def test_plan_read_of_a_slice_one_open_task_holds_prints_the_chunk(self, table):
        table["tasks"] = [table["tasks"][0]]
        assert plan_read.read(table, "tables", "t1", None) == TABLE
