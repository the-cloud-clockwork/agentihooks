import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest
import yaml
from coverage import CoverageData

from scripts import ci_budget
from tests.contracts.ci_tiers.test_workflow import enabled

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[1]


def test_sonar_uses_all_shards_without_running_tests_again() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())
    jobs = workflow["jobs"]
    scan = jobs["sonar"]
    assert scan["needs"] == [
        "select",
        "admission",
        "lab-authority",
        "unit",
        "unit-selected",
        "sonar-prepare",
    ]
    merge = next(step for step in scan["steps"] if step.get("name") == "Merge shard coverage")
    assert "pytest" not in merge["run"]
    assert "combine.sh" in merge["run"]
    assert set(merge["env"]) == {"SHARDS", "SCOPE", "SOURCE_PARSE_SOCKET"}
    assert merge["env"]["SOURCE_PARSE_SOCKET"] == "${{ steps.source-parse.outputs.socket }}"
    assert "sonar" in jobs["gate-required"]["needs"]
    assert not (ROOT / ".github/workflows/sonar-scan.yml").exists()


def test_sonar_sets_up_before_merging_coverage():
    steps = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]["sonar"]["steps"]
    names = [step.get("name") or step.get("uses") for step in steps]
    merge = names.index("Merge shard coverage")
    for setup in ("actions/checkout@v4", "actions/setup-python@v5", "Install coverage"):
        assert names.index(setup) < merge
    assert merge < names.index("Wait for the coverage merge") < names.index("SonarQube Scan")


def _sonar_steps() -> tuple[list[dict], list[str | None]]:
    steps = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]["sonar"]["steps"]
    return steps, [step.get("name") for step in steps]


def test_sonar_takes_each_shards_coverage_after_the_producers_finish() -> None:
    jobs = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]
    assert {"unit", "unit-selected"} <= set(jobs["sonar"]["needs"])
    steps, names = _sonar_steps()
    arrivals = steps[names.index("Take each shard's coverage as it lands")]
    assert arrivals["uses"] == "actions/github-script@v7"
    assert arrivals["with"]["github-token"] == "none"
    assert "process.env.ARRIVALS" in arrivals["with"]["script"]
    assert arrivals["continue-on-error"] is True
    assert arrivals["if"] == "needs.select.outputs.scope != 'none' && steps.source.outputs.test_only != 'true'"
    merge = steps[names.index("Merge shard coverage")]
    assert arrivals["env"] == {
        "SHARDS": merge["env"]["SHARDS"],
        "SCOPE": merge["env"]["SCOPE"],
        "ARRIVALS": "${{ github.workspace }}/.github/coverage/arrivals.py",
    }
    order = [
        "Install coverage",
        "Download prepared pull request coverage",
        "Verify prepared pull request coverage",
        "Take each shard's coverage as it lands",
        "Take each selected leg's latest branch coverage",
        "Merge shard coverage",
    ]
    assert [names.index(name) for name in order] == sorted(names.index(name) for name in order)
    patterns = [str((step.get("with") or {}).get("pattern", "")) for step in steps]
    assert not [pattern for pattern in patterns if "coverage-3.12" in pattern]


@pytest.mark.feature("dev-push-sonar-analyses-after-every-unit-leg")
def test_a_dev_push_analyses_sonar_only_after_every_unit_leg() -> None:
    jobs = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]
    sonar, after = jobs["sonar"], jobs["sonar-after-unit"]
    assert after["needs"] == ["select", "unit", "admission"]
    assert after["steps"] == sonar["steps"]
    shared = ("timeout-minutes", "outputs", "permissions")
    assert {key: after[key] for key in shared} == {key: sonar[key] for key in shared}
    assert after["env"] == {key: value for key, value in sonar["env"].items() if key != "SONAR_HAND_OFF"}
    assert "||" not in after["if"]
    select = SimpleNamespace(result="success", outputs=SimpleNamespace(sonar="", scope="full"))
    admission = SimpleNamespace(result="success")
    needs = {"select": select, "unit": SimpleNamespace(result="failure"), "admission": admission}
    events = ("push", "pull_request", "merge_group", "workflow_dispatch")
    assert [event for event in events if enabled(after["if"], event, needs)] == ["workflow_dispatch"]
    assert after["name"] == (
        "${{ github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/dev' && 'sonar' || 'sonar-after-unit' }}"
    )
    assert sonar["name"] == (
        "${{ github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/dev' && 'sonar hand off' || 'sonar' }}"
    )
    assert {key: ci_budget.BUDGETS[key] for key in ("sonar", "sonar-after-unit")} == {
        "sonar": 240,
        "sonar-after-unit": 570,
    }


