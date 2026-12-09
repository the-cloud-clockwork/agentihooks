import hashlib
import json
import shutil
import zipfile
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import ci_dev_reuse
from scripts import ci_requeue_reuse as requeue

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
SELECT_OUTPUTS = {"key", "queued", "base", "source", "scope", "legs", "count", "sonar"}


def _record(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "tree": "tree-a",
        "inputs": {
            "base": "base-a",
            "grader": "grader-a",
            "workflow": "workflow-a",
            "day": "2026-12-08",
        },
        "reused": False,
    }
    base.update(overrides)
    return base


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_same_inputs_matches_when_tree_and_inputs_agree_and_the_earlier_run_did_not_reuse() -> None:
    assert requeue.same_inputs(_record(), _record())


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_same_inputs_refuses_a_different_tree() -> None:
    assert not requeue.same_inputs(_record(), _record(tree="tree-b"))


@pytest.mark.parametrize("key", ["workflow", "day", "dependencies", "python", "shards", "unknown"])
@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_same_inputs_refuses_a_different_input(key: str) -> None:
    current = _record()
    earlier = _record(inputs={**current["inputs"], key: "changed"})
    assert not requeue.same_inputs(current, earlier)


@pytest.mark.parametrize("key", ["base", "grader"])
@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_same_inputs_accepts_a_changed_identity_with_equivalent_tested_inputs(key: str) -> None:
    current = _record()
    earlier = _record(inputs={**current["inputs"], key: "changed"})
    assert requeue.same_inputs(current, earlier)


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_same_inputs_keeps_both_original_evidence_records_unchanged() -> None:
    current = _record()
    earlier = _record(inputs={**current["inputs"], "base": "base-b", "grader": "grader-b"})
    saved = json.loads(json.dumps([current, earlier]))
    assert requeue.same_inputs(current, earlier)
    assert [current, earlier] == saved


@pytest.mark.parametrize("key", ["workflow", "day"])
@pytest.mark.parametrize("side", ["current", "earlier", "both"])
@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_same_inputs_refuses_missing_effective_input(key: str, side: str) -> None:
    current = _record()
    earlier = _record(inputs=dict(current["inputs"]))
    if side in {"current", "both"}:
        current["inputs"].pop(key)
    if side in {"earlier", "both"}:
        earlier["inputs"].pop(key)
    assert not requeue.same_inputs(current, earlier)


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_same_inputs_preserves_unknown_effective_inputs() -> None:
    current = _record()
    current["inputs"]["future_resource"] = {"digest": "same", "enabled": True}
    earlier = _record(inputs={**current["inputs"], "base": "changed-base", "grader": "changed-grader"})
    assert requeue.same_inputs(current, earlier)
    earlier["inputs"]["future_resource"] = {"digest": "different", "enabled": True}
    assert not requeue.same_inputs(current, earlier)


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_same_inputs_refuses_an_earlier_run_that_itself_reused() -> None:
    assert not requeue.same_inputs(_record(), _record(reused=True))


def _split_folder(
    tmp_path: Path, plan: str = "queue_312=\n", durations: str = "abc123\n", collected: bytes = b"[]"
) -> Path:
    folder = tmp_path / "split"
    folder.mkdir()
    (folder / "queue-plan.txt").write_text(plan)
    (folder / "durations.sha256").write_text(durations)
    (folder / "collected.json").write_bytes(collected)
    return folder


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_plan_digests_hashes_the_plan_and_collection_and_reads_the_durations_hash(tmp_path: Path) -> None:
    folder = _split_folder(tmp_path)
    digests = requeue.plan_digests(folder)
    assert digests["plan"] == hashlib.sha256((folder / "queue-plan.txt").read_bytes()).hexdigest()
    assert digests["durations"] == "abc123"
    assert digests["collected"] == hashlib.sha256((folder / "collected.json").read_bytes()).hexdigest()


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_plan_digests_changes_when_the_plan_text_changes(tmp_path: Path) -> None:
    folder = _split_folder(tmp_path)
    before = requeue.plan_digests(folder)
    (folder / "queue-plan.txt").write_text('queue_312={"python-version":"3.12","shard":1}\n')
    after = requeue.plan_digests(folder)
    assert before["plan"] != after["plan"]
    assert before["durations"] == after["durations"]
    assert before["collected"] == after["collected"]


