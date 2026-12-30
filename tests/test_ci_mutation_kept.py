"""The release gate keeps the results of every file it graded and the next one grades only the rest."""

import ast
import io
import json
import platform
import random
import subprocess
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from scripts import ci_test_plan
from scripts.ci_mutation import kept, measured, merge, plan, runner
from scripts.ci_mutation.regrade import regrade
from scripts.ci_mutation.stats import SharedStats
from tests import mutation_run

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = "owner/repo"
CHANGES = {"scripts/a.py": {2}, "scripts/b.py": {2}, "scripts/c.py": {2}}
FILES = {
    "pyproject.toml": '[tool.mutmut]\nsource_paths = ["scripts/"]\n',
    "uv.lock": "uv one\n",
    ".github/test-requirements.lock": "lock one\n",
    ".github/test-excludes.txt": "excluded one\n",
    ".github/test-constraints.txt": "constraint one\n",
    "scripts/ci_mutation/runner.py": "from scripts import base\n\n\ndef run():\n    from scripts import late\n",
    "scripts/ci_mutation/selection.py": "try:\n    import scripts.fallback\nexcept ImportError:\n    pass\n",
    "scripts/ci_mutation/report.py": "REPORT = 1\n",
    "scripts/ci_mutation/identity.py": "IDENTITY = 1\n",
    "scripts/base.py": "BASE = 1\n",
    "scripts/fallback.py": "FALLBACK = 1\n",
    "scripts/late.py": "LATE = 1\n",
    **{f"scripts/{name}.py": "def f(value):\n    return value + 1\n" for name in "abc"},
    "tests/conftest.py": "from tests import shared\n",
    "tests/shared.py": "SHARED = 1\n",
    "tests/helper.py": "def load():\n    from tests import deeper\n    return deeper\n",
    "tests/deeper.py": "DEEPER = 1\n",
    "tests/unrelated.py": "UNRELATED = 1\n",
    "tests/test_a.py": "from scripts.a import f\nfrom tests.helper import load\n\n\ndef test_a():\n    pass\n",
    "tests/test_b.py": "from scripts.b import f\n\n\ndef test_b():\n    pass\n",
    "tests/test_b_more.py": "from scripts.b import f\n\n\ndef test_more():\n    pass\n",
    "tests/test_c.py": "from scripts.c import f\n\n\ndef test_c():\n    pass\n",
    "tests/test_c_more.py": "from scripts.c import f\n\n\ndef test_more():\n    pass\n",
    "tests/test_c_most.py": "from scripts.c import f\n\n\ndef test_most():\n    pass\n",
}


def write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)


def packed(entries: object) -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("kept.json", json.dumps(entries))
    return data.getvalue()


def row(name: str, status: str = "killed", lines: list[int] | None = None) -> dict[str, Any]:
    return {"name": name, "status": status, "lines": lines or [], "fingerprint": "", "diff": ""}


def run(number: int, **changed: Any) -> dict[str, Any]:
    return {
        "id": number,
        "event": "workflow_dispatch",
        "head_branch": "dev",
        "status": "completed",
        "conclusion": "failure",
        "path": ".github/workflows/test.yml",
        "repository": {"full_name": REPOSITORY},
        **changed,
    }


class Store:
    """GitHub's artifacts and runs as the loader asks for them."""

    def __init__(self) -> None:
        self.runs: dict[int, dict[str, Any]] = {}
        self.data: dict[int, bytes] = {}
        self.expired: set[int] = set()
        self.lost: tuple[str, ...] = ()
        self.asked: list[str] = []

    def add(self, data: bytes, **changed: Any) -> int:
        number = len(self.runs) + 1
        self.runs[number], self.data[number] = run(number, **changed), data
        return number

    def api(self, endpoint: str, timeout: int = 60) -> bytes:
        self.asked.append(endpoint)
        if endpoint.endswith(self.lost):
            raise subprocess.TimeoutExpired(["gh"], timeout)
        actions = f"repos/{REPOSITORY}/actions/"
        assert endpoint.startswith(actions)
        kind, _, rest = endpoint.removeprefix(actions).partition("/")
        if kind == "runs":
            return json.dumps(self.runs[int(rest)]).encode()
        if rest:
            return self.data[int(rest.removesuffix("/zip"))]
        assert kind == "artifacts?name=mutation-kept&per_page=100"
        listed = [
            {
                "id": number,
                "created_at": f"2026-12-24T{number:02}:00:00Z",
                "expired": number in self.expired,
                "workflow_run": {"id": number},
            }
            for number in self.data
        ]
        return json.dumps({"artifacts": listed}).encode()


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> Store:
    made = Store()
    monkeypatch.setattr(ci_test_plan, "_api", made.api)
    return made


