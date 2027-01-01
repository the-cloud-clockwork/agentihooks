import copy
import hashlib
import json
import os
import subprocess
import sys
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest

from scripts import dep_manifest
from scripts.ci_lab import digests, expand_tests, pass_times, scheduler
from scripts.ci_lab.batch_record import shard_options
from scripts.ci_lab.digests import Toolchain
from scripts.ci_lab.objects import LocalObjects, manifest_folder
from scripts.ci_lab.units import Priority, Unit
from tests.ci_lab import test_scheduler as fixtures

ALPHA = "def first():\n    return 1\n\n\ndef second():\n    return 2\n"
FILES = {
    "pyproject.toml": "[project]\nname = 'fixture'\n",
    ".github/test-requirements.lock": "version = 1\n",
    "scripts/alpha.py": ALPHA,
    "scripts/data.json": "{}\n",
    "hooks/beta.py": "def run():\n    return 3\n",
    "tests/conftest.py": "import pytest\n",
    "tests/helpers.py": "VALUE = 1\n",
    "tests/test_alpha.py": "def test_first():\n    pass\n\n\ndef test_second():\n    pass\n",
    "tests/test_beta.py": "def test_run():\n    pass\n\n\ndef test_spawn():\n    pass\n",
    "tests/test_group.py": "def test_one():\n    pass\n",
    "tests/fixtures/sample.txt": "sample\n",
    "docs/guide.md": "guide\n",
    "tool.py": "TOOL = 1\n",
    ".github/workflows/test.yml": "on: push\n",
}
UNITS = [
    "hooks/beta.py::<module>",
    "hooks/beta.py::run",
    "scripts/alpha.py::<module>",
    "scripts/alpha.py::first",
    "scripts/alpha.py::second",
]
MANIFEST: dict[str, Any] = {
    "version": 2,
    "commit": "base",
    "environment": "py312",
    "units": UNITS,
    "tests": {
        "tests/test_alpha.py::test_first": {"units": [2, 3], "files": [], "escapes": False},
        "tests/test_alpha.py::test_second": {"units": [2, 4], "files": [], "escapes": False},
        "tests/test_beta.py::test_run": {"units": [0, 1], "files": ["scripts/data.json"], "escapes": False},
        "tests/test_beta.py::test_spawn": {"units": [], "files": ["docs/guide.md"], "escapes": True},
        "tests/test_group.py::TestGroup::test_one@fakeredis": {"units": [0], "files": [], "escapes": False},
    },
    "lines": {},
}
EVERY_TEST = set(MANIFEST["tests"])
FIRST, SECOND, RUN, SPAWN, ONE = MANIFEST["tests"]


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=lab", "-c", "user.email=lab@example.invalid", "-c", "commit.gpgsign=false", *args],
        cwd=root,
        check=True,
        capture_output=True,
    )


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    for path, text in FILES.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text)
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "base")
    return tmp_path


def _tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file() and ".git" not in path.relative_to(root).parts
    }


def _plant(root: Path, path: str, content: bytes | None, manifest: dict[str, Any] = MANIFEST) -> set[str]:
    before = expand_tests.fingerprints(manifest, _tree(root))
    if content is None:
        (root / path).unlink()
    else:
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_bytes(content)
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "plant")
    after = expand_tests.fingerprints(manifest, _tree(root))
    assert set(before) == set(after) == set(manifest["tests"])
    return {test for test in before if before[test] != after[test]}


def test_function_body_change_rekeys_only_its_covering_tests(repository: Path) -> None:
    rekeyed = _plant(repository, "scripts/alpha.py", ALPHA.replace("return 1", "return 10").encode())
    assert rekeyed == {"tests/test_alpha.py::test_first", "tests/test_beta.py::test_spawn"}


@pytest.mark.feature("tracked-test-lock-cache-keys")
@pytest.mark.parametrize("path", [".github/test-requirements.lock", "pyproject.toml"])
def test_lockfile_change_rekeys_every_test(repository: Path, path: str) -> None:
    assert _plant(repository, path, b"changed\n") == EVERY_TEST


@pytest.mark.feature("tracked-test-lock-cache-keys")
def test_lockfile_removal_rekeys_every_test(repository: Path) -> None:
    assert _plant(repository, ".github/test-requirements.lock", None) == EVERY_TEST


@pytest.mark.feature("test-install-inputs-cache-keys")
@pytest.mark.parametrize("path", [".github/test-excludes.txt", ".github/test-constraints.txt"])
def test_a_test_excludes_or_constraints_change_rekeys_every_test(repository: Path, path: str) -> None:
    assert _plant(repository, path, b"old\n") == EVERY_TEST
    assert _plant(repository, path, b"new\n") == EVERY_TEST