@pytest.mark.feature("failed-selection-hides-no-other-check")
@pytest.mark.parametrize("name", ["sonar-after-unit", "dep-manifest"])
@pytest.mark.parametrize(("admitted", "expected"), [("success", True), ("failure", False), ("skipped", False)])
def test_a_gate_whose_selection_failed_still_runs_its_unit_readers(name: str, admitted: str, expected: bool) -> None:
    job = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"][name]
    needs = {
        "select": SimpleNamespace(result="failure", outputs=SimpleNamespace(sonar="", scope="")),
        "unit": SimpleNamespace(result="success"),
        "admission": SimpleNamespace(result=admitted),
    }
    assert {"unit", "admission"} <= set(job["needs"]) <= set(needs)
    assert enabled(job["if"], "workflow_dispatch", needs) is expected


@pytest.mark.feature("dev-push-sonar-analyses-after-every-unit-leg")
def test_sonar_hands_a_dev_push_off_without_checkout_or_evidence_upload() -> None:
    jobs = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]
    assert {"unit", "unit-selected"} <= set(jobs["sonar"]["needs"])
    assert (
        jobs["sonar"]["env"]["SONAR_HAND_OFF"]
        == "${{ github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/dev' }}"
    )
    steps, names = _sonar_steps()
    assert steps[0]["uses"] == "actions/checkout@v4"
    assert steps[0]["if"] == "env.SONAR_HAND_OFF != 'true'"
    upload = steps[names.index("Upload coverage and analysis evidence")]
    assert upload["if"] == "always() && env.SONAR_HAND_OFF != 'true'"


@pytest.mark.feature("sonar-dev-checkout-fetches-graded-history")
def test_a_dev_gate_analysis_fetches_only_the_history_of_the_graded_commit() -> None:
    steps, _ = _sonar_steps()
    checkout = steps[0]["with"]
    assert set(checkout) == {"ref", "fetch-depth"}
    assert checkout["ref"] == "${{ github.event.inputs.head || github.sha }}"
    depth = str(checkout["fetch-depth"])
    assert depth.endswith("&& 2147483647 || 0 }}")
    events = ("push", "pull_request", "merge_group", "workflow_dispatch")
    assert [event for event in events if enabled(depth, event, {})] == ["workflow_dispatch"]
    assert not enabled(depth, "workflow_dispatch", {}, ref="refs/heads/feature")


@pytest.mark.feature("dev-push-sonar-analyses-after-every-unit-leg")
def test_promotion_reads_the_dev_push_analysis_after_the_unit_legs() -> None:
    jobs = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]
    for name in ("promotion-ready", "promote"):
        job = jobs[name]
        assert {"sonar", "sonar-after-unit"} <= set(job["needs"])
        graded = {
            need: SimpleNamespace(result="success", outputs=SimpleNamespace(analysis="", promote="false"))
            for need in job["needs"]
        }
        assert not enabled(job["if"], "workflow_dispatch", graded)
        graded["sonar-after-unit"].outputs.analysis = "A1"
        assert enabled(job["if"], "workflow_dispatch", graded)