class Gate:
    """One checkout on which release gates run one after another, each reading what the earlier ones stored."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch, store: Store) -> None:
        self.root, self.patch, self.store = root, monkeypatch, store
        self.status: dict[str, str] = {}
        self.graded: list[str] = []
        self.changes: dict[str, set[int]] = dict(CHANGES)
        self.mutated: dict[str, list[int]] = {path: [2] for path in CHANGES}
        self.count = 0
        write(root, FILES)
        monkeypatch.chdir(root)
        monkeypatch.setenv("MUTATION_KEPT", "true")
        monkeypatch.setenv("MUTATION_SHARD_CPU_QUOTA", "1")
        monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
        monkeypatch.setattr("mutmut.configuration._config", None)
        monkeypatch.setattr("sys.argv", ["plan", "--repository", REPOSITORY])
        monkeypatch.setattr(plan, "own_bases", lambda *args: ["base"])
        monkeypatch.setattr(plan, "discover_changes", lambda *args: self.changes)
        monkeypatch.setattr(plan, "touches_code", lambda *args: True)
        monkeypatch.setattr(plan, "read_record", lambda *args: (None, ""))
        monkeypatch.setattr(runner, "mutate_files", self.mutate)

    def names(self, path: str) -> list[str]:
        return [f"{kept.module(path)}.x_f__mutmut_{index}" for index in (1, 2)]

    def mutate(
        self, root: Path, work: Path, selected: dict[str, Any], deadline: float, shard: tuple[int, int], *rest: object
    ) -> tuple[dict[str, list[dict[str, Any]]], str]:
        self.graded += [path for path in selected if path not in self.graded]
        owned = set(sorted(name for path in selected for name in self.names(path))[shard[0] :: shard[1]])
        meta = work / "mutants/all.py.meta"
        meta.parent.mkdir(parents=True)
        meta.write_text(json.dumps({"exit_code_by_key": {n: 1 for path in selected for n in self.names(path)}}))
        return {
            path: [
                row(name, self.status.get(name, "killed"), self.mutated[path])
                for name in self.names(path)
                if name in owned
            ]
            for path in selected
        }, ""

    def run(self, shards: int = 2, lost: int | None = None) -> dict[str, Any]:
        self.count += 1
        self.graded = []
        assert plan.main() == 0
        folder, gate = self.root / f"shards-{self.count}", self.root / f"gate-{self.count}"
        stats = SharedStats(self.root / "stats", "head")
        self.reports = [
            runner.run_gate(self.root, self.changes, folder / f"mutation-report-{index}", 1080, (index, shards), stats)
            for index in range(shards)
            if index != lost
        ]
        self.code = merge.main([str(folder), "--shards", str(shards), "--output", str(gate)])
        self.store.add(packed(json.loads((gate / "kept.json").read_text())))
        return json.loads((gate / "report.json").read_text())


@pytest.fixture
def gate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, store: Store) -> Gate:
    return Gate(tmp_path, monkeypatch, store)


@pytest.fixture
def one_file(monkeypatch: pytest.MonkeyPatch) -> None:
    """Price every mutant so high that a gate has room for one file."""
    monkeypatch.setattr(plan, "MUTANT_SECONDS", 1e6)


@pytest.mark.feature("mutation-gate-keeps-results")
@pytest.mark.usefixtures("one_file")
def test_a_second_gate_grades_only_the_files_the_first_one_left(gate: Gate, capsys: pytest.CaptureFixture[str]) -> None:
    assert measured.MUTANT_SECONDS == 5.6
    for kept_files, graded, left in ((0, "a", 2), (1, "b", 1), (2, "c", 0), (3, "", 0)):
        report = gate.run()
        assert gate.graded == [f"scripts/{name}.py" for name in graded]
        said = (
            f"Mutation files kept from earlier gates: {kept_files}; graded by this gate: {len(graded)};"
            f" left for the next gate: {left}"
        )
        assert capsys.readouterr().out.splitlines().count(said) == 2
        assert sorted(entry["path"] for entry in report["files"] + report["not_mutated"]) == sorted(CHANGES)
        assert {entry["reason"] for entry in report["not_mutated"]} == ({"left for the next gate"} if left else set())
        assert sum(sum(entry["counts"].values()) for entry in report["files"]) == 2 * (kept_files + len(graded))
        assert gate.code == int(left > 0)
        assert report["failed"] is (left > 0)
        for shard in gate.reports:
            assert regrade(shard, {}, CHANGES)["failed"] is (left > 0)


@pytest.mark.feature("mutation-gate-keeps-results")
def test_the_files_with_the_fewest_selected_tests_go_first_until_the_room_is_used() -> None:
    selection = {"wide": ["1", "2", "3"], "narrow": ["1"], "costly": ["1", "4"], "last": ["1", "5"]}
    seconds = {"1": 5.0, "2": 1.0, "3": 1.0, "4": 1.0, "5": 9.0}
    costs = {"wide": 2.0, "narrow": 3.0, "costly": 50.0, "last": 1.0}
    assert kept.fill(costs, selection, seconds, 100.0, 100.0) == ["narrow", "costly", "last", "wide"]
    assert kept.fill(costs, selection, seconds, 5.0, 100.0) == ["narrow", "last"]
    assert kept.fill(costs, selection, seconds, 50.0, 100.0) == ["narrow"]
    assert kept.fill(costs, selection, seconds, 100.0, 7.0) == ["narrow", "costly"]
    assert kept.fill(costs, selection, seconds, 100.0, 14.0) == ["narrow", "costly"]
    assert kept.fill(costs, selection, seconds, 1.0, 1.0) == ["narrow"]
    assert kept.fill({}, selection, seconds, 1.0, 1.0) == []


@pytest.mark.feature("mutation-gate-keeps-results")
def test_a_file_no_gate_has_room_for_goes_last_and_alone_so_it_holds_up_no_other() -> None:
    selection = {"huge": ["1"], "slow": ["9"], "small": ["1", "2"], "other": ["1", "2", "3"]}
    seconds = {"1": 1.0, "2": 1.0, "3": 1.0, "9": 90.0}
    costs = {"huge": 500.0, "slow": 1.0, "small": 1.0, "other": 1.0}
    assert kept.fill(costs, selection, seconds, 100.0, 50.0) == ["small", "other"]
    rest = {path: costs[path] for path in ("huge", "slow")}
    assert kept.fill(rest, selection, seconds, 100.0, 50.0) == ["huge"]
    assert kept.fill({"slow": 1.0}, selection, seconds, 100.0, 50.0) == ["slow"]


def eager_fill(
    costs: dict[str, float],
    selection: dict[str, list[str]],
    seconds: dict[str, float],
    shard_room: float,
    stats_room: float,
) -> list[str]:
    """Choose the batch with the price of every file at hand, as the gate did before it priced files one by one."""

    def order(path: str) -> tuple[bool, int, str]:
        alone = sum(seconds[test] for test in selection[path])
        return costs[path] > shard_room or alone > stats_room, len(selection[path]), path

    chosen: list[str] = []
    tests: set[str] = set()
    cost = spent = 0.0
    for path in sorted(costs, key=order):
        added = sum(seconds[test] for test in set(selection[path]) - tests)
        if chosen and (cost + costs[path] > shard_room or spent + added > stats_room):
            break
        chosen.append(path)
        tests.update(selection[path])
        cost += costs[path]
        spent += added
    return chosen


@pytest.mark.feature("mutation-gate-sizes-only-its-batch")
def test_the_batch_is_the_one_a_gate_that_prices_every_file_would_choose() -> None:
    draw = random.Random(16706)
    for _ in range(3000):
        seconds = {f"t{index}": float(draw.randint(0, 9)) for index in range(6)}
        selection = {f"f{index}": draw.sample(sorted(seconds), draw.randint(1, 6)) for index in range(6)}
        costs = {path: float(draw.randint(0, 30)) for path in selection}
        rooms = float(draw.randint(0, 40)), float(draw.randint(0, 30))
        assert kept.fill(costs, selection, seconds, *rooms) == eager_fill(costs, selection, seconds, *rooms)


@pytest.fixture
def counted(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record each file whose mutants the plan counts, two for each file, with room in a gate for one file."""
    found: list[str] = []

    def count(path: str, source: str, lines: set[int]) -> tuple[int, list[str]]:
        found.append(path)
        return 2, []

    monkeypatch.setattr(plan, "mutation_counts", count)
    monkeypatch.setattr(plan, "MUTANT_SECONDS", 1e4)
    return found


@pytest.mark.feature("mutation-gate-sizes-only-its-batch")
def test_a_gate_counts_the_mutants_of_its_batch_and_of_the_first_file_with_no_room(
    gate: Gate, counted: list[str]
) -> None:
    for graded, sized in (("a", "ab"), ("b", "bc"), ("c", "c"), ("", "")):
        counted.clear()
        report = gate.run()
        assert gate.graded == [f"scripts/{name}.py" for name in graded]
        assert counted == [f"scripts/{name}.py" for name in sized]
        assert sorted(entry["path"] for entry in report["files"] + report["not_mutated"]) == sorted(CHANGES)


