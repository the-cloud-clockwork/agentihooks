"""The close of a landing that changed a conftest.py, on the tests that load it instead of read it as text."""

import io
import json
import subprocess
import zipfile
from typing import Any

import pytest

from scripts.feature_checks.tests_only_close import archive
from scripts.swarm import fresh_proof, github_reads, merge_queue
from tests.swarm.test_tests_only_proof import close, proof

__all__ = ["proof"]

FIXTURE, CHANGED = "tests/lifecycle/conftest.py", "tests/lifecycle/test_enforce.py"
EVICT, DEEP = "tests/lifecycle/test_evict.py", "tests/lifecycle/below/test_deep.py"
IMPORTER, OTHER = "tests/judge/test_cli.py", "tests/hub/test_a.py"
SCANNERS = (
    "tests/test_size_limits.py",
    "tests/test_locked_tests.py",
    "tests/test_import_time_writes.py",
    "tests/test_no_redis_client.py",
)
RECORDED = (
    "2027-01-02T09:10:05.6553559Z [gw3] [  0%] PASSED "
    "tests/lifecycle/test_worktrees.py::test_stale_worktree_is_acted_on_whatever_holds_it \n"
    "2027-01-02T09:10:05.6734521Z [gw2] [  0%] PASSED "
    "tests/lifecycle/test_evict.py::test_free_space_floor_evicts_across_repos_until_met \n"
)
OWN = f"[gw1] [ 50%] PASSED {CHANGED}::test_scratch_rm_removes_nested_worktrees_through_git\n"
Leg = tuple[list[str], str]


def passed(path: str) -> str:
    return f"[gw0] [100%] PASSED {path}::test_one\n"


def record() -> dict[str, Any]:
    """The record of a full round: the scanners read the fixture as text, the tests of its folder and one that imports
    it load it."""
    loading = (CHANGED, EVICT, DEEP, IMPORTER, "tests/lifecycle/test_worktrees.py")
    return {
        "units": [],
        "tests": {f"{path}::test_scan": {"units": [], "files": [FIXTURE]} for path in SCANNERS},
        "loaded": {**{path: [FIXTURE, path] for path in loading}, OTHER: [OTHER], SCANNERS[0]: None},
    }


def landed(proof: dict[str, Any], monkeypatch: pytest.MonkeyPatch, files: list[str], *legs: Leg) -> dict[str, Any]:
    """A landing of these files and one green dev run with these legs, each what it selected and its log; answers the
    record the close reads."""
    proof["files"] = [{"filename": path} for path in files]
    proof["run"]["event"] = "workflow_dispatch"
    manifest = record()
    proof["manifest"] = ("manifest", manifest)
    read = fresh_proof._read

    def answer(path: str) -> Any:
        if "/artifacts?" in path:
            names = [{"id": leg, "name": f"proof-reports-leg-{leg}-attempt-2"} for leg, _ in enumerate(legs, 1)]
            return {"artifacts": names, "total_count": len(legs)}
        if "/jobs?" in path:
            jobs = [{"id": leg, "name": f"tests leg {leg}", "conclusion": "success"} for leg, _ in enumerate(legs, 1)]
            return {"jobs": jobs, "total_count": len(legs)}
        return read(path)

    def download(reader: Any, path: str, *, deadline: Any) -> bytes:
        proof["downloads"].append(path)
        if "/tarball/" in path:
            return archive({})
        leg = int(path.split("/")[-2])
        report = {"leg": leg, "attempt": 2, "paths": legs[leg - 1][0], "items": 1, "counts": {"passed": 1}}
        packed = io.BytesIO()
        with zipfile.ZipFile(packed, "w") as content:
            content.writestr(f"focused-leg-{leg}.json", json.dumps(report))
        return packed.getvalue()

    def rest(caller: str, args: list[str], **options: Any) -> subprocess.CompletedProcess[Any]:
        proof["downloads"].append(args[1])
        return subprocess.CompletedProcess(args, 0, legs[int(args[1].split("/")[-2]) - 1][1])

    monkeypatch.setattr(fresh_proof, "_read", answer)
    monkeypatch.setattr(github_reads, "rest", rest)
    monkeypatch.setattr(merge_queue.GitHubSourceControl, "download", download)
    return manifest


def read_beside_reports(proof: dict[str, Any]) -> set[str]:
    return {path.partition("/o/r/")[2] for path in proof["downloads"] if "/artifacts/" not in path}