@pytest.mark.parametrize(
    ("path", "content", "expected"),
    [
        ("scripts/alpha.py", ALPHA.replace("return 1", "return 10").encode(), {FIRST, SPAWN}),
        ("scripts/alpha.py", ALPHA.replace("return 1", "return '\xff'").encode("latin-1"), {FIRST, SPAWN}),
        ("scripts/alpha.py", ALPHA + "\n\ndef third():\n    return 3\n", {FIRST, SECOND, SPAWN}),
        ("scripts/alpha.py", "LIMIT = 2\n\n\n" + ALPHA, {FIRST, SECOND, SPAWN}),
        ("scripts/data.json", '{"changed": true}\n', {RUN, SPAWN}),
        ("hooks/beta.py", None, {RUN, ONE, SPAWN}),
        ("hooks/gamma.py", "def other():\n    return 4\n", {SPAWN}),
        (
            "tests/test_alpha.py",
            FILES["tests/test_alpha.py"] + "\n\ndef test_third():\n    pass\n",
            {FIRST, SECOND, SPAWN},
        ),
        ("tests/test_alpha.py", "def broken(:\n", {FIRST, SECOND, SPAWN}),
        ("tests/test_group.py", None, {ONE, SPAWN}),
        ("tests/conftest.py", "import os\n", EVERY_TEST),
        ("tests/helpers.py", "VALUE = 2\n", EVERY_TEST),
        ("tests/fixtures/sample.txt", "changed\n", {SPAWN}),
        ("docs/guide.md", "changed\n", {SPAWN}),
        ("docs/notes.md", "notes\n", set()),
        ("tool.py", "TOOL = 2\n", EVERY_TEST),
        (".github/helper.py", "HELPER = 1\n", EVERY_TEST),
        (".github/test-requirements.lock", "version = 2\n", EVERY_TEST),
    ],
)
def test_rekeyed_tests_match_the_manifest_invalidation(
    repository: Path, path: str, content: str | bytes | None, expected: set[str]
) -> None:
    planted = content.encode() if isinstance(content, str) else content
    rekeyed = _plant(repository, path, planted)
    assert rekeyed == expected
    assert dep_manifest.invalidated(MANIFEST, dep_manifest.changes(repository, "HEAD^", "HEAD"))[0] == expected


@pytest.mark.feature("gate-follows-changed-names")
@pytest.mark.parametrize(
    ("path", "content", "expected"),
    [
        ("scripts/alpha.py", "LIMIT = 2\n\n\n" + ALPHA, EVERY_TEST),
        ("scripts/alpha.py", ALPHA.replace("return 1", "return 10"), EVERY_TEST),
        ("scripts/alpha.py", ALPHA.replace("return 2", "return 20"), {SECOND, SPAWN}),
        ("hooks/gamma.py", "LIMIT = 4\n", EVERY_TEST),
    ],
    ids=["constant", "function-run-while-loading", "other-function", "new-module"],
)
def test_code_that_runs_while_modules_load_rekeys_every_test_of_a_record_that_names_it(
    repository: Path, path: str, content: str, expected: set[str]
) -> None:
    manifest = {**MANIFEST, "loading": ["scripts/alpha.py::first"]}
    assert _plant(repository, path, content.encode(), manifest) == expected


@pytest.mark.feature("gate-follows-changed-names")
@pytest.mark.parametrize(("path", "expected"), [("docs/notes.md", {FIRST}), ("docs/guide.md", {SPAWN})])
def test_a_folder_a_test_listed_rekeys_it_only_when_it_holds_other_names(
    repository: Path, path: str, expected: set[str]
) -> None:
    manifest = copy.deepcopy(MANIFEST)
    manifest["tests"][FIRST]["files"].append("docs/")
    assert _plant(repository, path, b"changed\n", manifest) == expected


def test_a_change_to_an_imported_test_module_rekeys_the_importing_tests(repository: Path) -> None:
    (repository / "tests/helpers.py").write_text("from tests.test_alpha import test_first as reused\n")
    (repository / "tests/test_import.py").write_text("from . import helpers\n\n\ndef test_reuse():\n    pass\n")
    manifest = copy.deepcopy(MANIFEST)
    manifest["tests"]["tests/test_import.py::test_reuse"] = {"units": [], "files": [], "escapes": False}
    cycle = FILES["tests/test_alpha.py"] + "\n\nfrom tests.test_import import test_reuse\n"
    assert _plant(repository, "tests/test_alpha.py", cycle.encode(), manifest) == {
        FIRST,
        SECOND,
        SPAWN,
        "tests/test_import.py::test_reuse",
    }


def test_workflow_change_rekeys_nothing_while_the_invocation_rekeys_every_test(repository: Path) -> None:
    assert _plant(repository, ".github/workflows/test.yml", b"on: pull_request\n") == set()
    tree = _tree(repository)
    default = expand_tests.fingerprints(MANIFEST, tree)
    other = expand_tests.fingerprints(MANIFEST, tree, (*expand_tests.PYTEST_INVOCATION, "-x"))
    assert {test for test in default if default[test] != other[test]} == EVERY_TEST


@pytest.mark.feature("lab-test-key-follows-workflow-reads")
@pytest.mark.parametrize("reader", [FIRST, SPAWN])
def test_a_workflow_file_a_test_read_rekeys_only_that_test(repository: Path, reader: str) -> None:
    path = ".github/workflows/smoke.yml"
    (repository / path).write_text("on: push\n")
    manifest = copy.deepcopy(MANIFEST)
    manifest["tests"][reader]["files"].append(path)
    assert _plant(repository, path, b"on: push\n\n", manifest) == {reader}


def test_a_test_that_opened_files_outside_the_manifest_is_keyed_on_the_measured_tree(repository: Path) -> None:
    manifest = copy.deepcopy(MANIFEST)
    manifest["tests"]["tests/test_alpha.py::test_second"]["outside"] = ["/var/cache/sample"]
    assert _plant(repository, "scripts/data.json", b"[]\n", manifest) == {
        "tests/test_alpha.py::test_second",
        "tests/test_beta.py::test_run",
        "tests/test_beta.py::test_spawn",
    }


@pytest.mark.feature("packed-manifest-outside-files")
def test_a_packed_then_unpacked_record_with_outside_files_stays_keyed_on_the_measured_tree(repository: Path) -> None:
    manifest = copy.deepcopy(MANIFEST)
    manifest["tests"][SECOND]["outside"] = ["docs/guide.md"]
    unpacked = dep_manifest.unpack(dep_manifest.pack(copy.deepcopy(manifest)))
    assert unpacked == manifest
    assert _plant(repository, "scripts/data.json", b"[]\n", unpacked) == {SECOND, RUN, SPAWN}