def test_the_coverage_wait_outlasts_its_own_deadline_inside_the_sonar_budget() -> None:
    spec = importlib.util.spec_from_file_location("sonar_arrivals", ROOT / ".github/coverage/arrivals.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    jobs = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]
    steps, names = _sonar_steps()
    expr = steps[names.index("Take each shard's coverage as it lands")]["timeout-minutes"]
    matched = re.fullmatch(
        r"\$\{\{ github\.event_name == 'push' && github\.ref == 'refs/heads/dev' && (\d+) \|\| (\d+) \}\}", expr
    )
    assert matched is not None
    push_minutes, pull_minutes = (int(value) for value in matched.groups())
    assert module.WAIT < pull_minutes * 60
    assert module.WAIT < push_minutes * 60
    sonar_matched = re.fullmatch(
        r"\$\{\{ github\.event_name == 'push' && github\.ref == 'refs/heads/dev' && (\d+) \|\| (\d+) \}\}",
        jobs["sonar"]["timeout-minutes"],
    )
    assert sonar_matched is not None
    sonar_push, sonar_pull = (int(value) for value in sonar_matched.groups())
    assert sonar_push - push_minutes >= 10
    assert sonar_pull - pull_minutes >= 10


@pytest.mark.feature("pr-sonar-acquires-runner-after-unit-coverage")
def test_pr_sonar_and_dev_analysis_both_stay_off_the_light_pool() -> None:
    classes = json.loads((ROOT / ".github/runner-classes.json").read_text())
    assert classes["test.yml/sonar"] == "standard"
    assert classes["test.yml/sonar-prepare"] == "standard"
    assert classes["test.yml/sonar-after-unit"] == "standard"


def test_a_shard_uploads_its_flake_report_after_its_coverage() -> None:
    jobs = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]
    unit = [step.get("name") for step in jobs["unit"]["steps"]]
    assert unit.index("Upload coverage") < unit.index("Record flaky tests") < unit.index("Upload the flake report")
    selected = [step.get("name") for step in jobs["unit-selected"]["steps"]]
    assert selected.index("Record flaky tests") < selected.index("Upload selected test records")
    upload = jobs["unit-selected"]["steps"][selected.index("Upload selected test records")]
    assert {".coverage", "flakes.jsonl"} <= set(upload["with"]["path"].split())