def _queue_plan(legs: tuple[int, ...]) -> str:
    plan = ",".join(json.dumps({"python-version": "3.12", "shard": leg}) for leg in legs)
    return f"queue_312={plan}\n"


def _passed_folder(tmp_path: Path, legs: tuple[int, ...] = (1, 2, 3), started: str = "2026-12-08T00:00:00Z") -> Path:
    folder = tmp_path / "run"
    folder.mkdir()
    jobs = [{"name": f"unit (3.12, {leg})", "conclusion": "success", "started_at": started} for leg in legs]
    (folder / "jobs.jsonl").write_text("".join(json.dumps(job) + "\n" for job in jobs))
    artifacts = [
        {"name": f"{kind}-3.12-{leg}", "expired": False, "created_at": started}
        for leg in legs
        for kind in requeue.KINDS
    ]
    (folder / "artifacts.jsonl").write_text("".join(json.dumps(item) + "\n" for item in artifacts))
    split = folder / "split"
    split.mkdir()
    (split / "queue-plan.txt").write_text(_queue_plan(legs))
    return folder


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_passed_legs_returns_every_leg_with_a_passed_job_and_fresh_artifacts(tmp_path: Path) -> None:
    folder = _passed_folder(tmp_path)
    assert requeue.passed_legs(folder) == [1, 2, 3]


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_passed_legs_drops_a_failed_job(tmp_path: Path) -> None:
    folder = _passed_folder(tmp_path)
    jobs = [json.loads(line) for line in (folder / "jobs.jsonl").read_text().splitlines()]
    jobs[1]["conclusion"] = "failure"
    (folder / "jobs.jsonl").write_text("".join(json.dumps(job) + "\n" for job in jobs))
    assert requeue.passed_legs(folder) == [1, 3]


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_passed_legs_drops_a_leg_missing_an_artifact(tmp_path: Path) -> None:
    folder = _passed_folder(tmp_path)
    items = [json.loads(line) for line in (folder / "artifacts.jsonl").read_text().splitlines()]
    (folder / "artifacts.jsonl").write_text(
        "".join(json.dumps(item) + "\n" for item in items if item["name"] != "coverage-3.12-2")
    )
    assert requeue.passed_legs(folder) == [1, 3]


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_passed_legs_drops_a_leg_whose_artifact_expired(tmp_path: Path) -> None:
    folder = _passed_folder(tmp_path)
    items = [json.loads(line) for line in (folder / "artifacts.jsonl").read_text().splitlines()]
    for item in items:
        if item["name"] == "flakes-3.12-2":
            item["expired"] = True
    (folder / "artifacts.jsonl").write_text("".join(json.dumps(item) + "\n" for item in items))
    assert requeue.passed_legs(folder) == [1, 3]


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_passed_legs_drops_a_leg_whose_artifact_predates_its_job(tmp_path: Path) -> None:
    folder = _passed_folder(tmp_path)
    items = [json.loads(line) for line in (folder / "artifacts.jsonl").read_text().splitlines()]
    for item in items:
        if item["name"] == "durations-3.12-2":
            item["created_at"] = "2026-12-07T23:00:00Z"
    (folder / "artifacts.jsonl").write_text("".join(json.dumps(item) + "\n" for item in items))
    assert requeue.passed_legs(folder) == [1, 3]


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_passed_legs_drops_a_leg_with_no_job_at_all(tmp_path: Path) -> None:
    folder = _passed_folder(tmp_path)
    jobs = [json.loads(line) for line in (folder / "jobs.jsonl").read_text().splitlines()]
    (folder / "jobs.jsonl").write_text(
        "".join(json.dumps(job) + "\n" for job in jobs if job["name"] != "unit (3.12, 2)")
    )
    assert requeue.passed_legs(folder) == [1, 3]


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_confirmed_returns_the_selection_when_digests_match(tmp_path: Path) -> None:
    folder = _split_folder(tmp_path)
    selection = {"run": 50, "legs": [1, 2], "digests": requeue.plan_digests(folder)}
    assert requeue.confirmed(selection, folder) == selection


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_confirmed_refuses_an_empty_selection(tmp_path: Path) -> None:
    folder = _split_folder(tmp_path)
    assert requeue.confirmed({}, folder) == {}