@pytest.mark.feature("mutation-gate-sizes-only-its-batch")
@pytest.mark.parametrize("stats_fill", [0.9, 0])
def test_a_gate_refuses_a_changed_function_without_mutants_in_its_batch_before_it_writes_a_plan(
    gate: Gate, monkeypatch: pytest.MonkeyPatch, stats_fill: float
) -> None:
    monkeypatch.setattr(plan, "GATE_STATS_FILL", stats_fill)
    monkeypatch.setattr(plan, "mutation_counts", lambda *args: (0, ["f"]))
    with pytest.raises(SystemExit, match=r"^scripts/a\.py: not mutated, changed functions produce no mutants: f$"):
        plan.main()
    assert not (gate.root / ".mutation-kept.json").exists()


@pytest.mark.feature("mutation-gate-sizes-only-its-batch")
def test_a_gate_refuses_a_changed_file_no_test_reaches_though_it_would_leave_that_file(
    gate: Gate, counted: list[str]
) -> None:
    for name in ("test_c", "test_c_more", "test_c_most"):
        (gate.root / f"tests/{name}.py").unlink()
    with pytest.raises(SystemExit, match=r"^scripts/c\.py: not mutated, no matching or importing test modules$"):
        plan.main()
    assert not (gate.root / ".mutation-kept.json").exists()


@pytest.mark.feature("mutation-gate-statistics-in-one-wave")
def test_a_gate_takes_only_the_files_whose_statistics_fit_the_runners_of_one_wave(
    gate: Gate, monkeypatch: pytest.MonkeyPatch
) -> None:
    def timed(root: Path, files: list[str], *, split: bool = False) -> dict[str, float]:
        return dict.fromkeys(files, 800.0)

    monkeypatch.setattr(plan, "file_seconds", timed)
    wave = plan.BATCH_RUNNERS * plan.STATS_BUCKET_SECONDS
    assert 3 * 800.0 < wave < 6 * 800.0 < 2 * wave
    for graded in ("ab", "c", ""):
        report = gate.run()
        assert gate.graded == [f"scripts/{name}.py" for name in graded]
        assert sorted(entry["path"] for entry in report["files"] + report["not_mutated"]) == sorted(CHANGES)


@pytest.mark.feature("mutation-gate-statistics-in-one-wave")
def test_a_gate_still_grades_a_file_whose_statistics_need_more_than_one_wave_alone(
    gate: Gate, monkeypatch: pytest.MonkeyPatch
) -> None:
    def timed(root: Path, files: list[str], *, split: bool = False) -> dict[str, float]:
        return dict.fromkeys(files, 3000.0)

    monkeypatch.setattr(plan, "file_seconds", timed)
    for graded in "abc":
        gate.run()
        assert gate.graded == [f"scripts/{graded}.py"]
    assert gate.code == 0


