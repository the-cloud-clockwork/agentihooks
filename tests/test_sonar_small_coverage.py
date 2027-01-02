"""The copy of a unit leg's coverage Sonar downloads: smaller than the leg's own upload, with the same merged reports."""

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from coverage import CoverageData

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[1]
COPY = "Copy the coverage without test contexts for Sonar"
UPLOAD = "Upload the small coverage for Sonar"
SOURCES = {
    "hooks/branchy.py": "def pick(flag):\n    if flag:\n        return 1\n    return 2\n",
    "scripts/plain.py": "one = 1\ntwo = 2\n",
    "scripts/empty.py": "",
    "scripts/reused.py": "kept = 1\n",
    "scripts/client.js": "export function visible(value) {\n  return `client-result-${value}`;\n}\n",
}
RAN = {
    "": {"hooks/branchy.py": [(-1, 1), (1, -1)], "scripts/empty.py": []},
    "tests/test_a.py::one|run": {"hooks/branchy.py": [(-1, 2), (2, 3), (3, -1)]},
    "tests/test_a.py::two|run": {"hooks/branchy.py": [(-1, 2), (2, 3), (3, -1)], "scripts/plain.py": [(-1, 1)]},
    "tests/test_b.py::three|run": {"scripts/plain.py": [(1, 2), (2, -1)]},
}
REUSED = {"tests/test_c.py::kept|run": {"scripts/reused.py": [(-1, 1), (1, -1)]}}


def _unit_steps() -> list[dict[str, Any]]:
    return yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]["unit"]["steps"]


def _step(name: str) -> dict[str, Any]:
    return next(step for step in _unit_steps() if step.get("name") == name)


def _record(path: Path, contexts: dict[str, dict[str, list[tuple[int, int]]]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = CoverageData(basename=str(path))
    for context, arcs in contexts.items():
        data.set_context(context)
        data.add_arcs(arcs)
        data.touch_files(arcs)
    data.write()


def _leg(folder: Path, reused: bool) -> None:
    """Lay out what a unit leg holds when it reaches its coverage uploads."""
    for name, text in SOURCES.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text)
    (folder / ".github").mkdir()
    (folder / ".github/coverage").symlink_to(ROOT / ".github/coverage")
    _record(folder / ".coverage", RAN)
    if reused:
        _record(folder / "reused-coverage/.coverage", REUSED)
    script = SOURCES["scripts/client.js"]
    ranges = [{"startOffset": 0, "endOffset": len(script), "count": 3}]
    (folder / "js-coverage/sources").mkdir(parents=True)
    (folder / "js-coverage/sources/s.js").write_text(script)
    result = [{"source": "s", "functions": [{"ranges": ranges}]}]
    for kind in ("node", "browser"):
        capture = json.dumps({"test": "tests/test_a.py::one (call)", "result": result})
        (folder / f"js-coverage/capture-{kind}-one.json").write_text(capture)
    (folder / "dep-inputs").mkdir()
    (folder / "dep-inputs/worker.jsonl").write_text("{}\n")


def _copy(folder: Path) -> None:
    done = subprocess.run(["bash", "-eo", "pipefail", "-c", _step(COPY)["run"]], cwd=folder, capture_output=True)
    assert done.returncode == 0, done.stderr.decode()


def _merged(leg: Path, artifact: Path, root: Path) -> tuple[bytes, bytes]:
    """Merge one downloaded artifact as the Sonar job does and return both reports."""
    for name in SOURCES:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(leg / name, root / name)
    shutil.copytree(artifact, root / ".coverage-shards/coverage-3.12-1")
    clock = root / "clock"
    clock.mkdir()
    (clock / "sitecustomize.py").write_text(
        "import coverage.xmlreport\nfrom types import SimpleNamespace\n"
        "coverage.xmlreport.time = SimpleNamespace(time=lambda: 1700000000)\n"
    )
    environment = {**os.environ, "PYTHONPATH": os.pathsep.join((str(clock), os.environ.get("PYTHONPATH", "")))}
    done = subprocess.run(
        ["bash", str(ROOT / ".github/coverage/combine.sh"), "--downloaded", "1"],
        cwd=root,
        env=environment,
        text=True,
        capture_output=True,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    report = (root / "coverage.xml").read_bytes().replace(str(root).encode(), b"ROOT")
    return report, (root / "lcov.info").read_bytes()


@pytest.mark.feature("sonar-takes-small-unit-coverage")
@pytest.mark.parametrize("reused", [True, False], ids=["with-reused-tests", "all-tests-ran"])
def test_the_small_copy_merges_into_the_same_reports_as_the_full_upload(tmp_path: Path, reused: bool) -> None:
    leg, full = tmp_path / "leg", tmp_path / "full"
    leg.mkdir()
    _leg(leg, reused)
    for name in _step("Upload coverage")["with"]["path"].split():
        source = leg / name
        if source.is_dir():
            shutil.copytree(source, full / name)
        elif source.exists():
            full.mkdir(exist_ok=True)
            shutil.copyfile(source, full / name)
    _copy(leg)
    small = leg / _step(UPLOAD)["with"]["path"]

    before = _merged(leg, full, tmp_path / "before")
    after = _merged(leg, small, tmp_path / "after")

    assert after == before
    assert b'condition-coverage="50% (1/2)"' in after[0]
    assert (b'filename="scripts/reused.py"' in after[0]) is reused
    assert b"DA:2,6" in after[1]


@pytest.mark.feature("sonar-takes-small-unit-coverage")
def test_the_small_copy_leaves_out_test_contexts_and_dependency_inputs(tmp_path: Path) -> None:
    _leg(tmp_path, reused=True)
    _copy(tmp_path)
    small = tmp_path / "sonar-coverage"
    assert {path.name for path in small.iterdir()} == {".coverage", "reused-coverage", "js-coverage"}
    for name in (".coverage", "reused-coverage/.coverage"):
        full, flat = CoverageData(basename=str(tmp_path / name)), CoverageData(basename=str(small / name))
        full.read()
        flat.read()
        assert full.measured_contexts() - {""}
        assert flat.measured_contexts() <= {""}
        assert flat.measured_files() == full.measured_files()
        for measured in full.measured_files():
            assert set(flat.arcs(measured) or []) == set(full.arcs(measured) or [])


@pytest.mark.feature("sonar-takes-small-unit-coverage")
def test_a_leg_uploads_the_small_copy_between_its_full_upload_and_its_flake_report() -> None:
    names = [step.get("name") for step in _unit_steps()]
    order = ["Check the coverage database", "Start the coverage upload", COPY, UPLOAD, "Upload the flake report"]
    assert [names.index(name) for name in order] == sorted(names.index(name) for name in order)
    copy, upload, full = _step(COPY), _step(UPLOAD), _step("Upload coverage")
    assert copy["if"] == upload["if"] == "matrix.python-version == '3.12' && github.event_name != 'merge_group'"
    assert upload["uses"] == "./.github/actions/retry-upload"
    assert upload["with"]["name"] == "sonar-coverage-${{ matrix.python-version }}-${{ matrix.shard }}"
    assert upload["with"]["include-hidden-files"] is True
    assert upload["with"]["if-no-files-found"] == "error"
    assert full["with"]["path"].split() == [".coverage", "js-coverage/", "dep-inputs/", "reused-coverage/"]