@pytest.mark.parametrize("key", ["plan", "durations", "collected"])
@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_confirmed_refuses_a_mismatched_digest(tmp_path: Path, key: str) -> None:
    folder = _split_folder(tmp_path)
    digests = requeue.plan_digests(folder)
    digests[key] = "mismatch"
    selection = {"run": 50, "legs": [1, 2], "digests": digests}
    assert requeue.confirmed(selection, folder) == {}


def _restored_leg(tmp_path: Path, leg: int = 3, durations_hash: str = "abc123\n") -> tuple[Path, Path]:
    restored = tmp_path / "restored"
    root = tmp_path / "root"
    root.mkdir()
    (root / "durations.sha256").write_text(durations_hash)
    for kind in requeue.KINDS:
        folder = restored / f"{kind}-3.12-{leg}"
        folder.mkdir(parents=True)
        if kind == "durations":
            (folder / "durations.json").write_text("{}")
            (folder / "durations.sha256").write_text(durations_hash)
        elif kind == "coverage":
            (folder / ".coverage").write_bytes(b"data")
        else:
            (folder / "flakes.jsonl").write_text("")
    return restored, root


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_adopt_leg_copies_every_kinds_files_flat_into_root_and_reports_complete(tmp_path: Path) -> None:
    restored, root = _restored_leg(tmp_path)
    assert requeue.adopt_leg(restored, 3, root) is True
    assert (root / "durations.json").is_file()
    assert (root / ".coverage").is_file()
    assert (root / "flakes.jsonl").is_file()


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_adopt_leg_refuses_a_missing_kind_and_copies_nothing(tmp_path: Path) -> None:
    restored, root = _restored_leg(tmp_path)
    shutil.rmtree(restored / "flakes-3.12-3")
    assert requeue.adopt_leg(restored, 3, root) is False
    assert not (root / "durations.json").exists()
    assert not (root / ".coverage").exists()


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_adopt_leg_refuses_a_durations_hash_mismatch_and_copies_nothing(tmp_path: Path) -> None:
    restored, root = _restored_leg(tmp_path)
    (restored / "durations-3.12-3" / "durations.sha256").write_text("different\n")
    assert requeue.adopt_leg(restored, 3, root) is False
    assert not (root / "durations.json").exists()


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
@pytest.mark.parametrize(
    "missing",
    [
        "durations-3.12-3/durations.json",
        "durations-3.12-3/durations.sha256",
        "coverage-3.12-3/.coverage",
        "flakes-3.12-3/flakes.jsonl",
    ],
)
def test_adopt_leg_refuses_when_one_required_file_is_missing_and_copies_nothing(tmp_path: Path, missing: str) -> None:
    restored, root = _restored_leg(tmp_path)
    (restored / missing).unlink()
    assert requeue.adopt_leg(restored, 3, root) is False
    assert not (root / "durations.json").exists()
    assert not (root / ".coverage").exists()
    assert not (root / "flakes.jsonl").exists()


def _zip(path: Path, files: dict[str, str]) -> None:
    with zipfile.ZipFile(path, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)


def _evidence_run(evidence: Path, run_id: int, legs: tuple[int, ...] = (1, 2)) -> None:
    folder = evidence / str(run_id)
    folder.mkdir(parents=True)
    started = "2026-12-08T00:00:00Z"
    jobs = [{"name": f"unit (3.12, {leg})", "conclusion": "success", "started_at": started} for leg in legs]
    (folder / "jobs.jsonl").write_text("".join(json.dumps(job) + "\n" for job in jobs))
    artifacts = [
        {"name": f"{kind}-3.12-{leg}", "expired": False, "created_at": started}
        for leg in legs
        for kind in requeue.KINDS
    ]
    (folder / "artifacts.jsonl").write_text("".join(json.dumps(item) + "\n" for item in artifacts))
    split = folder / "split"
    split.mkdir()
    (split / "queue-plan.txt").write_text(_queue_plan(legs))
    _zip(folder / "split.zip", {"durations.sha256": "abc123\n", "queue-plan.txt": _queue_plan(legs)})
    _zip(folder / "collected.zip", {"collected.json": "[]"})
    _zip(folder / "dev-durations.zip", {".test_durations": "{}"})