@pytest.mark.feature("mutation-gate-batch-fits-after-the-early-stage")
def test_a_gate_takes_only_the_files_its_shards_can_hold_after_a_slow_early_stage(
    gate: Gate, counted: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(plan, "MUTANT_SECONDS", 7000.0)
    slow_early_stage = 351.0
    held = plan.MAX_SHARD_CEILING * plan.shard_capacity(1, plan.SHARD_BUDGET - slow_early_stage)
    assert 14000.0 < held < 28000.0
    for graded in ("a", "b", "c", ""):
        report = gate.run()
        assert gate.graded == [f"scripts/{name}.py" for name in graded]
        assert sorted(entry["path"] for entry in report["files"] + report["not_mutated"]) == sorted(CHANGES)


def rewrite(name: str) -> Callable[[Path, pytest.MonkeyPatch], None]:
    def change(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        (root / name).write_text((root / name).read_text() + "\nCHANGED = 1\n")

    return change


def version(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(kept, "version", lambda name: f"{name} 9.9.9")


def python(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platform, "python_version", lambda: "3.99.1")


SELECTED = {"scripts/a.py": ["tests/test_a.py"]}
LINES = {"scripts/a.py": {2}}


@pytest.mark.feature("mutation-gate-keeps-results")
@pytest.mark.parametrize(
    "change",
    [
        *(
            pytest.param(rewrite(name), id=label)
            for label, name in {
                "the file": "scripts/a.py",
                "a selected test": "tests/test_a.py",
                "a helper the test imports": "tests/helper.py",
                "a helper of the helper": "tests/deeper.py",
                "a conftest": "tests/conftest.py",
                "a helper of the conftest": "tests/shared.py",
                "the runner": "scripts/ci_mutation/runner.py",
                "the selection": "scripts/ci_mutation/selection.py",
                "the report": "scripts/ci_mutation/report.py",
                "the identity plugin": "scripts/ci_mutation/identity.py",
                "a module the runner loads": "scripts/base.py",
                "a module loaded in a try block": "scripts/fallback.py",
                "the project file": "pyproject.toml",
                "the uv lock": "uv.lock",
                "the test lock": ".github/test-requirements.lock",
                "the test excludes": ".github/test-excludes.txt",
                "the test constraints": ".github/test-constraints.txt",
            }.items()
        ),
        pytest.param(version, id="the mutmut version"),
        pytest.param(python, id="the Python version"),
    ],
)
def test_a_change_in_any_part_of_the_key_grades_the_file_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: Callable[[Path, pytest.MonkeyPatch], None]
) -> None:
    write(tmp_path, FILES)
    before = kept.keys(tmp_path, LINES, SELECTED)
    assert kept.keys(tmp_path, LINES, SELECTED) == before
    change(tmp_path, monkeypatch)
    assert kept.keys(tmp_path, LINES, SELECTED) != before


@pytest.mark.feature("mutation-gate-keeps-results")
def test_other_changed_lines_or_other_selected_tests_grade_the_file_again(tmp_path: Path) -> None:
    write(tmp_path, FILES)
    before = kept.keys(tmp_path, LINES, SELECTED)
    assert kept.keys(tmp_path, {"scripts/a.py": {1, 2}}, SELECTED) != before
    assert kept.keys(tmp_path, LINES, {"scripts/a.py": ["tests/test_a.py::test_a"]}) != before
    twice = {"scripts/a.py": ["tests/test_a.py", "tests/test_b.py"]}
    assert kept.keys(tmp_path, LINES, twice) == kept.keys(
        tmp_path, LINES, {"scripts/a.py": twice["scripts/a.py"][::-1]}
    )


@pytest.mark.feature("mutation-gate-keeps-results")
def test_a_new_conftest_or_a_removed_helper_grades_the_file_again(tmp_path: Path) -> None:
    write(tmp_path, FILES)
    before = kept.keys(tmp_path, LINES, SELECTED)
    write(tmp_path, {"conftest.py": "ROOT = 1\n"})
    added = kept.keys(tmp_path, LINES, SELECTED)
    (tmp_path / "tests/deeper.py").unlink()
    assert (
        len({before["scripts/a.py"], added["scripts/a.py"], kept.keys(tmp_path, LINES, SELECTED)["scripts/a.py"]}) == 3
    )


@pytest.mark.feature("mutation-gate-keeps-results")
@pytest.mark.parametrize("name", ["scripts/b.py", "scripts/late.py", "tests/unrelated.py", "tests/test_b.py"])
def test_code_outside_the_key_keeps_the_result(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    write(tmp_path, FILES)
    before = kept.keys(tmp_path, LINES, SELECTED)
    rewrite(name)(tmp_path, monkeypatch)
    assert kept.keys(tmp_path, LINES, SELECTED) == before


SPACED = '''"""One file."""

import os
from json import dumps, loads

import scripts.base as base


def f(value):
    # why
    text = """one

    two"""
    return dumps(
        value,

        text,
    )


def g():
    return os, loads, base
'''


def lines_of(text: str, *starts: str) -> set[int]:
    """Name the lines of a text that start with one of the given words."""
    return {number for number, line in enumerate(text.split("\n"), 1) if line.strip().startswith(starts)}


def swapped(*pairs: tuple[str, str]) -> str:
    text = SPACED
    for old, new in pairs:
        assert old in text
        text = text.replace(old, new)
    return text


def key_of(root: Path, name: str, text: str) -> str:
    """Return the key of scripts/a.py when the named file holds the text and the lines of a.py that return count."""
    write(root, {**FILES, "scripts/a.py": SPACED, name: text})
    changed = lines_of((root / "scripts/a.py").read_text(), "return", "value,")
    return kept.keys(root, {"scripts/a.py": changed}, SELECTED)["scripts/a.py"]


COVERED = ["scripts/a.py", "tests/test_a.py", "tests/helper.py", "scripts/ci_mutation/report.py"]


@pytest.mark.feature("mutation-gate-key-ignores-layout")
@pytest.mark.parametrize("name", COVERED)
@pytest.mark.parametrize(
    "text",
    [
        pytest.param(swapped(("import os\n", "\nimport os\n"), ("loads\n\n", "loads\n")), id="a moved blank line"),
        pytest.param(swapped(("    # why\n", ""), ("loads, base\n", "loads, base  # used\n")), id="comments"),
        pytest.param(
            swapped(("import os\nfrom json import dumps, loads\n", "from json import loads, dumps\nimport os\n")),
            id="a reordered import",
        ),
        pytest.param(
            swapped(("from json import dumps, loads\n", "from json import (\n    dumps,\n    loads,\n)\n")),
            id="an import over more lines",
        ),
    ],
)
def test_a_change_of_layout_keeps_the_result(tmp_path: Path, name: str, text: str) -> None:
    assert key_of(tmp_path, name, text) == key_of(tmp_path, name, SPACED)


@pytest.mark.feature("mutation-gate-key-ignores-layout")
@pytest.mark.parametrize("name", COVERED)
@pytest.mark.parametrize(
    "text",
    [
        pytest.param(swapped(("import os\n", "import os\nimport re\n")), id="an added import"),
        pytest.param(swapped(("dumps, loads", "dumps")), id="a removed import"),
        pytest.param(swapped(("from json", "from yaml")), id="an import that points elsewhere"),
        pytest.param(swapped(("scripts.base as base", "scripts.late as base")), id="a name for another module"),
        pytest.param(swapped(("import os\n", "import os; f = 1\n")), id="a statement beside an import"),
        pytest.param(swapped(("return os, loads", "return loads, os")), id="a changed line"),
        pytest.param(swapped(("one\n\n", "one\n")), id="a blank line in a string"),
        pytest.param(swapped(("def g():", "def g():  # pragma: no mutate")), id="a pragma"),
    ],
)
def test_a_change_of_code_grades_the_file_again(tmp_path: Path, name: str, text: str) -> None:
    assert key_of(tmp_path, name, text) != key_of(tmp_path, name, SPACED)


@pytest.mark.feature("mutation-gate-key-ignores-layout")
@pytest.mark.parametrize(
    "first, second",
    [
        ("from json import loads", "from yaml import loads"),
        ("from json import *", "from yaml import *"),
        ("from json import *", "import os"),
    ],
)
def test_the_order_of_two_imports_of_one_name_counts(tmp_path: Path, first: str, second: str) -> None:
    ordered, turned = (f"{one}\n{two}\n\n\n{SPACED}" for one, two in ((first, second), (second, first)))
    assert key_of(tmp_path, "tests/helper.py", ordered) != key_of(tmp_path, "tests/helper.py", turned)


@pytest.mark.feature("mutation-gate-key-ignores-layout")
def test_only_a_changed_line_a_mutant_can_meet_counts(tmp_path: Path) -> None:
    write(tmp_path, {**FILES, "scripts/a.py": SPACED})

    def key(lines: set[int]) -> str:
        return kept.keys(tmp_path, {"scripts/a.py": lines}, SELECTED)["scripts/a.py"]

    code = lines_of(SPACED, "return os")
    inside = min(lines_of(SPACED, "value,")) + 1
    assert SPACED.split("\n")[inside - 1] == ""
    assert key(code | lines_of(SPACED, "import", "from", "# why") | {2, 5}) == key(code)
    assert len({key(code), key(code | {inside}), key(code | {inside, 2}), key(code | {inside - 1})}) == 4


@pytest.mark.feature("mutation-gate-key-ignores-layout")
def test_the_code_of_a_text_holds_no_layout_and_numbers_its_other_lines() -> None:
    text = """import re
import os.path  # used
VALUE = 1  # one
if VALUE:
    from json import (
        loads,

        dumps,
    )
    import abc
else:
    import sys
    import abc
try:
    pass
finally:
    import sys
    import abc

    pass
import os; VALUE = 2
"""
    assert kept.code_of(text) == kept.Code(
        [
            [0, ["import os.path", "import re"]],
            "VALUE = 1",
            "if VALUE:",
            [4, ["from json import dumps", "from json import loads", "import abc"]],
            "else:",
            [4, ["import abc", "import sys"]],
            "try:",
            "    pass",
            "finally:",
            [4, ["import abc", "import sys"]],
            "    pass",
            "import os; VALUE = 2",
        ],
        [3, 4, 11, 14, 15, 16, 20, 21],
    )


@pytest.mark.feature("mutation-gate-key-ignores-layout")
@pytest.mark.parametrize(
    "text, names",
    [
        ("import a.b.c", [("a", "a", "import a.b.c")]),
        ("import a.b as c, d", [("c", "a.b", "import a.b as c"), ("d", "d", "import d")]),
        ("from . import a", [("a", ".:a", "from . import a")]),
        ("from ..b import a as c", [("c", "..b:a", "from ..b import a as c")]),
    ],
)
def test_an_import_names_what_it_binds_and_where_that_points(text: str, names: list[tuple[str, str, str]]) -> None:
    [statement] = ast.parse(text).body
    assert isinstance(statement, ast.Import | ast.ImportFrom)
    assert list(kept.bound(statement)) == names


@pytest.mark.feature("mutation-gate-key-ignores-layout")
def test_a_mutant_can_replace_a_whole_statement_expression_or_match_and_no_import_or_block() -> None:
    text = """import os
from json import (
    loads,
)

def f(value):

    total = (
        # why
        value
    )

    match total:

        case 1:
            pass
"""
    assert kept.replaceable(text) == {8, 9, 10, 11, 13, 14, 15, 16}


@pytest.mark.feature("mutation-gate-key-ignores-layout")
def test_stored_rows_hold_places_among_the_code_and_an_exact_key_holds_the_lines(tmp_path: Path) -> None:
    write(tmp_path, {"a.py": "import os\n\nA = 1\n\n# why\nB = 2\nC = 3\n"})
    rows = [row("one", "survived", [3, 5, 6]), row("two", "survived", [5]), row("three")]
    assert [found["lines"] for found in kept.placed(tmp_path, "a.py", "key", rows)] == [[0, 1], [1], []]
    assert kept.placed(tmp_path, "a.py", "exact-key", rows) == rows


@pytest.mark.feature("mutation-gate-key-ignores-layout")
def test_a_file_that_is_not_there_has_a_digest_of_its_own(tmp_path: Path) -> None:
    assert kept.Tree(tmp_path).digest("gone.py") == "absent"


@pytest.mark.feature("mutation-gate-key-ignores-layout")
@pytest.mark.parametrize("status", ["killed", "survived"])
def test_a_gate_after_a_change_of_layout_grades_nothing_and_finds_a_survivor_on_its_new_line(
    gate: Gate, capsys: pytest.CaptureFixture[str], status: str
) -> None:
    before = "import os\nimport re\n\n\ndef f(value):\n    first = value + 1\n    return first, os, re\n"
    after = "import re\nimport os\n\n# why\n\n\ndef f(value):\n\n    first = value + 1\n    return first, os, re\n"
    survivor = gate.names("scripts/a.py")[0]
    gate.status[survivor] = status
    for text, marks, graded in ((before, ("first", "import os"), sorted(CHANGES)), (after, ("first",), [])):
        write(gate.root, {"scripts/a.py": text})
        gate.changes["scripts/a.py"] = lines_of(text, *marks)
        gate.mutated["scripts/a.py"] = sorted(lines_of(text, "first"))
        report = gate.run()
        assert gate.graded == graded
        stored = json.loads((gate.root / f"gate-{gate.count}/kept.json").read_text())
        assert sorted(entry["path"] for entry in stored.values()) == sorted(CHANGES)
        [found] = [entry for entry in report["files"] if entry["path"] == "scripts/a.py"]
        lines = [failure["lines"] for failure in found["failures"]]
        assert lines == ([] if status == "killed" else [gate.mutated["scripts/a.py"]])
        assert gate.code == int(status == "survived")
    said = "Mutation files kept from earlier gates: 3; graded by this gate: 0; left for the next gate: 0"
    assert capsys.readouterr().out.splitlines().count(said) == 2


@pytest.mark.feature("mutation-gate-key-ignores-layout")
def test_a_survivor_met_only_by_a_blank_line_of_its_call_stays_a_failure(
    gate: Gate, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(plan, "mutation_counts", lambda *args: (2, []))
    blank = min(lines_of(SPACED, "value,")) + 1
    write(gate.root, {"scripts/a.py": SPACED})
    gate.changes["scripts/a.py"] = {blank}
    gate.mutated["scripts/a.py"] = [blank - 1, blank]
    gate.status[gate.names("scripts/a.py")[0]] = "survived"
    for graded in (sorted(CHANGES), []):
        report = gate.run()
        assert (gate.graded, gate.code) == (graded, 1)
        [found] = [entry for entry in report["files"] if entry["path"] == "scripts/a.py"]
        assert [failure["lines"] for failure in found["failures"]] == [[blank - 1, blank]]


@pytest.mark.feature("mutation-gate-keeps-results")
def test_two_files_with_one_text_and_one_selection_have_two_keys(tmp_path: Path) -> None:
    write(tmp_path, FILES)
    found = kept.keys(tmp_path, CHANGES, dict.fromkeys(CHANGES, ["tests/test_a.py"]))
    assert len(set(found.values())) == 3


ENTRY = {"key": {"path": "scripts/a.py", "rows": [row("a1"), row("a2", "survived", [2]), row("a3", "no tests")]}}


@pytest.mark.feature("mutation-gate-keeps-results")
@pytest.mark.parametrize("event", ["push", "workflow_dispatch"])
def test_a_red_gate_on_dev_hands_its_rows_on(store: Store, event: str) -> None:
    store.add(packed(ENTRY), event=event)
    assert kept.load(REPOSITORY, {"scripts/a.py": "key", "scripts/b.py": "other"}) == {
        "scripts/a.py": ENTRY["key"]["rows"]
    }


@pytest.mark.feature("mutation-run-beside-the-next-gate")
def test_a_mutation_run_of_its_own_on_dev_hands_its_rows_on(store: Store) -> None:
    store.add(packed(ENTRY), event="workflow_dispatch", path=".github/workflows/proofs.yml")
    assert kept.load(REPOSITORY, {"scripts/a.py": "key"}) == {"scripts/a.py": ENTRY["key"]["rows"]}


@pytest.mark.feature("mutation-gate-keeps-results")
@pytest.mark.parametrize(
    "changed",
    [
        {"event": "pull_request"},
        {"event": "pull_request_target"},
        {"head_branch": "feature"},
        {"status": "in_progress"},
        {"path": ".github/workflows/lab-check.yml"},
        {"path": ".github/workflows/proofs.yml", "event": "push"},
        {"path": ".github/workflows/proofs.yml", "event": "pull_request"},
        {"path": ".github/workflows/proofs.yml", "head_branch": "feature"},
        {"path": ".github/workflows/proofs.yml", "status": "in_progress"},
        {"path": ".github/workflows/proofs.yml", "repository": {"full_name": "fork/repo"}},
        {"repository": {"full_name": "fork/repo"}},
    ],
)
def test_a_pull_request_a_fork_or_an_unfinished_run_is_never_read(store: Store, changed: dict[str, Any]) -> None:
    number = store.add(packed(ENTRY), **changed)
    assert kept.load(REPOSITORY, {"scripts/a.py": "key"}) == {}
    assert not [asked for asked in store.asked if asked.endswith(f"artifacts/{number}/zip")]


@pytest.mark.feature("mutation-gate-keeps-results")
def test_a_store_that_cannot_be_reached_keeps_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refuse(endpoint: str, timeout: int = 60) -> bytes:
        raise subprocess.CalledProcessError(1, ["gh"], stderr=b"HTTP 502")

    monkeypatch.setattr(ci_test_plan, "_api", refuse)
    assert kept.load(REPOSITORY, {"scripts/a.py": "key"}) == {}
    assert (
        "::warning title=Kept mutation results::The store cannot be read: CalledProcessError" in capsys.readouterr().out
    )


@pytest.mark.feature("mutation-gate-keeps-results")
@pytest.mark.parametrize("lost", [1, 2, 3])
@pytest.mark.parametrize("read", ["artifacts/{}/zip", "runs/{}"], ids=["download", "run"])
def test_one_lost_record_is_named_and_every_other_one_still_counts(
    store: Store, capsys: pytest.CaptureFixture[str], lost: int, read: str
) -> None:
    for number in (1, 2, 3):
        store.add(packed({f"key-{number}": {"path": f"scripts/{number}.py", "rows": [row(str(number))]}}))
    store.lost = (read.format(lost),)
    earlier: dict[str, list[dict[str, Any]]] = {}
    found = kept.load(REPOSITORY, {f"scripts/{number}.py": f"key-{number}" for number in (1, 2, 3)}, earlier)
    assert found == earlier == {f"scripts/{number}.py": [row(str(number))] for number in {1, 2, 3} - {lost}}
    said = capsys.readouterr().out
    assert said.count("::warning title=Kept mutation results::") == 1
    assert f"::Record {lost} of run {lost} is lost, the others still count: TimeoutExpired: " in said


@pytest.mark.feature("mutation-gate-keeps-results")
def test_a_store_that_loses_every_record_is_asked_for_five_and_keeps_nothing(store: Store) -> None:
    for _ in range(8):
        store.add(packed(ENTRY))
    store.lost = ("/zip",)
    assert kept.load(REPOSITORY, {"scripts/a.py": "key"}) == {}
    assert len([asked for asked in store.asked if asked.endswith("/zip")]) == 5


@pytest.mark.feature("mutation-gate-keeps-results")
@pytest.mark.parametrize(
    "data",
    [
        b"no archive",
        packed([]),
        packed({"key": {"path": "scripts/a.py"}}),
        packed({**ENTRY, "bad": {"path": "scripts/b.py", "rows": [row("b1", "timeout")]}}),
        packed({**ENTRY, "bad": {"path": "scripts/b.py", "rows": [{**row("b1"), "lines": ["2"]}]}}),
        packed({**ENTRY, "bad": {"path": "scripts/b.py", "rows": [{**row("b1"), "name": 1}]}}),
        packed({**ENTRY, "bad": {"path": "scripts/b.py", "rows": [{**row("b1"), "fingerprint": None}]}}),
    ],
    ids=["archive", "list", "no rows", "unsettled", "lines", "name", "fingerprint"],
)
def test_a_record_that_cannot_be_read_keeps_nothing_and_an_older_one_still_counts(
    store: Store, capsys: pytest.CaptureFixture[str], data: bytes
) -> None:
    store.add(data)
    assert kept.load(REPOSITORY, {"scripts/a.py": "key"}) == {}
    assert "::warning title=Kept mutation results::One record cannot be read: " in capsys.readouterr().out
    store.data = {2: data, 1: packed(ENTRY)}
    store.runs[2] = run(2)
    assert kept.load(REPOSITORY, {"scripts/a.py": "key"}) == {"scripts/a.py": ENTRY["key"]["rows"]}


@pytest.mark.feature("mutation-gate-keeps-results")
def test_the_newest_five_records_are_read_and_the_newest_wins(store: Store) -> None:
    for number in range(1, 8):
        store.add(
            packed({f"only-{number}": {"path": "p", "rows": []}, "same": {"path": "p", "rows": [row(str(number))]}})
        )
    store.add(packed({"only-8": {"path": "p", "rows": []}}))
    store.expired = {8}
    wanted = {name: name for name in ("same", *(f"only-{number}" for number in range(1, 9)))}
    found = kept.load(REPOSITORY, wanted)
    assert sorted(found) == [*(f"only-{number}" for number in range(3, 8)), "same"]
    assert found["same"] == [row("7")]


@pytest.mark.feature("mutation-gate-keeps-results")
def test_a_kept_survivor_keeps_the_gate_red_until_a_clearance_covers_it(
    gate: Gate, monkeypatch: pytest.MonkeyPatch
) -> None:
    survivor = gate.names("scripts/a.py")[0]
    gate.status[survivor] = "survived"
    assert gate.run()["failed"] is True
    second = gate.run()
    assert (gate.graded, gate.code) == ([], 1)
    [found] = [entry for entry in second["files"] if entry["path"] == "scripts/a.py"]
    assert [failure["name"] for failure in found["failures"]] == [survivor]
    assert found["counts"] == {"survived": 1, "killed": 1}
    ruling = {f"scripts/a.py:{survivor}:": {"reader": "Standards", "reason": "No observable effect"}}
    monkeypatch.setattr(runner, "load_clearances", lambda root: ruling)
    third = gate.run()
    assert (gate.graded, gate.code, third["failed"]) == ([], 0, False)


@pytest.mark.feature("mutation-gate-keeps-results")
@pytest.mark.parametrize("status", ["timeout", "not checked", "suspicious", "memory limit"])
def test_a_file_with_an_unsettled_mutant_is_graded_again(gate: Gate, status: str) -> None:
    gate.status[gate.names("scripts/b.py")[1]] = status
    gate.run()
    assert gate.code == 1
    gate.status = {}
    gate.run()
    assert (gate.graded, gate.code) == (["scripts/b.py"], 0)


@pytest.mark.feature("mutation-gate-keeps-results")
def test_a_gate_that_lost_a_shard_is_red_and_keeps_nothing_it_cannot_count(gate: Gate) -> None:
    report = gate.run(lost=1)
    assert gate.code == 1
    named = [{"path": path, "reason": "no report from mutation shards 1"} for path in sorted(CHANGES)]
    assert report["not_mutated"] == named
    gate.run()
    assert (gate.graded, gate.code) == (sorted(CHANGES), 0)


@pytest.mark.feature("mutation-gate-keeps-results")
@pytest.mark.usefixtures("one_file")
def test_a_gate_without_any_report_names_every_file_it_planned_and_left(
    gate: Gate, capsys: pytest.CaptureFixture[str]
) -> None:
    assert plan.main() == 0
    out = gate.root / "none"
    assert merge.main([str(gate.root / "nothing"), "--shards", "2", "--output", str(out)]) == 1
    report = json.loads((out / "report.json").read_text())
    assert report["not_mutated"] == [
        {"path": "scripts/a.py", "reason": "no report from mutation shards 0, 1"},
        {"path": "scripts/b.py", "reason": kept.LEFT},
        {"path": "scripts/c.py", "reason": kept.LEFT},
    ]
    assert not (out / "kept.json").exists()


@pytest.mark.feature("mutation-gate-keeps-results")
def test_a_gate_without_any_report_names_a_changed_file_that_holds_no_function(gate: Gate) -> None:
    write(gate.root, {"scripts/bare.py": "ONE = 1\n", "tests/test_bare.py": "from scripts.bare import ONE\n"})
    gate.changes["scripts/bare.py"] = {1}
    assert plan.main() == 0
    out = gate.root / "none"
    assert merge.main([str(gate.root / "nothing"), "--shards", "1", "--output", str(out)]) == 1
    named = {entry["path"]: entry["reason"] for entry in json.loads((out / "report.json").read_text())["not_mutated"]}
    assert named == {
        **dict.fromkeys(CHANGES, "no report from mutation shards 0"),
        "scripts/bare.py": "no mutable functions",
    }


@pytest.mark.feature("mutation-gate-keeps-results")
def test_a_file_whose_rows_all_arrived_is_not_named_beside_a_lost_shard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(tmp_path, FILES)
    monkeypatch.chdir(tmp_path)
    keys, planned = {"scripts/a.py": "1", "scripts/b.py": "2"}, {"scripts/a.py": 1, "scripts/b.py": 2}
    rows = {"scripts/a.py": [row("a1")], "scripts/b.py": [row("b1")]}
    report = shard_report(rows, keys=keys, planned=planned, shard={"expected": 2, "graded": 2})
    folder = tmp_path / "mutation-report-0"
    folder.mkdir()
    (folder / "report.json").write_text(json.dumps(report))
    assert merge.main([str(tmp_path), "--shards", "2", "--output", str(tmp_path / "out")]) == 1
    merged = json.loads((tmp_path / "out/report.json").read_text())
    assert merged["not_mutated"] == [{"path": "scripts/b.py", "reason": "no report from mutation shards 1"}]


@pytest.mark.feature("mutation-gate-keeps-results")
def test_a_file_a_shard_graded_in_part_is_named_with_that_shard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(tmp_path, FILES)
    monkeypatch.chdir(tmp_path)
    keys, planned = {"scripts/a.py": "1"}, {"scripts/a.py": 2}
    report = shard_report({"scripts/a.py": [row("a1")]}, keys=keys, planned=planned, shard={"expected": 2, "graded": 1})
    folder = tmp_path / "mutation-report-0"
    folder.mkdir()
    (folder / "report.json").write_text(json.dumps(report))
    assert merge.main([str(tmp_path), "--shards", "1", "--output", str(tmp_path / "out")]) == 1
    merged = json.loads((tmp_path / "out/report.json").read_text())
    reason = "mutation shards 0 graded fewer mutants than they own"
    assert merged["not_mutated"] == [{"path": "scripts/a.py", "reason": reason}]


@pytest.mark.feature("mutation-gate-keeps-results")
def test_the_closing_job_reads_the_plan_before_it_merges() -> None:
    steps = mutation_run.jobs()["mutation"]["steps"]
    names = [step.get("name") for step in steps]
    first = names.index("Download planned mutation test selection")
    assert first < names.index("Merge the shard reports")
    assert steps[first]["with"]["name"] == "mutation-selection"


def owed(names: dict[str, int | list[int]]) -> dict[str, Any]:
    return {"shards": 2, "assignments": names, "costs": dict.fromkeys(names, 1.0)}


@pytest.mark.feature("mutation-gate-keeps-results")
def test_a_measured_plan_tells_which_files_a_lost_shard_left_short() -> None:
    report: dict[str, Any] = {"keys": {"scripts/a.py": "1", "scripts/b/__init__.py": "2", "scripts/c.py": "3"}}
    report["planned"] = {"scripts/c.py": 7}
    names: dict[str, int | list[int]] = {"scripts.a.x_f__mutmut_1": 0, "scripts.a.x_f__mutmut_2": [0, 1]}
    counted = kept.planned(report, owed({**names, "scripts.b.x_g__mutmut_1": 0, "scripts.z.x_g__mutmut_1": 0}))
    assert counted == {"planned": {"scripts/a.py": 3, "scripts/b/__init__.py": 1, "scripts/c.py": 7}}
    assert kept.planned(report, None) == {}
    assert kept.planned({}, owed(names)) == {}


def shard_report(rows: dict[str, list[dict[str, Any]]], **extra: Any) -> dict[str, Any]:
    graded = [{"path": path, "lines": [2], "rows": found} for path, found in rows.items()]
    return {"files": [], "not_mutated": [], "failed": False, "graded": graded, **extra}


@pytest.mark.feature("mutation-gate-keeps-results")
def test_whole_files_need_every_planned_row_and_combine_the_slices_of_one_mutant() -> None:
    planned = {"scripts/a.py": 3, "scripts/b.py": 2}
    first = shard_report({"scripts/a.py": [row("a1")], "scripts/b.py": [row("b1")]}, planned=planned)
    first["units"] = [{"path": "scripts/a.py", "lines": [2], "rows": [row("a2", "survived")]}]
    second = shard_report({}, planned=planned)
    second["units"] = [{"path": "scripts/a.py", "lines": [2], "rows": [row("a2")]}]
    assert merge.whole_files([first, second], missing=True) == {"scripts/a.py": [row("a1"), row("a2")]}
    assert merge.whole_files([first], missing=True) == {}


@pytest.mark.feature("mutation-gate-keeps-results")
def test_without_a_measured_plan_a_file_needs_every_shard_and_no_refusal() -> None:
    first = shard_report({"scripts/a.py": [row("a1")], "scripts/b.py": []})
    refusal = {"path": "scripts/a.py", "reason": "over budget"}
    assert merge.whole_files([first], missing=False) == {"scripts/a.py": [row("a1")], "scripts/b.py": []}
    assert merge.whole_files([first], missing=True) == {}
    assert merge.whole_files([first, {**shard_report({}), "not_mutated": [refusal]}], missing=False) == {
        "scripts/b.py": []
    }


@pytest.mark.feature("mutation-gate-keeps-results")
def test_kept_rows_stay_out_of_the_shard_measurement(gate: Gate) -> None:
    gate.run()
    write(gate.root, {"tests/test_b.py": FILES["tests/test_b.py"] + "CHANGED = 1\n"})
    gate.run()
    assert gate.graded == ["scripts/b.py"]
    assert [(report["shard"]["expected"], report["shard"]["graded"]) for report in gate.reports] == [(1, 1), (1, 1)]
    assert [report["kept"] for report in gate.reports] == [["scripts/a.py", "scripts/c.py"]] * 2
    held = [
        {entry["path"]: len(entry["rows"]) for entry in report["graded"] if entry["path"] != "scripts/b.py"}
        for report in gate.reports
    ]
    assert held == [{"scripts/a.py": 2, "scripts/c.py": 2}, {"scripts/a.py": 0, "scripts/c.py": 0}]


@pytest.mark.feature("mutation-gate-keeps-results")
@pytest.mark.usefixtures("one_file")
def test_a_statistics_part_sees_neither_a_kept_nor_a_left_file(gate: Gate) -> None:
    gate.status[gate.names("scripts/a.py")[0]] = "survived"
    gate.run()
    assert plan.main() == 0
    part = SharedStats(gate.root / "stats", "head", (0, 1))
    report = runner.run_gate(gate.root, CHANGES, gate.root / "part", 1080, stats=part)
    assert report["failed"] is False
    assert [entry["path"] for entry in report["files"]] == ["scripts/b.py"]
    assert report["not_mutated"] == []


@pytest.mark.feature("mutation-gate-keeps-results")
def test_a_kept_or_left_file_has_an_empty_saved_selection(gate: Gate, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(plan, "MUTANT_SECONDS", 1e6)
    gate.run()
    assert plan.main() == 0
    assert json.loads((gate.root / ".mutation-selection.json").read_text()) == {
        "scripts/a.py": [],
        "scripts/b.py": ["tests/test_b.py", "tests/test_b_more.py"],
        "scripts/c.py": [],
    }


@pytest.mark.feature("mutation-gate-keeps-results")
def test_a_run_without_the_switch_keeps_nothing_and_plans_every_file(
    gate: Gate, store: Store, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    gate.run()
    (gate.root / ".mutation-kept.json").unlink()
    store.asked.clear()
    monkeypatch.setenv("MUTATION_KEPT", "false")
    assert plan.main() == 0
    assert store.asked == []
    assert not (gate.root / ".mutation-kept.json").exists()
    assert all(json.loads((gate.root / ".mutation-selection.json").read_text()).values())
    stats = SharedStats(gate.root / "stats", "head")
    report = runner.run_gate(gate.root, CHANGES, tmp_path / "plain/mutation-report-0", 1080, stats=stats)
    assert not {"keys", "kept", "planned"} & report.keys()
    assert merge.main([str(tmp_path / "plain"), "--shards", "1", "--output", str(tmp_path / "merged")]) == 0
    assert not (tmp_path / "merged/kept.json").exists()


@pytest.mark.feature("mutation-gate-keeps-results")
def test_an_import_loads_its_packages_and_a_relative_one_starts_at_the_folder_of_its_file(tmp_path: Path) -> None:
    files = ["top.py", "top/__init__.py", "top/mid/__init__.py", "top/mid/low.py", "tests/near.py", "near.py"]
    write(tmp_path, {**dict.fromkeys(files, "A = 1\n"), "tests/test_x.py": "from . import near\nimport top.mid.low\n"})
    tree = kept.Tree(tmp_path)
    assert list(tree.held("top.mid.low")) == files[:4]
    assert tree.imports("tests/test_x.py") == {"tests/near.py", *files[:4]}


@pytest.mark.feature("mutation-gate-keeps-results")
def test_files_that_import_each_other_are_each_named_once(tmp_path: Path) -> None:
    files = {
        "tests/conftest.py": "",
        "tests/one.py": "import tests.two\nimport scripts.far\n",
        "tests/two.py": "import tests.one\n",
        "scripts/far.py": "",
    }
    write(tmp_path, files)
    reached = kept.Tree(tmp_path).reached(["tests/one.py", "tests/gone.py"], ("tests/",))
    assert reached == ["tests/conftest.py", "tests/one.py", "tests/two.py"]


@pytest.mark.feature("mutation-gate-keeps-results")
def test_a_hook_module_the_grading_code_loads_and_the_name_of_the_mutation_tool_are_in_the_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []

    def installed(name: str) -> str:
        asked.append(name)
        return "1"

    monkeypatch.setattr(kept, "version", installed)
    write(tmp_path, {**FILES, "scripts/base.py": "import hooks.deep\n", "hooks/deep.py": "DEEP = 1\n"})
    before = kept.keys(tmp_path, LINES, SELECTED)
    write(tmp_path, {"hooks/deep.py": "DEEP = 2\n"})
    assert kept.keys(tmp_path, LINES, SELECTED) != before
    assert set(asked) == {"mutmut"}


@pytest.mark.feature("mutation-gate-keeps-results")
def test_a_record_with_an_unsettled_row_is_refused_with_its_reason(capsys: pytest.CaptureFixture[str]) -> None:
    held: dict[str, list[dict[str, Any]]] = {}
    kept.merge_record(held, packed({"bad": {"path": "scripts/b.py", "rows": [row("b1", "timeout")]}}))
    assert held == {}
    assert capsys.readouterr().out == (
        "::warning title=Kept mutation results::One record cannot be read: ValueError: a kept row is not settled\n"
    )


@pytest.mark.feature("mutation-gate-keeps-results")
def test_a_shard_records_the_keys_the_kept_files_and_the_rows_each_owes(tmp_path: Path) -> None:
    rows = {"scripts/a.py": [row("a1"), row("a2")]}
    kept.write_plan(tmp_path, dict.fromkeys(CHANGES, "key"), rows, ["scripts/b.py"])
    share = kept.take(tmp_path, dict(CHANGES), 0, None)
    assert share.record == {
        "keys": {"scripts/a.py": "key", "scripts/b.py": "key"},
        "kept": ["scripts/a.py"],
        "planned": {"scripts/a.py": 2},
        "expected": {"a1": {"path": "scripts/a.py", "units": 1}, "a2": {"path": "scripts/a.py", "units": 1}},
    }


@pytest.mark.feature("mutation-gate-keeps-results")
def test_a_note_tells_a_kept_file_from_one_without_functions() -> None:
    assert kept.note({"kept": ["a.py"]}, "a.py") == "kept from an earlier gate"
    assert kept.note({"kept": ["a.py"]}, "b.py") == "no mutable functions"
    assert kept.note({}, "a.py") == "no mutable functions"


@pytest.mark.feature("mutation-gate-keeps-results")
def test_the_merge_counts_the_files_kept_graded_left_and_not_completely_graded(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(tmp_path, FILES)
    planned = {"keys": dict.fromkeys(CHANGES, "exact-key"), "kept": ["scripts/a.py"], "not_mutated": []}
    refused = {"not_mutated": [{"path": "d.py", "reason": kept.LEFT}, {"path": "e.py", "reason": "over budget"}]}
    whole = {"scripts/a.py": [row("a1")], "scripts/b.py": [row("b1")]}
    kept.save(tmp_path, tmp_path / "kept.json", [planned, refused], whole)
    assert capsys.readouterr().out == (
        "Mutation files kept from earlier gates: 1; graded by this gate: 1; left for the next gate: 1\n"
        "Mutation files planned but not completely graded: 1\n"
    )


DEV_GATE = "github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/dev'"


@pytest.mark.feature("mutation-gate-keeps-results")
def test_only_the_gate_on_dev_plans_with_kept_results() -> None:
    steps = {step.get("name"): step for step in mutation_run.jobs()["mutation-plan"]["steps"]}
    assert steps["Size mutation shards from stored timings"]["env"]["MUTATION_KEPT"] == f"${{{{ {DEV_GATE} }}}}"
    assert ".mutation-kept.json" in steps["Upload planned mutation test selection"]["with"]["path"].split()


@pytest.mark.feature("mutation-gate-keeps-results")
@pytest.mark.parametrize(
    "job, before, path",
    [
        ("mutation-plan", "Keep the files the only shard graded for the next gate", ".mutation-merged/kept.json"),
        ("mutation", "Merge the shard reports", ".mutation-gate/kept.json"),
    ],
)
def test_a_red_gate_uploads_the_kept_files(job: str, before: str, path: str) -> None:
    steps = {step.get("name"): step for step in mutation_run.jobs()[job]["steps"]}
    upload = steps["Upload the graded files for the next gate"]
    names = list(steps)
    assert names.index(before) < names.index(upload["name"])
    assert upload["if"].startswith("always() && ")
    assert DEV_GATE in upload["if"]
    assert upload["with"]["name"] == kept.ARTIFACT
    assert upload["with"]["path"] == path
    assert upload["with"]["if-no-files-found"] == "ignore"
    folder = path.partition("/")[0]
    assert f"--output {folder}" in steps[before]["run"]