@pytest.mark.feature("close-counts-fixture-loaders")
def test_the_recorded_landing_closes_on_the_run_of_its_folder(
    proof: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Commits cdb9fc82a1 and 4183bd46e1 on run 53276423166: 860 tests of the folder passed, no scanner was selected."""
    landed(proof, monkeypatch, [FIXTURE, CHANGED], (["tests/lifecycle"], RECORDED + OWN))
    assert close() == ""


@pytest.mark.parametrize(
    ("selected", "log"),
    [
        (["tests/lifecycle"], RECORDED),
        ([EVICT], RECORDED),
        (["tests/hub", EVICT], passed(OTHER) + RECORDED),
        (["tests/lifecycle"], passed(DEEP)),
        ([IMPORTER], passed(IMPORTER)),
        ([EVICT], passed(EVICT) + f"SKIPPED {EVICT}::test_two\n"),
    ],
    ids=["folder", "file", "beside-others", "below", "importer", "another-case-skipped"],
)
@pytest.mark.feature("close-counts-fixture-loaders")
def test_a_fixture_alone_closes_on_a_passed_test_that_loads_it(
    proof: dict[str, Any], monkeypatch: pytest.MonkeyPatch, selected: list[str], log: str
) -> None:
    landed(proof, monkeypatch, [FIXTURE], (selected, log))
    assert close() == ""


@pytest.mark.parametrize(
    ("selected", "log"),
    [
        (["tests/hub"], passed(OTHER)),
        (["tests/lifecycle"], f"SKIPPED {EVICT}::test_one\n"),
        (["tests/lifecycle"], ""),
        (["tests/hub"], RECORDED),
        (["tests/lifecycle"], passed("tests/lifecycle/test_unrecorded.py")),
    ],
    ids=["elsewhere", "skipped", "nothing-ran", "not-selected", "unrecorded"],
)
@pytest.mark.feature("close-counts-fixture-loaders")
def test_a_fixture_no_passed_test_loads_stays_refused(
    proof: dict[str, Any], monkeypatch: pytest.MonkeyPatch, selected: list[str], log: str
) -> None:
    landed(proof, monkeypatch, [FIXTURE], (selected, log))
    assert f"needs a green dev run that executed {FIXTURE} before it closes" in close()


@pytest.mark.feature("close-counts-fixture-loaders")
@pytest.mark.parametrize("log", [RECORDED, passed(OTHER)], ids=["loaded", "not-loaded"])
def test_a_fixture_no_test_reads_as_text_closes_only_on_a_loader(
    proof: dict[str, Any], monkeypatch: pytest.MonkeyPatch, log: str
) -> None:
    landed(proof, monkeypatch, [FIXTURE], (["tests/lifecycle", "tests/hub"], log))["tests"].clear()
    assert (close() == "") is (log == RECORDED)


@pytest.mark.feature("close-counts-fixture-loaders")
def test_a_record_that_lists_no_loaded_files_proves_no_loader(
    proof: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    landed(proof, monkeypatch, [FIXTURE], (["tests/lifecycle"], RECORDED)).pop("loaded")
    assert FIXTURE in close()


@pytest.mark.parametrize("file", ["tests/lifecycle/data.json", "ci/check.py"])
@pytest.mark.feature("close-counts-fixture-loaders")
def test_another_file_still_needs_its_recorded_reader(
    proof: dict[str, Any], monkeypatch: pytest.MonkeyPatch, file: str
) -> None:
    manifest = landed(proof, monkeypatch, [file], (["tests/lifecycle"], RECORDED))
    manifest["tests"][f"{SCANNERS[0]}::test_scan"]["files"].append(file)
    manifest["loaded"][EVICT].append(file)
    assert close() != ""


@pytest.mark.feature("close-counts-fixture-loaders")
def test_a_selected_scanner_that_did_not_pass_still_holds_the_close(
    proof: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    log = RECORDED + f"SKIPPED {SCANNERS[0]}::test_scan\n"
    landed(proof, monkeypatch, [FIXTURE], (["tests/lifecycle", SCANNERS[0]], log))
    assert SCANNERS[0] in close()


@pytest.mark.feature("close-counts-fixture-loaders")
def test_a_close_that_passes_on_its_scanner_reads_no_other_log_and_no_archive(
    proof: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    landed(proof, monkeypatch, [FIXTURE], (["tests/lifecycle"], RECORDED), ([SCANNERS[0]], passed(SCANNERS[0])))
    assert close() == ""
    assert read_beside_reports(proof) == {"actions/jobs/2/logs"}


@pytest.mark.feature("close-counts-fixture-loaders")
def test_a_loader_is_looked_for_only_in_the_legs_that_selected_one_and_never_in_the_archive(
    proof: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    landed(proof, monkeypatch, [FIXTURE], (["tests/hub"], passed(OTHER)), (["tests/lifecycle"], RECORDED))
    assert close() == ""
    assert read_beside_reports(proof) == {"actions/jobs/2/logs"}