def _workflow_run(run_id: int, conclusion: str = "cancelled") -> dict[str, Any]:
    return {
        "id": run_id,
        "status": "completed",
        "conclusion": conclusion,
        "event": "merge_group",
        "path": ".github/workflows/test.yml",
    }


def _authenticated_queue_offer(tmp_path: Path) -> tuple[dict[str, Any], dict[str, Any], Path]:
    from datetime import UTC, datetime

    from scripts import ci_reuse

    _evidence_run(tmp_path, 50)
    folder = tmp_path / "50"
    source = _record(
        version=1,
        run=50,
        attempt=1,
        event="merge_group",
        commit="source-commit",
        grader="source-grader",
    )
    source["inputs"].update(
        day=datetime.now(UTC).date().isoformat(),
        dependencies="dependencies-a",
        python="3.12",
        shards=2,
    )
    _zip(folder / "proof.zip", {"provenance.json": json.dumps(source)})
    (folder / "reuse.log").write_text(f"2026-12-08T00:00:00Z required-tree-sha256={ci_reuse._digest(source)}\n")
    with (folder / "jobs.jsonl").open("a") as jobs:
        jobs.write(json.dumps({"name": "reuse", "conclusion": "success"}) + "\n")
    run = {**_workflow_run(50), "run_attempt": 1}
    (tmp_path / "runs.json").write_text(json.dumps({"workflow_runs": [run]}))
    current = {
        **source,
        "run": 100,
        "commit": "destination-commit",
        "grader": "destination-grader",
        "inputs": {**source["inputs"], "base": "base-b", "grader": "grader-b"},
    }
    return current, source, folder


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_authenticated_cross_base_queue_offer_is_confirmed_and_adopted_with_provenance(tmp_path: Path) -> None:
    current, source, folder = _authenticated_queue_offer(tmp_path)
    run = {**_workflow_run(50), "run_attempt": 1}
    assert ci_dev_reuse._record(tmp_path, run) == source
    selection = requeue.choose(tmp_path, current, 100)
    assert selection["run"] == 50
    assert selection["legs"] == [1, 2]
    assert selection["source"] == source
    assert selection["current"] == current
    plan = _split_folder(tmp_path, plan=_queue_plan((1, 2)))
    confirmed = requeue.confirmed(selection, plan)
    assert confirmed == selection
    assert confirmed["digests"] == requeue.plan_digests(folder / "split")
    restored, root = _restored_leg(tmp_path, leg=confirmed["legs"][0])
    assert requeue.adopt_leg(restored, confirmed["legs"][0], root)
    assert (root / ".coverage").read_bytes() == b"data"
    assert (root / "durations.json").read_text() == "{}"
    assert (root / "flakes.jsonl").read_text() == ""
    assert confirmed["source"]["inputs"]["base"] == "base-a"
    assert confirmed["current"]["inputs"]["base"] == "base-b"


@pytest.mark.parametrize("key", ["tree", "workflow", "dependencies", "day", "python", "shards"])
@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_authenticated_cross_base_offer_refuses_changed_tested_inputs(tmp_path: Path, key: str) -> None:
    current, _, _ = _authenticated_queue_offer(tmp_path)
    if key == "tree":
        current[key] = "different"
    else:
        current["inputs"][key] = "different"
    assert requeue.choose(tmp_path, current, 100) == {}