@pytest.mark.parametrize(
    ("record", "expected"),
    [
        ({"units": [], "files": [], "escapes": False}, False),
        ({"units": [], "files": []}, True),
        ({"units": [], "files": [], "escapes": False, "outside": []}, False),
        ({"units": [], "files": [], "escapes": True}, True),
        ({"units": [], "files": [], "escapes": False, "outside": ["/etc/hosts"]}, True),
    ],
)
def test_broad_reads_the_tracer_signals(record: dict[str, Any], expected: bool) -> None:
    assert expand_tests.broad(record) is expected


@pytest.mark.feature("lab-fingerprints-hash-once-per-call")
def test_fingerprints_are_golden() -> None:
    tree = {
        "pyproject.toml": b"[project]\n",
        "scripts/alpha.py": ALPHA.encode(),
        "tests/test_alpha.py": FILES["tests/test_alpha.py"].encode(),
    }
    manifest = {
        "units": ["scripts/alpha.py::<module>", "scripts/alpha.py::first"],
        "tests": {
            "tests/test_alpha.py::test_first": {"units": [0, 1], "files": ["scripts/data.json"], "escapes": False},
            "tests/test_alpha.py::test_second": {"units": [], "files": [], "escapes": True},
        },
    }
    assert expand_tests.fingerprints(manifest, tree) == {
        "tests/test_alpha.py::test_first": "26be5a21d92f4a271db030480fc95588713afd1322aaa54c075d78c68b43497b",
        "tests/test_alpha.py::test_second": "953aef6e9261c6b4607a23f5330170d3469ac1cfb5680acfa5b510599ec4090a",
    }


class _CountingTree(Mapping[str, bytes]):
    """A tree wrapper counting the ``get`` reads ``_blob`` makes against each path."""

    def __init__(self, data: Mapping[str, bytes]) -> None:
        self._data = dict(data)
        self.reads: dict[str, int] = {}

    def get(self, path: str, default: bytes | None = None) -> bytes | None:  # pyright: ignore[reportIncompatibleMethodOverride]
        self.reads[path] = self.reads.get(path, 0) + 1
        return self._data.get(path, default)

    def __getitem__(self, path: str) -> bytes:
        return self._data[path]

    def __iter__(self) -> Iterator[str]:
        return iter(self._data)

    def __len__(self) -> int:
        return len(self._data)


def _manifest_sharing_one_file(count: int) -> dict[str, Any]:
    return {
        "units": [],
        "tests": {
            f"tests/test_shared.py::test_{index}": {"units": [], "files": ["data/shared.json"], "escapes": False}
            for index in range(count)
        },
    }


@pytest.mark.feature("lab-fingerprints-hash-once-per-call")
def test_fingerprints_hashes_a_shared_opened_file_the_same_number_of_times_for_few_or_many_tests() -> None:
    contents = {"data/shared.json": b"{}\n", "tests/test_shared.py": b"def test_0():\n    pass\n"}
    few = _CountingTree(contents)
    expand_tests.fingerprints(_manifest_sharing_one_file(2), few)
    many = _CountingTree(contents)
    expand_tests.fingerprints(_manifest_sharing_one_file(30), many)
    assert few.reads["data/shared.json"] == many.reads["data/shared.json"]


def _keyed_manifest(count: int) -> dict[str, Any]:
    units = ["scripts/alpha.py::second", "scripts/gone.py::lost", "scripts/alpha.py::first", "scripts/alpha.py::first"]
    record = {"units": [3, 0, 1, 2, 0], "files": ["scripts/é.json", "data/none.txt"], "escapes": False}
    listed = {f"tests/test_alpha.py::test_é[{index}]": record for index in range(count)}
    return {"units": units, "loading": ["scripts/alpha.py::first"], "tests": listed}


KEYED_TREE = {
    "scripts/alpha.py": ALPHA.encode(),
    "scripts/é.json": b"{}\n",
    "tests/test_alpha.py": FILES["tests/test_alpha.py"].encode(),
}


@pytest.mark.feature("lab-fingerprints-hash-once-per-call")
def test_fingerprints_writes_the_text_of_a_unit_and_a_file_once_for_few_or_many_tests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    written: list[str] = []
    dumps = json.dumps

    def counting(*args: Any, **options: Any) -> str:
        written.append(dumps(*args, **options))
        return written[-1]

    monkeypatch.setattr(json, "dumps", counting)
    found: list[tuple[int, int]] = []
    for count in (2, 30):
        written.clear()
        expand_tests.fingerprints(_keyed_manifest(count), KEYED_TREE)
        found.append((sum("alpha.py::second" in text for text in written), sum("none.txt" in text for text in written)))
    assert found[0] == found[1]


@pytest.mark.feature("lab-fingerprints-hash-once-per-call")
@pytest.mark.parametrize("escapes", [False, True])
def test_a_fingerprint_is_the_sha256_of_the_canonical_json_of_its_record(
    monkeypatch: pytest.MonkeyPatch, escapes: bool
) -> None:
    manifest = _keyed_manifest(1)
    ((test, record),) = manifest["tests"].items()
    record["escapes"] = escapes
    record["files"] = [*record["files"], "./", "scripts/", "gone/"]
    monkeypatch.setattr(expand_tests, "_unit_keys", lambda *_: ["b" * 64, None, "a" * 64, "a" * 64])
    monkeypatch.setattr(expand_tests, "_loaded_key", lambda *_: "c" * 64)
    outer = {
        "invocation": list(expand_tests.PYTEST_INVOCATION),
        "files": dict.fromkeys(dep_manifest.GLOBAL_FILES),
    }
    trees = [path for path in KEYED_TREE if path.startswith(expand_tests.BROAD_TREES)]
    blobs = {path: hashlib.sha256(content).hexdigest() for path, content in KEYED_TREE.items()}
    folders = {"./": ["scripts", "tests"], "scripts/": ["alpha.py", "é.json"], "gone/": []}
    blobs.update({folder: _canonical(names) for folder, names in folders.items()})
    expected: dict[str, object] = {
        "test": test,
        "shared": _canonical(outer),
        "files": {path: blobs.get(path) for path in (*record["files"], "tests/test_alpha.py")},
    }
    if escapes:
        expected["tree"] = _canonical({path: blobs[path] for path in trees})
    else:
        expected["loaded"] = "c" * 64
        expected["units"] = {
            "scripts/alpha.py::first": "a" * 64,
            "scripts/alpha.py::second": "b" * 64,
            "scripts/gone.py::lost": None,
        }
    assert expand_tests.fingerprints(manifest, KEYED_TREE) == {test: _canonical(expected)}