def test_combine_takes_each_report_flattened_as_it_landed(tmp_path: Path) -> None:
    shards = tmp_path / ".coverage-shards"
    for folder in ("coverage-3.12-1", "coverage-3.12-2", "branch-5/1-2"):
        (shards / folder).mkdir(parents=True)
        (shards / folder / ".coverage").write_text("x")
    (shards / "coverage-3.12-1/flat-.coverage").write_text("flat one")
    (shards / "coverage-3.12-2/flat-.coverage").write_text("")
    (shards / "branch-5/1-2/flat-.coverage").write_text("flat carried")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "calls.txt"
    (bin_dir / "python").write_text(
        f'#!/usr/bin/env bash\necho "$*" >> {calls}\n'
        'if [[ "$3" == combine ]]; then for data in "${@:5}"; do cat "$data"; echo; done >> ' + f"{calls}; fi\n"
    )
    (bin_dir / "python").chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}
    result = subprocess.run(
        ["bash", str(ROOT / ".github/coverage/combine.sh"), "--downloaded", "2"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    lines = calls.read_text().splitlines()
    flattened = [line.split()[1] for line in lines if "flatten.py" in line]
    assert flattened == [".coverage-shards/coverage-3.12-2/.coverage"]
    assert "flat one" in lines and "flat carried" in lines
    assert sorted(shards.rglob("flat-*")) == [shards / "coverage-3.12-2/flat-.coverage"]


def test_coverage_options_measure_hooks_and_scripts_on_one_interpreter():
    workflow = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())
    steps = workflow["jobs"]["unit"]["steps"]
    run = next(step for step in steps if step.get("name") == "Run tests")
    options = run["env"]["PYTEST_ADDOPTS"]
    assert "matrix.python-version == '3.12'" in options
    assert "--cov=hooks" in options
    assert "--cov=scripts" in options
    assert "-p no:pytest_cov" not in run["run"]
    upload = next(step for step in steps if step.get("name") == "Upload coverage")
    assert "matrix.python-version == '3.12'" in upload["if"]
    assert upload["with"]["include-hidden-files"] is True
    assert upload["with"]["if-no-files-found"] == "error"
    properties = (ROOT / "sonar-project.properties").read_text()
    assert "sonar.coverage.exclusions=scripts/**" not in properties


def test_missing_shard_coverage_is_red(tmp_path):
    for shard in (1, 2, 3):
        folder = tmp_path / ".coverage-shards" / f"coverage-3.12-{shard}"
        folder.mkdir(parents=True)
        (folder / ".coverage").write_text("plant")
    result = subprocess.run(
        ["bash", str(ROOT / ".github/coverage/combine.sh"), "--downloaded", "4"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "Missing coverage for shard 4" in result.stdout


@pytest.mark.feature("sonar-security-without-coverage")
def test_the_merge_names_every_missing_shard_with_its_own_exit_code(tmp_path: Path) -> None:
    folder = tmp_path / ".coverage-shards/coverage-3.12-2"
    folder.mkdir(parents=True)
    (folder / ".coverage").write_text("held")
    result = subprocess.run(
        ["bash", str(ROOT / ".github/coverage/combine.sh"), "--downloaded", "4"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 5
    assert result.stdout.splitlines() == [f"::error::Missing coverage for shard {shard}" for shard in (1, 3, 4)]


@pytest.mark.parametrize("args", [["42", "8"], []], ids=["run-id", "no-arguments"])
def test_combine_refuses_anything_but_downloaded_coverage(tmp_path, args):
    result = subprocess.run(
        ["bash", str(ROOT / ".github/coverage/combine.sh"), *args],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 2
    assert "::error::Usage: combine.sh --downloaded <shards>" in result.stdout
    assert not (tmp_path / "coverage.xml").exists()


def test_combined_coverage_keeps_hits_from_every_shard_and_both_packages(tmp_path):
    for package in ("hooks", "scripts"):
        (tmp_path / package).mkdir()
        for shard in range(1, 5):
            (tmp_path / package / f"part_{shard}.py").write_text("value = 1\n")
    generator = """
import runpy
import sys
from coverage import Coverage
from pathlib import Path
for shard in range(1, 5):
    folder = Path('.coverage-shards') / f'coverage-3.12-{shard}'
    folder.mkdir(parents=True)
    cov = Coverage(data_file=str(folder / '.coverage'), config_file=sys.argv[1])
    cov.start()
    for package in ('hooks', 'scripts'):
        runpy.run_path(f'{package}/part_{shard}.py')
    cov.stop()
    cov.save()
(folder / 'js-coverage').mkdir()
(folder / 'js-coverage' / 'sources').mkdir(parents=True)
(folder / 'js-coverage' / 'sources' / 's.js').write_text('void 0;\\n')
for kind in ('node', 'browser'):
    (folder / 'js-coverage' / f'capture-{kind}-1.json').write_text('{"result": [{"source": "s", "functions": [{"ranges": [{"startOffset": 0, "endOffset": 7, "count": 1}]}]}]}')
"""
    subprocess.run(
        [sys.executable, "-c", generator, str(ROOT / ".github/coverage/coverage.ini")],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    result = subprocess.run(
        ["bash", str(ROOT / ".github/coverage/combine.sh"), "--downloaded", "4"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "TOTAL" in result.stdout
    report = ET.parse(tmp_path / "coverage.xml")
    classes = report.findall(".//class")
    assert {node.attrib["filename"] for node in classes} == {
        f"{package}/part_{shard}.py" for package in ("hooks", "scripts") for shard in range(1, 5)
    }
    assert all(int(line.attrib["hits"]) > 0 for line in report.findall(".//line"))
    assert (tmp_path / "lcov.info").exists()


def test_the_merge_drops_per_test_contexts_and_reports_every_arc_they_held(tmp_path):
    (tmp_path / "hooks").mkdir()
    (tmp_path / "hooks/branchy.py").write_text("def pick(flag):\n    if flag:\n        return 1\n    return 2\n")
    (tmp_path / "hooks/never.py").write_text("value = 1\n")
    (tmp_path / "hooks/__init__.py").write_text("")
    generator = """
import sys
from coverage import Coverage
from pathlib import Path
sys.path.insert(0, '.')
for shard, flags in ((1, (True,)), (2, (False, True))):
    folder = Path('.coverage-shards') / f'coverage-3.12-{shard}'
    folder.mkdir(parents=True)
    cov = Coverage(data_file=str(folder / '.coverage'), config_file=sys.argv[1])
    cov.start()
    import hooks.branchy
    for number, flag in enumerate(flags):
        cov.switch_context(f'tests/test_{shard}.py::test_{number}|run')
        hooks.branchy.pick(flag)
    cov.stop()
    cov.save()
    del sys.modules['hooks.branchy']
(folder / 'js-coverage' / 'sources').mkdir(parents=True)
(folder / 'js-coverage' / 'sources' / 's.js').write_text('void 0;\\n')
for kind in ('node', 'browser'):
    (folder / 'js-coverage' / f'capture-{kind}-1.json').write_text('{"result": [{"source": "s", "functions": [{"ranges": [{"startOffset": 0, "endOffset": 7, "count": 1}]}]}]}')
"""
    config = str(ROOT / ".github/coverage/coverage.ini")
    subprocess.run([sys.executable, "-c", generator, config], cwd=tmp_path, check=True, capture_output=True)
    shards = [f".coverage-shards/coverage-3.12-{shard}/.coverage" for shard in (1, 2)]
    expected = [sys.executable, "-m", "coverage"]
    subprocess.run(
        [*expected, "combine", f"--rcfile={config}", "--keep", "--data-file=expected", *shards],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [*expected, "xml", f"--rcfile={config}", "--data-file=expected", "-o", "expected.xml"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    result = subprocess.run(
        ["bash", str(ROOT / ".github/coverage/combine.sh"), "--downloaded", "2"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr

    def lines(path):
        return {
            (node.attrib["filename"], line.attrib["number"], line.attrib["hits"], line.attrib.get("condition-coverage"))
            for node in ET.parse(tmp_path / path).findall(".//class")
            for line in node.findall(".//line")
        }

    assert lines("coverage.xml") == lines("expected.xml")
    assert ("hooks/branchy.py", "2", "1", "100% (2/2)") in lines("coverage.xml")
    assert ("hooks/never.py", "1", "0", None) in lines("coverage.xml")
    merged = CoverageData(basename=str(tmp_path / ".coverage"))
    merged.read()
    assert merged.measured_contexts() == {""}
    for shard in shards:
        kept = CoverageData(basename=str(tmp_path / shard))
        kept.read()
        assert len(kept.measured_contexts()) > 1


_RENDEZVOUS = """
import sys
import time
from pathlib import Path

def meet(mine, theirs, failure):
    Path(mine).touch()
    deadline = time.monotonic() + 5
    while not Path(theirs).exists():
        if time.monotonic() > deadline:
            sys.exit(failure)
        time.sleep(0.05)
"""


def _stubbed_combine_tree(
    tmp_path: Path, lcov_exit: int = 0, xml_exit: int = 0, lcov_late: int = 0, parts: int = 1
) -> subprocess.CompletedProcess[str]:
    shutil.copytree(ROOT / ".github/coverage", tmp_path / ".github/coverage")
    (tmp_path / ".github/coverage/flatten.py").write_text(
        "import shutil, sys\nshutil.copyfile(sys.argv[1], sys.argv[2])\n"
    )
    for shard in range(1, 3):
        report = tmp_path / ".coverage-shards" / f"coverage-3.12-{shard}" / ".coverage"
        report.parent.mkdir(parents=True)
        report.write_text("data")
    measured = CoverageData(basename=str(tmp_path / ".coverage"))
    for folder in range(parts):
        (tmp_path / f"folder{folder}").mkdir()
        (tmp_path / f"folder{folder}/part.py").write_text("value = 1\n")
        measured.add_lines({f"folder{folder}/part.py": [1]})
    measured.write()
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/ci_cpu_quota.py").write_text("print(4)\n")
    (tmp_path / "coverage").mkdir()
    (tmp_path / "coverage/__init__.py").write_text("")
    (tmp_path / "coverage/__main__.py").write_text(
        _RENDEZVOUS
        + f"""
if sys.argv[1] == "xml":
    import gc
    out = Path(sys.argv[sys.argv.index("-o") + 1])
    Path(f"{{out.stem}}.collector").write_text(str(gc.isenabled()))
    meet("xml.started", "lcov.started", "the JS conversion never ran beside the XML")
    Path(f"{{out}}.part").touch()
    deadline = time.monotonic() + 5
    while len(list(out.parent.glob("*.part"))) < {parts}:
        if time.monotonic() > deadline:
            sys.exit("the XML parts never ran beside each other")
        time.sleep(0.05)
    if {xml_exit}:
        sys.exit({xml_exit})
    out.write_text('<coverage lines-valid="1" lines-covered="1" branches-valid="0" branches-covered="0"><packages/></coverage>')
elif sys.argv[1] == "report":
    print("TOTAL")
"""
    )
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/js_lcov.py").write_text(
        _RENDEZVOUS
        + f"""
meet("lcov.started", "xml.started", "the XML never ran beside the JS conversion")
time.sleep({lcov_late})
Path("lcov.info").write_text("")
sys.exit({lcov_exit})
"""
    )
    return subprocess.run(
        ["bash", str(tmp_path / ".github/coverage/combine.sh"), "--downloaded", "2"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_the_js_conversion_runs_beside_the_python_coverage_xml(tmp_path):
    result = _stubbed_combine_tree(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / "coverage.xml").exists()
    assert (tmp_path / "lcov.info").exists()
    assert "TOTAL" in result.stdout


def test_a_failed_js_conversion_fails_the_merge(tmp_path):
    result = _stubbed_combine_tree(tmp_path, lcov_exit=3)
    assert result.returncode == 3, result.stdout + result.stderr
    assert (tmp_path / "coverage.xml").exists()


def test_a_failed_python_xml_fails_the_merge_and_stops_the_js_conversion(tmp_path):
    result = _stubbed_combine_tree(tmp_path, xml_exit=4, lcov_late=2)
    assert result.returncode == 4, result.stdout + result.stderr
    assert not (tmp_path / "coverage.xml").exists()
    time.sleep(3)
    assert not (tmp_path / "lcov.info").exists()


def test_the_python_coverage_xml_runs_in_parts_beside_each_other(tmp_path: Path) -> None:
    result = _stubbed_combine_tree(tmp_path, parts=2)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "from 2 parts" in result.stdout
    assert ET.parse(tmp_path / "coverage.xml").getroot().get("lines-valid") == "2"


@pytest.mark.feature("sonar-coverage-xml-parts-without-garbage-collector")
def test_a_failed_coverage_xml_part_fails_the_merge_with_its_code(tmp_path: Path) -> None:
    result = _stubbed_combine_tree(tmp_path, xml_exit=5, parts=2)
    assert result.returncode == 5, result.stdout + result.stderr
    assert not (tmp_path / "coverage.xml").exists()


@pytest.mark.feature("sonar-coverage-xml-parts-without-garbage-collector")
def test_each_coverage_xml_part_runs_without_the_cyclic_garbage_collector(tmp_path: Path) -> None:
    result = _stubbed_combine_tree(tmp_path, parts=2)
    assert result.returncode == 0, result.stdout + result.stderr
    assert sorted(path.read_text() for path in tmp_path.glob("*.collector")) == ["False", "False"]


def _xml_shape(path: Path) -> tuple[dict[str, str], list[str | None], list[object]]:
    root = ET.parse(path).getroot()
    packages: list[object] = [
        (
            package.attrib,
            [(node.attrib, [line.attrib for line in node.iter("line")]) for node in package.iter("class")],
        )
        for package in root.iter("package")
    ]
    head = {key: value for key, value in root.attrib.items() if key != "timestamp"}
    return head, [source.text for source in root.iter("source")], packages


@pytest.mark.feature("sonar-coverage-xml-parts-without-garbage-collector")
def test_the_parallel_coverage_xml_equals_the_single_report_across_packages(tmp_path: Path) -> None:
    sources = {
        "hooks/__init__.py": "",
        "hooks/pick.py": "def pick(flag):\n    if flag:\n        return 1\n    return 2\n",
        "hooks/memory/__init__.py": "",
        "hooks/memory/value.py": "value = 1\n",
        "scripts/__init__.py": "",
        "scripts/never.py": "def never():\n    return 3\n",
        "scripts/swarm/__init__.py": "",
        "scripts/swarm/loop.py": "for item in range(2):\n    value = item\n",
    }
    for name, text in sources.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    generator = """
import runpy
import sys
from coverage import Coverage
cov = Coverage(config_file=sys.argv[1])
cov.start()
runpy.run_path('hooks/pick.py')['pick'](True)
runpy.run_path('hooks/memory/value.py')
runpy.run_path('scripts/swarm/loop.py')
cov.stop()
cov.save()
"""
    config = str(ROOT / ".github/coverage/coverage.ini")
    subprocess.run([sys.executable, "-c", generator, config], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(
        [sys.executable, "-m", "coverage", "xml", f"--rcfile={config}", "-o", "expected.xml"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    result = subprocess.run(
        [sys.executable, str(ROOT / ".github/coverage/parallel_xml.py"), config, "3", "coverage.xml"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "from 3 parts" in result.stdout
    joined, single = _xml_shape(tmp_path / "coverage.xml"), _xml_shape(tmp_path / "expected.xml")
    assert len(single[2]) == 4
    assert joined == single
    one = subprocess.run(
        [sys.executable, str(ROOT / ".github/coverage/parallel_xml.py"), config, "1", "one.xml"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert one.returncode == 0, one.stdout + one.stderr
    stamp = re.compile(rb' timestamp="\d+"')
    assert stamp.sub(b"", (tmp_path / "one.xml").read_bytes()) == stamp.sub(
        b"", (tmp_path / "expected.xml").read_bytes()
    )


def test_the_xml_split_keeps_each_folder_whole_and_balances_the_parts_by_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = importlib.util.spec_from_file_location("sonar_parallel_xml", ROOT / ".github/coverage/parallel_xml.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    sizes = {"big/a.py": 900, "mid/b.py": 500, "mid/c.py": 300, "small/d.py": 200, "small/e.py": 100, "tiny/f.py": 50}
    for name, size in sizes.items():
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text("x" * size)
    monkeypatch.chdir(tmp_path)
    parts = module.split(sorted(sizes), 2)
    assert sorted(name for part in parts for name in part) == sorted(sizes)
    folders = [{Path(name).parent for name in part} for part in parts]
    assert len(parts) == 2 and not folders[0] & folders[1]
    assert sorted(sum(sizes[name] for name in part) for part in parts) == [950, 1100]
    assert module.split([], 3) == [[]]
    assert module.split(["gone/x.py"], 4) == [["gone/x.py"]]


def test_coverage_options_do_not_reach_nested_test_runners(tmp_path: Path) -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())
    step = next(step for step in workflow["jobs"]["unit"]["steps"] if step.get("name") == "Run tests")
    invocation = shlex.split(step["run"].partition("ci_cpu_quota) && ")[2].split(" tests/", 1)[0])
    assert invocation[:4] == ["env", "-u", "CI_QUEUE_TOKEN", "python"]
    invocation[3] = sys.executable
    fixture = tmp_path / "test_environment.py"
    fixture.write_text("import os\ndef test_nested_runner_environment():\n    assert not os.getenv('PYTEST_ADDOPTS')\n")
    result = subprocess.run(
        [*invocation, str(fixture)],
        cwd=tmp_path,
        env={**os.environ, "PYTEST_ADDOPTS": "-q"},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("method,status", [("GET", 200), ("POST", 201), ("GET", 403)])
def test_proxy_forwards_headers_uploads_and_backend_status(monkeypatch, method, status):
    spec = importlib.util.spec_from_file_location("sonar_proxy", ROOT / ".github/coverage/proxy.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    received = []

    class Backend(BaseHTTPRequestHandler):
        def do_GET(self):
            self.handle_request()

        def do_POST(self):
            self.handle_request()

        def handle_request(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            received.append((self.command, self.path, dict(self.headers), body))
            self.send_response(status)
            self.end_headers()
            self.wfile.write(b"backend result")

        def log_message(self, format, *args):
            pass

    with (
        ThreadingHTTPServer(("127.0.0.1", 0), Backend) as backend,
        ThreadingHTTPServer(("127.0.0.1", 0), module.SonarProxy) as proxy,
    ):
        monkeypatch.setenv("SONAR_HOST_URL", f"http://127.0.0.1:{backend.server_port}")
        monkeypatch.setenv("CF_ACCESS_CLIENT_ID", "fixture")
        monkeypatch.setenv("CF_ACCESS_CLIENT_SECRET", "fixture")
        threads = [threading.Thread(target=server.serve_forever) for server in (backend, proxy)]
        for thread in threads:
            thread.start()
        try:
            body = b"analysis payload" if method == "POST" else None
            request = Request(
                f"http://127.0.0.1:{proxy.server_port}/api/ce/submit?projectKey=fixture",
                data=body,
                headers={"Authorization": "fixture", "Content-Type": "application/octet-stream"},
                method=method,
            )
            try:
                response = urlopen(request, timeout=5)
            except HTTPError as error:
                response = error
            with response:
                assert response.status == status
                assert response.read() == b"backend result"
            assert received[0][0:2] == (method, "/api/ce/submit?projectKey=fixture")
            headers = {name.lower(): value for name, value in received[0][2].items()}
            assert headers["cf-access-client-id"] == "fixture"
            assert headers["cf-access-client-secret"] == "fixture"
            assert headers["authorization"] == "fixture"
            assert received[0][3] == (body or b"")
        finally:
            backend.shutdown()
            proxy.shutdown()
            for thread in threads:
                thread.join(timeout=5)
                assert not thread.is_alive()


def test_proxy_rejects_redirect_without_forwarding_credentials(monkeypatch):
    spec = importlib.util.spec_from_file_location("sonar_proxy", ROOT / ".github/coverage/proxy.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    received = []

    class Sink(BaseHTTPRequestHandler):
        def do_GET(self):
            received.append(dict(self.headers))
            self.send_response(200)
            self.end_headers()

        def log_message(self, format, *args):
            pass

    class Redirect(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{sink.server_port}/")
            self.end_headers()

        def log_message(self, format, *args):
            pass

    with (
        ThreadingHTTPServer(("127.0.0.1", 0), Sink) as sink,
        ThreadingHTTPServer(("127.0.0.1", 0), Redirect) as backend,
        ThreadingHTTPServer(("127.0.0.1", 0), module.SonarProxy) as proxy,
    ):
        monkeypatch.setenv("SONAR_HOST_URL", f"http://127.0.0.1:{backend.server_port}")
        monkeypatch.setenv("CF_ACCESS_CLIENT_ID", "fixture")
        monkeypatch.setenv("CF_ACCESS_CLIENT_SECRET", "fixture")
        servers = (sink, backend, proxy)
        threads = [threading.Thread(target=server.serve_forever) for server in servers]
        for thread in threads:
            thread.start()
        try:
            request = Request(f"http://127.0.0.1:{proxy.server_port}/", headers={"Authorization": "fixture"})
            try:
                response = urlopen(request, timeout=5)
            except HTTPError as error:
                response = error
            with response:
                assert response.status == 502
            assert received == []
        finally:
            for server in servers:
                server.shutdown()
            for thread in threads:
                thread.join(timeout=5)
                assert not thread.is_alive()