@pytest.mark.parametrize("damage", ["proof", "log", "attempt", "producer"])
@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_cross_base_offer_requires_authenticated_attempt_evidence(tmp_path: Path, damage: str) -> None:
    current, _, folder = _authenticated_queue_offer(tmp_path)
    if damage == "proof":
        (folder / "proof.zip").unlink()
    elif damage == "log":
        (folder / "reuse.log").write_text("untrusted")
    elif damage == "attempt":
        run = {**_workflow_run(50), "run_attempt": 2}
        (tmp_path / "runs.json").write_text(json.dumps({"workflow_runs": [run]}))
    else:
        jobs = (folder / "jobs.jsonl").read_text()
        (folder / "jobs.jsonl").write_text(jobs.replace('"name": "reuse"', '"name": "untrusted"'))
    assert requeue.choose(tmp_path, current, 100) == {}


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_choose_picks_a_cancelled_earlier_run_with_matching_inputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    current = _record()
    _evidence_run(tmp_path, 50)
    (tmp_path / "runs.json").write_text(json.dumps({"workflow_runs": [_workflow_run(50, "cancelled")]}))

    def fake_record(evidence: Path, run: dict[str, Any]) -> dict[str, Any]:
        assert evidence == tmp_path
        return current

    monkeypatch.setattr(ci_dev_reuse, "_record", fake_record)
    result = requeue.choose(tmp_path, current, 100)
    assert result["run"] == 50
    assert result["legs"] == [1, 2]
    assert result["digests"] == requeue.plan_digests(tmp_path / "50" / "split")


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_choose_skips_runs_at_or_above_its_own_id(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    current = _record()
    _evidence_run(tmp_path, 50)
    _evidence_run(tmp_path, 100)
    (tmp_path / "runs.json").write_text(json.dumps({"workflow_runs": [_workflow_run(50), _workflow_run(100)]}))

    def fake_record(evidence: Path, run: dict[str, Any]) -> dict[str, Any]:
        assert evidence == tmp_path
        return current

    monkeypatch.setattr(ci_dev_reuse, "_record", fake_record)
    result = requeue.choose(tmp_path, current, 100)
    assert result["run"] == 50


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_choose_prefers_the_newest_matching_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    current = _record()
    _evidence_run(tmp_path, 30, legs=(1,))
    _evidence_run(tmp_path, 50, legs=(1, 2))
    (tmp_path / "runs.json").write_text(json.dumps({"workflow_runs": [_workflow_run(30), _workflow_run(50)]}))

    def fake_record(evidence: Path, run: dict[str, Any]) -> dict[str, Any]:
        assert evidence == tmp_path
        return current

    monkeypatch.setattr(ci_dev_reuse, "_record", fake_record)
    result = requeue.choose(tmp_path, current, 100)
    assert result["run"] == 50


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_choose_skips_a_run_whose_record_is_unusable_and_keeps_looking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    current = _record()
    _evidence_run(tmp_path, 40)
    _evidence_run(tmp_path, 60)
    (tmp_path / "runs.json").write_text(json.dumps({"workflow_runs": [_workflow_run(40), _workflow_run(60)]}))

    def fake_record(evidence: Path, run: dict[str, Any]) -> dict[str, Any]:
        assert evidence == tmp_path
        if run["id"] == 60:
            raise ValueError("dependency day changed")
        return current

    monkeypatch.setattr(ci_dev_reuse, "_record", fake_record)
    result = requeue.choose(tmp_path, current, 100)
    assert result["run"] == 40
    assert "No requeue reuse from run 60: dependency day changed" in capsys.readouterr().out


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_choose_returns_empty_when_nothing_qualifies(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    current = _record()
    _evidence_run(tmp_path, 40)
    (tmp_path / "runs.json").write_text(json.dumps({"workflow_runs": [_workflow_run(40)]}))

    def fake_record(evidence: Path, run: dict[str, Any]) -> dict[str, Any]:
        assert evidence == tmp_path
        return _record(tree="different")

    monkeypatch.setattr(ci_dev_reuse, "_record", fake_record)
    assert requeue.choose(tmp_path, current, 100) == {}


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_choose_returns_empty_when_runs_json_is_missing(tmp_path: Path) -> None:
    assert requeue.choose(tmp_path, _record(), 100) == {}


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_choose_returns_empty_when_runs_json_is_not_json(tmp_path: Path) -> None:
    (tmp_path / "runs.json").write_text("not json")
    assert requeue.choose(tmp_path, _record(), 100) == {}


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
@pytest.mark.parametrize("archive", ["dev-durations.zip", "split.zip", "collected.zip"])
def test_choose_skips_a_run_whose_archive_is_missing_or_torn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, archive: str
) -> None:
    current = _record()
    _evidence_run(tmp_path, 40)
    _evidence_run(tmp_path, 60)
    (tmp_path / "60" / archive).write_bytes(b"torn")
    runs = [_workflow_run(40), _workflow_run(60)]
    (tmp_path / "runs.json").write_text(json.dumps({"workflow_runs": runs}))

    def fake_record(evidence: Path, run: dict[str, Any]) -> dict[str, Any]:
        assert evidence == tmp_path
        return current

    monkeypatch.setattr(ci_dev_reuse, "_record", fake_record)
    assert requeue.choose(tmp_path, current, 100)["run"] == 40
    (tmp_path / "40" / archive).unlink()
    assert requeue.choose(tmp_path, current, 100) == {}


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_split_marks_a_group_that_restores_legs() -> None:
    steps = _workflow_jobs()["split"]["steps"]
    names = [step.get("name") for step in steps]
    marker = steps[names.index("Mark the restored queue legs")]
    assert names.index("Confirm the requeue plan") < names.index("Mark the restored queue legs")
    assert marker["if"] == "github.event_name == 'merge_group' && steps.confirm-requeue-plan.outputs.run != ''"
    assert marker["with"]["name"] == "reused-queue-3.12"


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_the_requeue_evidence_is_fetched_with_the_protected_grader() -> None:
    steps = _workflow_jobs()["select"]["steps"]
    fetch = next(step for step in steps if step.get("name") == "Fetch earlier merge group evidence for a requeue")
    assert fetch["working-directory"] == "${{ github.workspace }}/provenance-grader"
    assert 'select(.name == "select" and .conclusion == "success")' in fetch["run"]


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_main_select_writes_the_chosen_run_and_extracts_its_dev_durations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    current = _record()
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    _evidence_run(evidence, 50)
    (evidence / "runs.json").write_text(json.dumps({"workflow_runs": [_workflow_run(50)]}))
    _zip(evidence / "50" / "dev-durations.zip", {".test_durations": "{}"})
    record_file = tmp_path / "record.json"
    record_file.write_text(json.dumps(current))
    out = tmp_path / "out"
    out.mkdir()

    def fake_record(evidence_path: Path, run: dict[str, Any]) -> dict[str, Any]:
        assert evidence_path == evidence
        return current

    monkeypatch.setattr(ci_dev_reuse, "_record", fake_record)
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    assert requeue.main(["select", str(evidence), str(record_file), "100", str(out)]) == 0
    selection = json.loads((out / "requeue.json").read_text())
    assert selection["run"] == 50
    assert (out / "dev-durations" / ".test_durations").is_file()
    assert (tmp_path / "output").read_text() == "run=50\n"


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_main_select_writes_an_empty_run_when_nothing_qualifies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    current = _record()
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    (evidence / "runs.json").write_text(json.dumps({"workflow_runs": []}))
    record_file = tmp_path / "record.json"
    record_file.write_text(json.dumps(current))
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    assert requeue.main(["select", str(evidence), str(record_file), "100", str(out)]) == 0
    assert json.loads((out / "requeue.json").read_text()) == {}
    assert (tmp_path / "output").read_text() == "run=\n"


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_main_plan_confirms_the_selection_and_writes_run_and_legs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _split_folder(tmp_path)
    selection = {"run": 50, "legs": [1, 2], "digests": requeue.plan_digests(root)}
    selection_file = tmp_path / "requeue.json"
    selection_file.write_text(json.dumps(selection))
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    assert requeue.main(["plan", str(selection_file), str(root)]) == 0
    lines = dict(line.split("=", 1) for line in (tmp_path / "output").read_text().splitlines())
    assert lines["run"] == "50"
    assert json.loads(lines["legs"]) == [1, 2]


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_main_plan_without_a_selection_file_writes_empty_outputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _split_folder(tmp_path)
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    assert requeue.main(["plan", str(tmp_path / "missing.json"), str(root)]) == 0
    assert (tmp_path / "output").read_text() == "run=\nlegs=[]\n"


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_main_adopt_writes_complete_true_when_every_file_matches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    restored, root = _restored_leg(tmp_path)
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    assert requeue.main(["adopt", "3", str(restored), str(root)]) == 0
    assert (tmp_path / "output").read_text() == "complete=true\n"


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_main_adopt_writes_complete_false_when_a_kind_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    restored, root = _restored_leg(tmp_path)
    shutil.rmtree(restored / "coverage-3.12-3")
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    assert requeue.main(["adopt", "3", str(restored), str(root)]) == 0
    assert (tmp_path / "output").read_text() == "complete=false\n"


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_main_without_arguments_reads_the_command_after_the_program_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    restored, root = _restored_leg(tmp_path)
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    monkeypatch.setattr(requeue.sys, "argv", ["ci_requeue_reuse", "adopt", "3", str(restored), str(root)])
    assert requeue.main() == 0
    assert (tmp_path / "output").read_text() == "complete=true\n"


def _workflow_jobs() -> dict[str, Any]:
    return yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_select_outputs_stay_the_same_set_as_today() -> None:
    jobs = _workflow_jobs()
    assert set(jobs["select"]["outputs"]) == SELECT_OUTPUTS


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_select_runs_the_requeue_selection() -> None:
    jobs = _workflow_jobs()
    assert any(
        step.get("run") and "-m scripts.ci_requeue_reuse select" in step["run"] for step in jobs["select"]["steps"]
    )


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_split_outputs_carry_the_requeue_choice() -> None:
    jobs = _workflow_jobs()
    assert "requeue" in jobs["split"]["outputs"]
    assert "restored" in jobs["split"]["outputs"]


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_the_leg_currency_step_runs_before_install_and_tests() -> None:
    steps = _workflow_jobs()["unit"]["steps"]
    names = [step.get("name") for step in steps]
    currency = names.index("Refuse an obsolete queue group before the heavy leg")
    setup = next(
        index for index, step in enumerate(steps) if str(step.get("uses", "")).startswith("actions/setup-python")
    )
    assert names.index("Check out the graded commit, attempt 2") < currency < setup < names.index("Run tests")
    checkouts = [step for step in steps if str(step.get("uses", "")).startswith("actions/checkout")]
    assert len(checkouts) == 2


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_the_leg_currency_step_runs_the_leg_order_entrypoint() -> None:
    steps = _workflow_jobs()["unit"]["steps"]
    step = next(step for step in steps if step.get("name") == "Refuse an obsolete queue group before the heavy leg")
    assert "python3 -m scripts.ci_queue_order leg" in step["run"]


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_the_adopt_step_runs_before_run_tests_and_calls_the_requeue_entrypoint() -> None:
    steps = _workflow_jobs()["unit"]["steps"]
    names = [step.get("name") for step in steps]
    assert "Adopt this leg's results from the requeued group" in names
    assert names.index("Adopt this leg's results from the requeued group") < names.index("Run tests")
    step = next(step for step in steps if step.get("name") == "Adopt this leg's results from the requeued group")
    assert "-m scripts.ci_requeue_reuse adopt" in step["run"]


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_run_tests_also_waits_on_leg_adoption() -> None:
    steps = _workflow_jobs()["unit"]["steps"]
    step = next(step for step in steps if step.get("name") == "Run tests")
    assert "steps.requeued.outputs.complete != 'true'" in step["if"]


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_every_merge_group_leg_still_runs_tests_when_split_publishes_no_restored_legs() -> None:
    steps = _workflow_jobs()["unit"]["steps"]
    step = next(step for step in steps if step.get("name") == "Run tests")
    assert step["if"].startswith("needs.split.outputs.source == ''")
