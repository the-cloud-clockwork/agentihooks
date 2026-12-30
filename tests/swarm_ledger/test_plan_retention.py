from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm_ledger import ledger_core as core
from scripts.swarm_ledger import ledger_publish, ledger_relay, plan_ranges
from tests.swarm_ledger import test_plan_kind
from tests.swarm_ledger.plan_slices import anchored
from tests.swarm_ledger.test_plan_kind import add
from tests.swarm_ledger.test_plan_publish import PLAN, ROLLOUT, cli, published

plan_ledger = test_plan_kind.plan_ledger

pytestmark = pytest.mark.feature("plan-revision-keeps-slices")

OLD = "# Original\n<!-- slice: first -->\n## First\nKeep this requirement whole.\n<!-- slice: second -->\n## Second\nKeep this other requirement too.\n"
FIRST = "<!-- slice: first -->\n## First\nKeep this requirement whole.\n"
SECOND = "## Second\nKeep this other requirement too.\n"


@pytest.fixture
def prior(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    doc = {
        "plans": [{"id": "old", "title": "Original", "artifact": "https://ledger/artifacts/proof/old"}],
        "phases": [{"id": "p1", "title": "Build", "plan": "plans/old"}],
        "tasks": [],
        "slices": [],
        "artifacts": [],
    }
    monkeypatch.setattr(plan_ranges, "stored_text", lambda *args, **kwargs: OLD)
    monkeypatch.setattr(ledger_relay, "verified", lambda *args, **kwargs: "")
    return doc


def refusal(doc: dict[str, Any], text: str, title: str = "Revision", phases: list[str] | None = None) -> str:
    from scripts.plans import retention

    return retention.revision_refusal(doc, text, title, ["p1"] if phases is None else phases, "planner@proof")


@pytest.mark.feature("plan-revision-keeps-slices")
def test_revision_names_every_dropped_slice_and_preserves_history(prior: dict[str, Any]) -> None:
    before = deepcopy(prior)
    message = refusal(prior, "# Revision\n<!-- slice: third -->\n## Third\nNew work.\n")
    assert "first" in message and "second" in message
    assert prior == before


@pytest.mark.parametrize("mode", ["phase", "title", "source"])
@pytest.mark.feature("plan-revision-keeps-slices")
def test_revision_finds_its_predecessor(prior: dict[str, Any], mode: str) -> None:
    text = "# Revision\n" + FIRST
    title, phases = "Revision", ["p1"]
    if mode == "title":
        title, phases = "Original", []
    if mode == "source":
        phases = []
        text = "<!-- source-plan: plans/old -->\n" + text
    assert "second" in refusal(prior, text, title, phases)


@pytest.mark.feature("plan-revision-keeps-slices")
def test_same_anchor_cannot_hide_a_shortened_requirement(prior: dict[str, Any]) -> None:
    assert "second" in refusal(prior, "# Revision\n" + FIRST + "<!-- slice: second -->\n## Second\n")


@pytest.mark.feature("plan-revision-keeps-slices")
def test_fold_accepts_the_whole_original_text(prior: dict[str, Any]) -> None:
    text = "# Revision\n<!-- fold: second -> first -->\n" + FIRST + SECOND.replace("## Second", "### Second")
    assert refusal(prior, text) == ""


@pytest.mark.feature("plan-revision-keeps-slices")
def test_fold_refuses_a_summary_of_the_original_text(prior: dict[str, Any]) -> None:
    text = "# Revision\n<!-- fold: second -> first -->\n" + FIRST + "Second requirement summarized.\n"
    assert "second" in refusal(prior, text)


@pytest.mark.feature("plan-revision-keeps-slices")
def test_cut_requires_recorded_operator_words(prior: dict[str, Any]) -> None:
    text = "# Revision\n<!-- cut: second | remove the second requirement -->\n" + FIRST
    assert "second" in refusal(prior, text)


@pytest.mark.feature("plan-revision-keeps-slices")
def test_verified_cut_is_accepted(prior: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    quote = "remove the second requirement"
    monkeypatch.setattr(ledger_relay, "verified", lambda by, words: words if words == quote else "")
    text = f"# Revision\n<!-- cut: plans/old#second | {quote} -->\n" + FIRST
    assert refusal(prior, text) == ""


@pytest.mark.feature("plan-revision-keeps-slices")
def test_a_disposition_in_a_code_example_does_not_count(prior: dict[str, Any]) -> None:
    text = "# Revision\n```markdown\n<!-- fold: second -> first -->\n```\n" + FIRST + SECOND
    assert "second" in refusal(prior, text)


@pytest.mark.feature("plan-revision-keeps-slices")
def test_first_publication_and_identical_rerun_pass(prior: dict[str, Any]) -> None:
    assert refusal({"plans": [], "phases": []}, "# New\n" + FIRST) == ""
    assert refusal(prior, OLD) == ""


@pytest.mark.feature("plan-revision-keeps-slices")
def test_publish_refuses_before_upload_or_issue_creation(
    plan_ledger: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    published(plan_ledger, tmp_path, monkeypatch)
    before = deepcopy(core.sync(plan_ledger)[0])
    path = tmp_path / "revision.md"
    path.write_text(ROLLOUT.replace("<!-- slice: second -->\n### Second\n\n", ""))
    uploads: list[str] = []
    monkeypatch.setattr(
        ledger_publish, "publish", lambda *args, **kwargs: uploads.append("published") or (PLAN, "issue")
    )
    with pytest.raises(SystemExit, match="second"):
        cli(monkeypatch, plan_ledger, "publish-plan", str(path), "--phase", "p1,p2")
    assert uploads == []
    assert core.sync(plan_ledger)[0] == before


@pytest.mark.parametrize("operator", [False, True])
@pytest.mark.feature("plan-revision-keeps-slices")
def test_phase_stays_open_until_every_slice_has_a_task(plan_ledger: str, operator: bool) -> None:
    anchored(plan_ledger, "first", "second")
    add(plan_ledger, "build", plan_slice="first")
    if operator:
        state, rejected = core.sync(plan_ledger, changes=[{"path": "phases/p1/done", "value": True}])
    else:
        state, rejected = core.sync(
            plan_ledger,
            ops=[{"op": "set", "id": "close-uncovered", "by": "planner", "path": "phases/p1/done", "value": True}],
        )
    assert rejected
    assert state["phases"][0]["done"] is False
    assert "second" in str(state["_meta"].get("warnings", []))
    add(plan_ledger, "finish", plan_slice="second")
    state, rejected = core.sync(plan_ledger, changes=[{"path": "phases/p1/done", "value": True}])
    assert rejected == []
    assert state["phases"][0]["done"] is True


@pytest.mark.feature("plan-revision-keeps-slices")
def test_unreadable_original_refuses_the_revision(prior: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    def unavailable(*args: Any, **kwargs: Any) -> str:
        raise OSError("artifact unavailable")

    monkeypatch.setattr(plan_ranges, "stored_text", unavailable)
    assert "old" in refusal(prior, "# Revision\n" + FIRST)


@pytest.mark.feature("plan-revision-keeps-slices")
def test_registered_heading_slices_are_checked_for_revision_and_closure(
    prior: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.plans import retention

    text = "# Original\n## legacy\nKeep this requirement whole.\n"
    prior["slices"] = [{"id": "old.legacy", "phase": "phases/p1", "anchor": "legacy", "lines": "2-3"}]
    monkeypatch.setattr(plan_ranges, "stored_text", lambda *args, **kwargs: text)
    assert "legacy" in refusal(prior, "# Revision\n" + FIRST)
    assert "legacy" in retention.phase_refusal(prior, prior["phases"][0], "planner")


@pytest.mark.feature("plan-revision-keeps-slices")
@pytest.mark.parametrize("missing", [False, True])
def test_phase_checks_only_its_own_registered_slices(
    prior: dict[str, Any], monkeypatch: pytest.MonkeyPatch, missing: bool
) -> None:
    from scripts.plans import retention

    text = "# Original\n## first\nKeep first.\n## second\nKeep second.\n"
    prior["phases"] = [
        {
            "id": "p1",
            "plan": "plans/old",
            "plan_ref": {"artifact": "https://ledger/artifacts/proof/old", "lines": "2-3"},
        },
        {
            "id": "p2",
            "plan": "plans/old",
            "plan_ref": {"artifact": "https://ledger/artifacts/proof/old", "lines": "4-5"},
        },
    ]
    prior["slices"] = [
        {"id": "old.first", "phase": "phases/p1", "anchor": "first"},
        {"id": "old.second", "phase": "phases/p2", "anchor": "second"},
    ]
    prior["tasks"] = [{"phase": "p2", "slice": "slices/old.second"}]
    if not missing:
        prior["tasks"].append({"phase": "p1", "slice": "slices/old.first"})
    monkeypatch.setattr(plan_ranges, "stored_text", lambda *args, **kwargs: text)
    expected = "phase p1 has uncovered plan slices: first" if missing else ""
    assert retention.phase_refusal(prior, prior["phases"][0], "planner") == expected
    assert retention.phase_refusal(prior, prior["phases"][1], "planner") == ""
    assert "old#second" in retention.revision_refusal(
        prior, "# Revision\n## first\nKeep first.\n", "Revision", ["p1"], "planner"
    )
    assert "old#first" in retention.revision_refusal(
        prior, "# Revision\n## second\nKeep second.\n", "Revision", ["p2"], "planner"
    )


@pytest.mark.feature("plan-revision-keeps-slices")
@pytest.mark.parametrize("phase", [None, ""])
def test_phase_keeps_registered_slices_without_a_phase(
    prior: dict[str, Any], monkeypatch: pytest.MonkeyPatch, phase: str | None
) -> None:
    from scripts.plans import retention

    text = "# Original\n## legacy\nKeep this requirement whole.\n"
    prior["slices"] = [{"id": "old.legacy", "anchor": "legacy"}]
    if phase is not None:
        prior["slices"][0]["phase"] = phase
    monkeypatch.setattr(plan_ranges, "stored_text", lambda *args, **kwargs: text)
    assert retention.phase_refusal(prior, prior["phases"][0], "planner") == "phase p1 has uncovered plan slices: legacy"
    prior["tasks"] = [{"phase": "p1", "slice": "slices/old.legacy"}]
    assert retention.phase_refusal(prior, prior["phases"][0], "planner") == ""


@pytest.mark.feature("plan-revision-keeps-slices")
def test_a_task_linked_to_another_plan_cannot_cover_the_phase_slice(prior: dict[str, Any]) -> None:
    from scripts.plans import retention

    prior["plans"].append({"id": "other", "title": "Other", "artifact": "https://ledger/artifacts/proof/other"})
    prior["tasks"] = [
        {"phase": "p1", "plan_slice": "first", "plan_url": "https://ledger/artifacts/proof/other"},
        {"phase": "p1", "plan_slice": "second"},
    ]
    assert "first" in retention.phase_refusal(prior, prior["phases"][0], "planner")


@pytest.mark.feature("plan-revision-keeps-slices")
def test_phase_accepts_a_verified_cut_but_refuses_an_unverified_one(
    prior: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.plans import retention

    prior["tasks"] = [{"phase": "p1", "plan_slice": "first"}]
    text = OLD + "<!-- cut: second | remove the second requirement -->\n"
    monkeypatch.setattr(plan_ranges, "stored_text", lambda *args, **kwargs: text)
    assert "second" in retention.phase_refusal(prior, prior["phases"][0], "planner")
    monkeypatch.setattr(ledger_relay, "verified", lambda by, words: words)
    assert retention.phase_refusal(prior, prior["phases"][0], "planner") == ""


@pytest.mark.feature("plan-revision-keeps-slices")
def test_operator_phase_cut_uses_the_swarms_recorded_words(plan_ledger: str, monkeypatch: pytest.MonkeyPatch) -> None:
    anchored(plan_ledger, "first", "second")
    add(plan_ledger, "build", plan_slice="first")
    text = "# Plan for p1\n<!-- slice: first -->\nStep first\n<!-- slice: second -->\nStep second\n"
    text += "<!-- cut: second | remove the second requirement -->\n"
    monkeypatch.setattr(plan_ranges, "stored_text", lambda *args, **kwargs: text)

    def recorded(by: str, quote: str) -> str:
        assert by == f"master@{plan_ledger}"
        return quote

    monkeypatch.setattr(ledger_relay, "verified", recorded)
    state, rejected = core.sync(plan_ledger, changes=[{"path": "phases/p1/done", "value": True}])
    assert rejected == []
    assert state["phases"][0]["done"] is True


@pytest.mark.feature("plan-revision-keeps-slices")
def test_retention_preserves_indentation_and_comments_in_code(
    prior: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    text = "# Original\n<!-- slice: first -->\n## First\n```python\nif True:\n    save()\n    # Keep this constraint\n```\n"
    monkeypatch.setattr(plan_ranges, "stored_text", lambda *args, **kwargs: text)
    assert refusal(prior, text.replace("    save()", "save()")) != ""
    assert refusal(prior, text.replace("    # Keep this constraint\n", "")) != ""
    assert refusal(prior, text) == ""