def _canonical(record: object) -> str:
    return hashlib.sha256(json.dumps(record, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


@pytest.mark.feature("lab-fingerprints-hash-once-per-call")
def test_fingerprints_keys_a_missing_opened_file_the_same_as_a_tree_that_never_held_it() -> None:
    manifest = {
        "units": [],
        "tests": {"tests/test_missing.py::test_one": {"units": [], "files": ["data/outside.txt"], "escapes": False}},
    }
    tree_without = {"tests/test_missing.py": b"def test_one():\n    pass\n"}
    tree_with = {**tree_without, "data/outside.txt": b"content\n"}
    lacking = expand_tests.fingerprints(manifest, tree_without)
    still_lacking = expand_tests.fingerprints(manifest, dict(tree_without))
    holding = expand_tests.fingerprints(manifest, tree_with)
    assert lacking == still_lacking
    assert lacking != holding


@pytest.mark.feature("lab-mutant-unit-unlisted-tests")
def test_unlisted_hashes_each_test_module_that_holds_no_manifest_test_with_its_conftests_and_imports() -> None:
    added = {
        "tests/test_new.py": b"from tests.helpers import VALUE\n\n\ndef test_new():\n    assert VALUE\n",
        "tests/inner/test_deep.py": b"",
        "tests/inner/conftest.py": b"",
        "conftest.py": b"ROOT = 1\n",
    }
    others = {
        "tests/test_data.json": b"{}\n",
        "scripts/test_tool.py": b"TOOL = 1\n",
        "tests/unused.py": b"X = 1\n",
        "tests/other/conftest.py": b"",
    }
    tree = {path: text.encode() for path, text in FILES.items()} | added | others
    outside = (
        "pyproject.toml",
        ".github/test-requirements.lock",
        "docs/guide.md",
        "tool.py",
        ".github/workflows/test.yml",
    )
    assert expand_tests.unlisted_test_hashes(MANIFEST, tree) == {
        path: hashlib.sha256(text).hexdigest() for path, text in tree.items() if path not in outside
    }


@pytest.mark.feature("lab-mutant-unit-unlisted-reads")
def test_unlisted_hashes_every_measured_and_test_tree_file_only_while_a_test_module_holds_no_manifest_test() -> None:
    tree = {path: text.encode() for path, text in FILES.items()}
    assert expand_tests.unlisted_test_hashes(MANIFEST, tree) == {}
    tree["tests/test_new.py"] = b"def test_new():\n    pass\n"
    trees = [
        "scripts/alpha.py",
        "scripts/data.json",
        "hooks/beta.py",
        "tests/conftest.py",
        "tests/helpers.py",
        "tests/test_alpha.py",
        "tests/test_beta.py",
        "tests/test_group.py",
        "tests/fixtures/sample.txt",
        "tests/test_new.py",
    ]
    assert expand_tests.unlisted_test_hashes(MANIFEST, tree) == {
        path: hashlib.sha256(tree[path]).hexdigest() for path in trees
    }


@pytest.mark.feature("lab-mutant-unit-unlisted-tests")
def test_unlisted_keys_every_test_module_the_mutant_runner_runs(repository: Path) -> None:
    extra = {"tests/inner/test_deep.py": "", "tests/test_data.json": "{}\n", "scripts/test_tool.py": "TOOL = 1\n"}
    for path, text in extra.items():
        (repository / path).parent.mkdir(parents=True, exist_ok=True)
        (repository / path).write_text(text)
    _git(repository, "add", "-A")
    _git(repository, "commit", "-qm", "extra")
    tree = _tree(repository)
    runs = expand_tests.unlisted_modules({"tests": {}}, tree)
    assert set(runs) <= set(expand_tests.unlisted_test_hashes({"tests": {}}, tree))
    assert "tests/inner/test_deep.py" in runs


@pytest.mark.feature("lab-mutation-units-work-on-the-change")
def test_unlisted_modules_lists_the_test_modules_that_hold_no_manifest_test() -> None:
    tree = {path: text.encode() for path, text in FILES.items()}
    assert expand_tests.unlisted_modules(MANIFEST, tree) == []
    added = ["tests/test_new.py", "tests/inner/test_deep.py", "tests/new_helper.py", "scripts/test_tool.py"]
    tree.update(dict.fromkeys(added, b""))
    found = expand_tests.unlisted_modules(MANIFEST, tree)
    assert found == ["tests/inner/test_deep.py", "tests/test_new.py"]
    assert set(found) <= set(expand_tests.unlisted_test_hashes(MANIFEST, tree))
    assert expand_tests.unlisted_modules({"tests": {}}, tree) == [
        "tests/inner/test_deep.py",
        "tests/test_alpha.py",
        "tests/test_beta.py",
        "tests/test_group.py",
        "tests/test_new.py",
    ]


def _manifest(*tests: str) -> dict[str, Any]:
    return {"tests": {test: {"units": [], "files": [], "escapes": False} for test in tests}}


def test_each_file_under_the_budget_is_one_batch() -> None:
    manifest = _manifest("tests/test_b.py::TestB::test_two", "tests/test_a.py::test_one", "tests/test_b.py::test_one")
    durations = {
        "tests/test_a.py::test_one": 3.0,
        "tests/test_b.py::test_one": 4.0,
        "tests/test_b.py::TestB::test_two": 6.0,
    }
    assert expand_tests.batches(manifest, durations, 10.0) == [
        ("tests/test_a.py::test_one",),
        ("tests/test_b.py::TestB::test_two", "tests/test_b.py::test_one"),
    ]


@pytest.mark.parametrize(
    ("seconds", "target", "expected"),
    [
        ([5.0, 5.0, 5.0, 5.0], 10.0, [("a", "c"), ("b", "d")]),
        ([6.0, 6.0, 6.0, 1.0], 10.0, [("a", "d"), ("b",), ("c",)]),
        ([3.0, 3.0, 2.0, 2.0, 2.0], 6.0, [("a", "e"), ("b",), ("c", "d")]),
        ([30.0, 30.0, 1.0], 10.0, [("a",), ("b",), ("c",)]),
        ([1.0, 5.0, 5.0], 5.0, [("b",), ("c",), ("a",)]),
    ],
)
def test_an_over_budget_file_splits_into_the_fewest_balanced_parts(
    seconds: list[float], target: float, expected: list[tuple[str, ...]]
) -> None:
    names = [f"tests/test_slow.py::test_{letter}" for letter in "abcde"[: len(seconds)]]
    durations = dict(zip(names, seconds, strict=True))
    found = expand_tests.batches(_manifest(*names), durations, target)
    assert [tuple(name[-1] for name in batch) for batch in found] == expected


def test_a_file_at_the_budget_stays_whole() -> None:
    names = ["tests/test_even.py::test_a", "tests/test_even.py::test_b"]
    assert expand_tests.batches(_manifest(*names), dict.fromkeys(names, 5.0), 10.0) == [tuple(names)]


def test_a_grouped_file_stays_whole_over_the_budget() -> None:
    names = ["tests/test_group.py::test_a@fakeredis", "tests/test_group.py::test_b@fakeredis"]
    durations = {"tests/test_group.py::test_a": 8.0, "tests/test_group.py::test_b": 8.0}
    assert expand_tests.batches(_manifest(*names), durations, 10.0) == [tuple(names)]


def test_a_test_without_a_duration_counts_zero_seconds() -> None:
    names = ["tests/test_new.py::test_known", "tests/test_new.py::test_unknown"]
    durations = {"tests/test_new.py::test_known": 5.0}
    assert expand_tests.batches(_manifest(*names), durations, 5.5) == [tuple(names)]


def _named(batches: list[tuple[str, ...]]) -> list[str]:
    return ["".join(name.removesuffix("@fakeredis")[-1] for name in batch) for batch in batches]


@pytest.mark.feature("lab-scheduler-test-units")
@pytest.mark.parametrize(
    ("seconds", "expected"),
    [
        ({"a": 4.0, "b": 6.0, "c": 1.0}, ["ab", "c"]),
        ({"a": 4.0, "b": 6.5, "c": 3.5}, ["a", "bc"]),
        ({"a": 1.0, "b": 11.0, "c": 1.0}, ["ac", "b"]),
        ({"a": 1.0, "c": 4.0}, ["abc"]),
        ({"a": 2.0, "c": 7.0}, ["ab", "c"]),
        ({"a": 12.0, "c": 12.0}, ["a", "b", "c"]),
        ({}, ["a", "b", "c"]),
    ],
    ids=["full", "next", "over-the-limit", "untimed-fits", "untimed-fills-the-unit", "untimed-over", "no-times"],
)
def test_small_files_join_in_path_order_up_to_the_target(seconds: dict[str, float], expected: list[str]) -> None:
    names = [f"tests/test_{letter}.py::test_{letter}" for letter in "abc"]
    names[1] += "@fakeredis"
    durations = {f"tests/test_{letter}.py::test_{letter}": value for letter, value in seconds.items()}
    cut = expand_tests.batches(_manifest(*names), durations, 10.0)
    assert _named(expand_tests.joined(cut, durations, 10.0)) == expected


@pytest.mark.feature("lab-scheduler-test-units")
def test_the_parts_of_a_split_file_join_no_other_file() -> None:
    names = [f"tests/test_b.py::test_{letter}" for letter in "bcd"]
    every = ["tests/test_a.py::test_a", *names, "tests/test_e.py::test_e"]
    durations = {**dict.fromkeys(every, 1.0), names[0]: 8.0, names[1]: 3.0}
    cut = expand_tests.batches(_manifest(*every), durations, 10.0)
    assert _named(cut) == ["a", "b", "cd", "e"]
    assert _named(expand_tests.joined(cut, durations, 10.0)) == ["ae", "b", "cd"]


@pytest.mark.feature("lab-scheduler-test-units")
def test_a_joined_unit_is_keyed_by_every_member_and_a_changed_module_runs_whole_alone(
    repository: Path,
) -> None:
    tree = _tree(repository)
    blobs = {path: f"blob of {path}" for path in tree}
    former = {**blobs, "tests/test_group.py": "older"}
    durations = dict.fromkeys(EVERY_TEST, 1.0)
    keys = expand_tests.fingerprints(MANIFEST, tree)
    found = expand_tests.units(MANIFEST, tree, blobs, durations, TOOLCHAIN, former, join=True)
    alone = expand_tests.units(MANIFEST, tree, blobs, durations, TOOLCHAIN, former)

    members = (FIRST, SECOND, RUN, SPAWN)
    assert [unit.members for unit in alone] == [(FIRST, SECOND), (RUN, SPAWN), ("tests/test_group.py",)]
    assert [unit.members for unit in found] == [members, ("tests/test_group.py",)]
    assert found[-1] == alone[-1]
    inputs = digests.TestInputs({test: keys[test] for test in members}, {}, expand_tests.PYTEST_INVOCATION, TOOLCHAIN)
    assert found[0].key == digests.test_key(inputs)
    assert json.loads(found[0].manifest) == {"tests": {test: MANIFEST["tests"][test] for test in members}}


@pytest.mark.feature("lab-scheduler-test-units")
@pytest.mark.parametrize(
    ("tier", "joins"), [(Priority.PROMOTION, True), (Priority.BACKFILL, True), (Priority.QUEUE, False)]
)
def test_only_a_promotion_or_backfill_head_joins_small_test_files_into_one_unit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tier: Priority, joins: bool
) -> None:
    monkeypatch.setattr(scheduler, "discover", lambda workflow, registry, reusable: [])
    suite = fixtures._suite(tmp_path, fixtures.DELIVERY["lab"])
    alpha, beta = (fixtures.FIRST_TEST, fixtures.OTHER_TEST), (fixtures.SECOND_TEST,)
    head = fixtures._commit(suite.repo, {".test_durations": json.dumps(dict.fromkeys((*alpha, *beta), 20.0))})
    port = fixtures.Port(fixtures.SUITE_MANIFEST, known=False)
    found = port.expander(tmp_path).expand(suite.request(tier, head))
    assert [unit.members for unit in found.gates["unit"]] == ([(*alpha, *beta)] if joins else [alpha, beta])


@pytest.mark.feature("lab-scheduler-test-units")
def test_each_batch_is_one_test_unit_keyed_by_its_fingerprints_opened_files_and_toolchain(repository: Path) -> None:
    tree = _tree(repository)
    manifest = copy.deepcopy(MANIFEST)
    manifest["tests"][RUN]["outside"] = ["docs/guide.md", "gone.txt"]
    blobs = {path: f"blob of {path}" for path in tree}
    durations = {FIRST: 30.0, SECOND: 30.5, RUN: 30.0, SPAWN: 30.0}
    toolchain = Toolchain("3.12", {"ruff": "1"}, "lock", "project", "image", {"TZ": "UTC"})
    keys = expand_tests.fingerprints(manifest, tree)

    def batch(tests: tuple[str, ...], opened: dict[str, str]) -> Unit:
        found = {test: keys[test] for test in tests}
        inputs = digests.TestInputs(found, opened, expand_tests.PYTEST_INVOCATION, toolchain)
        return Unit("test", digests.test_key(inputs), tests)

    assert expand_tests.BATCH_SECONDS == 60.0
    assert expand_tests.units(manifest, tree, blobs, durations, toolchain) == (
        batch((SECOND,), {}),
        batch((FIRST,), {}),
        batch((RUN, SPAWN), {"docs/guide.md": "blob of docs/guide.md"}),
        batch((ONE,), {}),
    )


NEW = "tests/test_new.py"
UNLISTED = [NEW, *(f"tests/inner/test_{letter}.py" for letter in "hgfedcba")]
TOOLCHAIN = Toolchain("3.12", {"ruff": "1"}, "lock", "project", "image", {"TZ": "UTC"})


def _unlisted(root: Path) -> tuple[Unit, ...]:
    listed = [
        "tests/test_alpha.py",
        "tests/test_group.py",
        "tests/helpers.py",
        "tests/test_gone.py",
        "scripts/alpha.py",
        "docs/guide.md",
    ]
    return expand_tests.unlisted_units(MANIFEST, _tree(root), [*reversed(UNLISTED), NEW, *listed], TOOLCHAIN)


@pytest.mark.feature("lab-scheduler-test-units")
def test_unlisted_units_key_each_changed_test_module_the_manifest_lacks_as_a_broad_test(repository: Path) -> None:
    for path in UNLISTED:
        (repository / path).parent.mkdir(parents=True, exist_ok=True)
        (repository / path).write_text("def test_one():\n    pass\n")
    tree = _tree(repository)
    keys = expand_tests.fingerprints({"units": [], "tests": {path: {"files": []} for path in UNLISTED}}, tree)

    def unit(path: str) -> Unit:
        inputs = digests.TestInputs({path: keys[path]}, {}, expand_tests.PYTEST_INVOCATION, TOOLCHAIN)
        return Unit("test", digests.test_key(inputs), (path,))

    assert _unlisted(repository) == tuple(unit(path) for path in sorted(UNLISTED))


MIXED = """import pytest


@pytest.mark.docker
@pytest.mark.parametrize("wide", [True, False])
def test_stack(wide):
    pass


def test_plain():
    pass


class TestRows:
    @pytest.mark.docker
    def test_row(self):
        pass

    def test_plain(self):
        pass
"""
STACKS = "import pytest\n\n\n@pytest.mark.docker\ndef test_stack():\n    pass\n"


@pytest.mark.feature("lab-leaves-docker-and-network-tests-out")
def test_docker_marked_tests_leave_the_units_and_plain_tests_of_the_same_module_stay() -> None:
    tree = {name: text.encode() for name, text in FILES.items()}
    tree.update({"tests/test_mixed.py": MIXED.encode(), "tests/test_stacks.py": STACKS.encode()})
    manifest = {
        "units": [],
        **_manifest(
            "tests/test_mixed.py::test_stack[True]",
            "tests/test_mixed.py::test_stack[False]@group",
            "tests/test_mixed.py::test_plain",
            "tests/test_mixed.py::TestRows::test_row",
            "tests/test_mixed.py::TestRows::test_plain",
            "tests/test_stacks.py::test_stack",
            "tests/test_gone.py::test_stack",
        ),
    }
    found = expand_tests.units(manifest, tree, {}, {}, TOOLCHAIN)
    assert [unit.members for unit in found] == [
        ("tests/test_gone.py::test_stack",),
        ("tests/test_mixed.py::TestRows::test_plain", "tests/test_mixed.py::test_plain"),
    ]


@pytest.mark.feature("lab-leaves-docker-and-network-tests-out")
def test_an_unlisted_module_makes_a_unit_only_when_it_holds_a_plain_test() -> None:
    tree = {name: text.encode() for name, text in FILES.items()}
    tree.update({"tests/test_mixed.py": MIXED.encode(), "tests/test_stacks.py": STACKS.encode()})
    found = expand_tests.unlisted_units(MANIFEST, tree, ["tests/test_mixed.py", "tests/test_stacks.py"], TOOLCHAIN)
    assert [unit.members for unit in found] == [("tests/test_mixed.py",)]


@pytest.mark.feature("lab-runs-browser-tests")
def test_a_module_of_browser_tests_alone_makes_a_unit_listed_or_not() -> None:
    path = "tests/test_pages.py"
    source = "import pytest\n\n\n@pytest.mark.browser\ndef test_page(browser):\n    pass\n"
    tree = {**{name: text.encode() for name, text in FILES.items()}, path: source.encode()}
    (listed,) = expand_tests.units({"units": [], **_manifest(f"{path}::test_page")}, tree, {}, {}, TOOLCHAIN)
    (unlisted,) = expand_tests.unlisted_units(MANIFEST, tree, [path], TOOLCHAIN)
    assert (listed.members, unlisted.members) == ((f"{path}::test_page",), (path,))


@pytest.mark.feature("lab-leaves-docker-and-network-tests-out")
def test_the_lab_units_name_the_tests_the_lab_pytest_run_selects(tmp_path: Path) -> None:
    called = "if True:\n    @pytest.mark.docker()\n    def test_called():\n        pass\n"
    (tmp_path / "tests").mkdir()
    (tmp_path / "pytest.ini").write_text("[pytest]\nmarkers =\n    docker: needs a Docker daemon\n")
    (tmp_path / "tests/test_mixed.py").write_text(f"{MIXED}\n\n{called}")
    lab = expand_tests.PYTEST_INVOCATION
    command = [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider"]

    def collected(*options: str) -> set[str]:
        environment = {name: value for name, value in os.environ.items() if not name.startswith("PYTEST_")}
        ran = subprocess.run([*command, *options], cwd=tmp_path, env=environment, capture_output=True, text=True)
        return {line for line in ran.stdout.splitlines() if "::" in line}

    every = collected()
    tree = {"tests/test_mixed.py": (tmp_path / "tests/test_mixed.py").read_bytes()}
    units = expand_tests.units({"units": [], **_manifest(*every)}, tree, {}, {}, TOOLCHAIN)
    assert "tests/test_mixed.py::test_called" in every
    assert {test for unit in units for test in unit.members} == collected(*lab[lab.index("-m") :][:2])


@pytest.mark.feature("lab-stale-test-names")
@pytest.mark.parametrize("recorded", [True, False])
def test_a_parameter_source_change_runs_every_current_case_of_an_unchanged_module(
    tmp_path: Path, recorded: bool
) -> None:
    path = "tests/test_parameters.py"
    data = "tests/cases.json"
    source = (
        "import json\nfrom pathlib import Path\nimport pytest\n\n"
        "@pytest.mark.parametrize('value', json.loads(Path(__file__).with_name('cases.json').read_text()))\n"
        "def test_value(value):\n    assert value > 0\n"
    )
    (tmp_path / "tests").mkdir()
    (tmp_path / path).write_text(source)
    (tmp_path / data).write_text("[1, 2]")
    command = [
        sys.executable,
        "-m",
        "pytest",
        "--collect-only",
        "-q",
        "-p",
        "no:cacheprovider",
        "-p",
        "scripts.ci_lab.batch_record",
    ]
    environment = {name: value for name, value in os.environ.items() if not name.startswith("PYTEST_")}
    environment["PYTHONPATH"] = str(Path(__file__).resolve().parents[2])
    environment["PYTHONDONTWRITEBYTECODE"] = "1"

    def collected(*members: str) -> set[str]:
        options = [*(expand_tests.module_of(member) for member in members), *shard_options(members)]
        ran = subprocess.run([*command, *options], cwd=tmp_path, env=environment, capture_output=True, text=True)
        assert ran.returncode in (0, 5), ran.stdout + ran.stderr
        return {line for line in ran.stdout.splitlines() if "::" in line}

    former_cases = collected(path)
    manifest = {"units": [], **_manifest(*former_cases)}
    for record in manifest["tests"].values():
        record["files"] = [data] if recorded else []
    (tmp_path / data).write_text("[1, 2, 3, 4, 5]")
    tree = {path: source.encode(), data: b"[1, 2, 3, 4, 5]"}
    former = {path: "same-module", data: "old-data"}
    blobs = {**former, data: "new-data"}

    found = expand_tests.units(manifest, tree, blobs, dict.fromkeys(former_cases, 90.0), TOOLCHAIN, former)

    current = collected(path)
    selected = [collected(*unit.members) for unit in found]
    assert len(found) == 2
    assert len(current - former_cases) == 3
    assert set().union(*selected) == current
    assert sum(map(len, selected)) == len(current)
    for unit, cases in zip(found, selected, strict=True):
        assert set(json.loads(unit.manifest)["tests"]) <= cases


@pytest.mark.feature("lab-stale-test-names")
def test_a_parameterized_file_unit_rekeys_on_unrecorded_collection_data() -> None:
    path = "tests/test_parameters.py"
    data = "profiles/cases.json"
    manifest = {"units": [], **_manifest(f"{path}::test_value[1]")}
    tree = {
        path: b"from pathlib import Path\nCASES = Path('profiles') / 'cases.json'\ndef test_value():\n    pass\n",
        data: b"[1]",
    }
    former = {path: "same-module", data: "old-data"}
    old = expand_tests.units(manifest, tree, former, {}, TOOLCHAIN, former)

    current = expand_tests.units(
        manifest, {**tree, data: b"[1, 2]"}, {**former, data: "new-data"}, {}, TOOLCHAIN, former
    )

    assert old[0].members == current[0].members == (path,)
    assert old[0].key != current[0].key


@pytest.mark.feature("lab-stale-test-names")
def test_a_parameterized_file_runs_once_instead_of_its_old_split_batches() -> None:
    path = "tests/test_parameters.py"
    tests = [f"{path}::test_value[{value}]" for value in (1, 2)]
    manifest = {"units": [], **_manifest(*tests)}
    tree = {path: b"def test_value():\n    pass\n"}
    durations = dict.fromkeys(tests, 90.0)

    found = expand_tests.units(manifest, tree, {path: "same-module"}, durations, TOOLCHAIN, join=True)

    assert len(found) == len(expand_tests.batches(manifest, durations, expand_tests.BATCH_SECONDS))
    assert len(found) == 2
    assert len({unit.key for unit in found}) == 2


@pytest.mark.feature("lab-stale-test-names")
def test_parameterized_file_units_join_small_files_and_reuse_after_unrelated_document_changes() -> None:
    paths = ("tests/test_first.py", "tests/test_second.py")
    tests = [f"{path}::test_value[1]" for path in paths]
    manifest = {"units": [], **_manifest(*tests)}
    tree = {path: b"def test_value():\n    pass\n" for path in paths}
    tree["docs/unrelated.md"] = b"old"
    blobs = dict.fromkeys(tree, "old")
    durations = dict.fromkeys(tests, 10.0)

    before = expand_tests.units(manifest, tree, blobs, durations, TOOLCHAIN, join=True)
    after = expand_tests.units(
        manifest,
        {**tree, "docs/unrelated.md": b"new"},
        {**blobs, "docs/unrelated.md": "new"},
        durations,
        TOOLCHAIN,
        join=True,
    )

    assert [unit.members for unit in before] == [paths]
    assert [unit.key for unit in before] == [unit.key for unit in after]


@pytest.mark.feature("lab-scheduler-test-units")
@pytest.mark.parametrize(
    ("path", "rekeyed"),
    [("scripts/data.json", True), ("tests/fixtures/sample.txt", True), ("tool.py", True), ("docs/guide.md", False)],
)
def test_an_unlisted_test_module_unit_rekeys_on_every_measured_and_shared_file(
    repository: Path, path: str, rekeyed: bool
) -> None:
    (repository / NEW).write_text("def test_new():\n    pass\n")
    before = _unlisted(repository)
    (repository / path).write_text("changed\n")
    after = _unlisted(repository)
    assert [unit.members for unit in after] == [(NEW,)]
    assert (before != after) is rekeyed


@pytest.mark.feature("lab-unlisted-module-outside-notes")
@pytest.mark.parametrize(
    ("path", "content", "rekeyed"),
    [
        ("docs/guide.md", b"changed\n", True),
        ("assets/reference.json", b"changed\n", True),
        ("assets/later.txt", b"added\n", True),
        ("docs/guide.md", None, True),
        ("docs/unnoted.md", b"changed\n", False),
        ("assets/other.json", b"changed\n", False),
    ],
    ids=["first-note", "second-note", "added", "removed", "unnoted", "other-module"],
)
def test_a_stored_note_rekeys_an_unlisted_module_only_on_its_outside_files(
    tmp_path: Path, path: str, content: bytes | None, rekeyed: bool
) -> None:
    repo = "/example/project"
    objects = LocalObjects(tmp_path / "objects")
    packed = dep_manifest.pack(copy.deepcopy(MANIFEST))
    objects.write_once(f"{manifest_folder('example/project')}base.json", json.dumps(packed).encode())
    scheduler.note_outside(objects, repo, "base", (NEW, FIRST), ["docs/guide.md"])
    scheduler.note_outside(
        objects, repo, "base", (NEW,), ["assets/reference.json", "assets/later.txt", "docs/guide.md"]
    )
    scheduler.note_outside(objects, repo, "base", ("tests/test_unrelated.py",), ["assets/other.json"])
    manifest = scheduler.StoredManifests(objects)(repo, ["base"])
    assert manifest is not None
    first = {**MANIFEST["tests"][FIRST], "outside": ["docs/guide.md"]}
    assert manifest["tests"] == {**MANIFEST["tests"], FIRST: first}
    tree = {name: text.encode() for name, text in FILES.items()}
    tree.update(
        {
            NEW: b"def test_new():\n    pass\n",
            "assets/reference.json": b"reference\n",
            "assets/other.json": b"other\n",
            "docs/unnoted.md": b"unnoted\n",
        }
    )
    before = expand_tests.unlisted_units(manifest, tree, [NEW], TOOLCHAIN)
    if content is None:
        del tree[path]
    else:
        tree[path] = content
    after = expand_tests.unlisted_units(manifest, tree, [NEW], TOOLCHAIN)
    assert [unit.members for unit in after] == [(NEW,)]
    assert (before != after) is rekeyed


@pytest.mark.feature("lab-scheduler-slow-pass-line")
def test_planning_test_units_counts_the_seconds_of_each_of_its_parts() -> None:
    tree = {path: text.encode() for path, text in FILES.items()}
    with pass_times.counted() as steps:
        expand_tests.units({**MANIFEST, "loading": []}, tree, {}, {}, TOOLCHAIN)
    parts = ["test_units", "source hashes", "loaded code", "test imports", "test digests", "test batches"]
    assert {name: len(took) for name, took in steps.items()} == dict.fromkeys(parts, 1)
