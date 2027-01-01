import argparse
import dataclasses
import errno
import inspect
import json
import os
import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path

import coverage
import pytest

from scripts.ci_lab import open_capture, retry, run_tests, sandbox, worktrees
from tests.ci_lab import fail_once

ROOT = Path(__file__).resolve().parents[2]
VENV = Path(sys.prefix)
SUPPORT = (
    "tests/__init__.py",
    "tests/pass_record.py",
    "tests/flake_ledger.py",
    "tests/shards.py",
    "tests/ci_leg_evidence.py",
    "scripts/ci_leg_evidence.py",
    "scripts/ci_test_processes.py",
    "scripts/shard_sizing.py",
    ".github/coverage/coverage.ini",
)
NATIVE_HANG = """import ctypes

import pytest


@pytest.mark.timeout(4)
def test_hung():
    mutex = ctypes.create_string_buffer(64)
    lock = ctypes.CDLL(None).pthread_mutex_lock
    lock(mutex)
    lock(mutex)
"""
BLOCKED = """import threading

import pytest


def helper_that_holds():
    threading.Event().wait()


@pytest.mark.timeout(4)
def test_hung():
    threading.Thread(target=helper_that_holds, daemon=True).start()
    threading.Event().wait()
"""
OTHERS = """import time

import pytest

from scripts.plant import two


@pytest.mark.parametrize("number", range(20))
def test_other(number):
    time.sleep(0.5)
    assert two() == 2
"""
FLAKE = """import os
from pathlib import Path


def test_flake():
    mark = Path(os.environ["FLAKE_MARK"])
    if not mark.exists():
        mark.write_text("seen")
        assert False, "first attempt fails"
"""
BROKEN = """import os
from pathlib import Path

mark = Path(os.environ["FLAKE_MARK"])
if not mark.exists():
    mark.write_text("seen")
    raise RuntimeError("first collection fails")


def test_collected():
    assert True
"""
OPENS = """from pathlib import Path

from hooks.plant import one
from scripts.plant import two


def test_listed():
    assert Path("data/listed.txt").read_text() == "listed"


def test_unlisted():
    assert Path("data/unlisted.txt").read_text() == "unlisted"
    assert one() + two() == 3
"""


COPIES = """import errno
import shutil
from pathlib import Path

import pytest


def test_copies(tmp_path):
    copy = tmp_path / "data"
    shutil.copytree("data", copy)
    (copy / "deep/listed.txt").write_text("edited")
    (copy / "deep/new.txt").write_text("new")
    source = Path("data/deep/listed.txt")
    attempts = (
        lambda: Path("data/planted.txt").write_text("planted"),
        lambda: source.write_text("rewritten"),
        lambda: source.chmod(0o600),
    )
    for attempt in attempts:
        with pytest.raises(OSError) as refused:
            attempt()
        assert refused.value.errno == errno.EROFS
"""
STAND_IN = """#!/bin/sh
printf '%s\\n' "$@" > '{record}'
for word do
    shift
    [ "$word" = "--" ] && break
done
exec "$@"
"""


def _tree(folder: Path, files: dict[str, str]) -> Path:
    for path in SUPPORT:
        target = folder / path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / path, target)
    for path, text in {"scripts/__init__.py": "", **files}.items():
        target = folder / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    return folder


def _manifest(records: dict[str, list[str]]) -> dict[str, object]:
    tests = {test: {"units": [], "files": files, "escapes": False} for test, files in records.items()}
    return {"units": [], "tests": tests}


def _bwrap_isolates() -> bool:
    path = shutil.which("bwrap")
    if path is None:
        return False
    probe = subprocess.run([path, "--dev-bind", "/", "/", "--unshare-net", "true"], capture_output=True, check=False)
    return probe.returncode == 0


def _stand_in(folder: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    record = folder / "bwrap.args"
    bwrap = folder / "bin" / "bwrap"
    bwrap.parent.mkdir(parents=True)
    bwrap.write_text(STAND_IN.format(record=record))
    bwrap.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bwrap.parent}{os.pathsep}{os.environ['PATH']}")
    return record


@pytest.fixture(autouse=True)
def bubblewrap(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> bool:
    isolates = _bwrap_isolates()
    if not isolates:
        _stand_in(tmp_path_factory.mktemp("bubblewrap"), monkeypatch)
    return isolates


def _lab(tmp_path: Path, manifest: dict[str, object], whitelist: dict[str, str]) -> run_tests.Lab:
    root = tmp_path / "lab"
    root.mkdir()
    return run_tests.Lab(
        root=root,
        ports=sandbox.PortAllocator(first=21000, last=21099, width=100),
        whitelist=whitelist,
        manifest=manifest,
        flakes=tmp_path / "flakes.jsonl",
        timeout=120,
        net=True,
    )


def _venv(tmp_path: Path) -> tuple[Path, Path]:
    venv = tmp_path / "venv"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True)
    query = "import sysconfig; print(sysconfig.get_path('purelib'))"
    found = subprocess.run([str(venv / "bin" / "python"), "-c", query], capture_output=True, text=True, check=True)
    purelib = Path(found.stdout.strip())
    outer = sysconfig.get_path("purelib")
    (purelib / "ci_lab_outer.pth").write_text(f"import site; site.addsitedir({outer!r})\n")
    return venv, purelib


@pytest.mark.feature("lab-test-units-normal-modes")
@pytest.mark.parametrize(("net", "network"), [(False, ["--unshare-net"]), (True, [])])
def test_a_batch_runs_with_its_source_tree_bound_read_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, net: bool, network: list[str]
) -> None:
    record = _stand_in(tmp_path / "stand-in", monkeypatch)
    test = "tests/test_green.py::test_one_is_one"
    tree = _tree(tmp_path / "tree", {"tests/test_green.py": "def test_one_is_one():\n    assert 1 == 1\n"})
    lab = dataclasses.replace(_lab(tmp_path, _manifest({test: []}), {}), net=net)

    assert run_tests.run((test,), tree, VENV, 1, lab).outcome == "passed"

    args = record.read_text().splitlines()
    binds = ["--dev-bind", "/", "/", "--ro-bind", str(tree), str(tree)]
    assert args[: args.index("--")] == [*binds, *network, "--die-with-parent"]


@pytest.mark.parametrize("net", [False, True])
def test_a_unit_edits_a_fixture_it_copied_from_an_open_tree_whose_source_refuses_every_write(
    tmp_path: Path, net: bool, bubblewrap: bool
) -> None:
    if not bubblewrap:
        pytest.skip("bubblewrap cannot create namespaces on this runner")
    test = "tests/test_copies.py::test_copies"
    origin = _tree(tmp_path / "origin", {"tests/test_copies.py": COPIES, "data/deep/listed.txt": "listed"})
    git = ["git", "-C", str(origin), "-c", "user.name=t", "-c", "user.email=t@t"]
    for args in (["init", "-q"], ["add", "."], ["commit", "-qm", "tree"]):
        subprocess.run([*git, *args], check=True)
    head = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
    mirror = worktrees.Mirror(node=tmp_path / "node", store=tmp_path / "store", remote=f"file://{origin}")
    tree, _ = worktrees.Worktrees(mirror, tmp_path / "trees", 1).lease(head, sealed=False)
    lab = dataclasses.replace(_lab(tmp_path, _manifest({test: []}), {}), net=net)

    verdict = run_tests.run((test,), tree, VENV, 1, lab)

    assert (verdict.outcome, verdict.attempts) == ("passed", 1), verdict.log.read_text()
    assert (tree / "data/deep/listed.txt").read_text() == "listed"
    assert not (tree / "data/planted.txt").exists()


@pytest.mark.feature("lab-report-flake-rows")
def test_a_planted_failure_is_red_on_both_attempts_and_final(tmp_path: Path) -> None:
    test = "tests/test_plant.py::test_one_is_two"
    tree = _tree(tmp_path / "tree", {"tests/test_plant.py": "def test_one_is_two():\n    assert 1 == 2\n"})
    lab = _lab(tmp_path, _manifest({test: []}), {})

    verdict = run_tests.run((test,), tree, VENV, 1, lab)

    assert (verdict.outcome, verdict.flaky, verdict.attempts) == ("failed", False, 2)
    assert "assert 1 == 2" in verdict.log.read_text()
    assert retry.decide(retry.UnitResult(outcome=verdict.outcome, attempts=verdict.attempts)) == "final"
    assert not lab.flakes.exists()


@pytest.mark.feature("lab-report-flake-rows")
def test_a_seeded_flake_is_green_flaky_and_written_to_the_flake_ledger(tmp_path: Path) -> None:
    test = "tests/test_flake.py::test_flake"
    tree = _tree(tmp_path / "tree", {"tests/test_flake.py": FLAKE})
    lab = _lab(tmp_path, _manifest({test: []}), {"FLAKE_MARK": str(tmp_path / "mark")})

    verdict = run_tests.run((test,), tree, VENV, 1, lab)

    assert (verdict.outcome, verdict.flaky, verdict.attempts) == ("passed", True, 2)
    assert (verdict.broad, verdict.outside) == (False, ())
    rows = [json.loads(line) for line in lab.flakes.read_text().splitlines()]
    assert [(row["test"], row["outcome"], row["attempts"]) for row in rows] == [(test, "flaky", 2)]
    assert "first attempt fails" in rows[0]["errors"][0]


@pytest.mark.feature("lab-report-flake-rows")
def test_a_seeded_flaky_batch_returns_the_rows_it_writes_to_the_flake_ledger(tmp_path: Path) -> None:
    test = "tests/test_flake.py::test_flake"
    tree = _tree(tmp_path / "tree", {"tests/test_flake.py": FLAKE})
    lab = _lab(tmp_path, _manifest({test: []}), {"FLAKE_MARK": str(tmp_path / "mark")})

    verdict = run_tests.run((test,), tree, VENV, 1, lab)

    rows = [json.loads(line) for line in lab.flakes.read_text().splitlines()]
    assert [(row["test"], row["outcome"], row["attempts"]) for row in verdict.flakes] == [(test, "flaky", 2)]
    assert list(verdict.flakes) == rows


@pytest.mark.feature("lab-report-flake-rows")
def test_a_red_retry_returns_no_flake_rows(tmp_path: Path) -> None:
    test = "tests/test_plant.py::test_one_is_two"
    tree = _tree(tmp_path / "tree", {"tests/test_plant.py": "def test_one_is_two():\n    assert 1 == 2\n"})
    lab = _lab(tmp_path, _manifest({test: []}), {})

    verdict = run_tests.run((test,), tree, VENV, 1, lab)

    assert (verdict.outcome, verdict.attempts, verdict.flakes) == ("failed", 2, ())


@pytest.mark.feature("lab-report-flake-rows")
def test_a_green_first_attempt_returns_no_flake_rows(tmp_path: Path) -> None:
    test = "tests/test_green.py::test_one_is_one"
    tree = _tree(tmp_path / "tree", {"tests/test_green.py": "def test_one_is_one():\n    assert 1 == 1\n"})
    lab = _lab(tmp_path, _manifest({test: []}), {})

    verdict = run_tests.run((test,), tree, VENV, 1, lab)

    assert (verdict.outcome, verdict.attempts, verdict.flakes) == ("passed", 1, ())


def test_a_green_batch_stores_durations_coverage_and_files_opened_outside_its_manifest(tmp_path: Path) -> None:
    listed, unlisted = "tests/test_opens.py::test_listed", "tests/test_opens.py::test_unlisted"
    files = {
        "tests/test_opens.py": OPENS,
        "data/listed.txt": "listed",
        "data/unlisted.txt": "unlisted",
        "hooks/__init__.py": "",
        "hooks/plant.py": "def one():\n    return 1\n",
        "scripts/__init__.py": "",
        "scripts/plant.py": "def two():\n    return 2\n",
    }
    tree = _tree(tmp_path / "tree", files)
    lab = _lab(tmp_path, _manifest({listed: ["data/listed.txt"], unlisted: []}), {})

    verdict = run_tests.run((listed, unlisted), tree, VENV, 2, lab)

    assert (verdict.outcome, verdict.flaky, verdict.attempts) == ("passed", False, 1)
    assert (verdict.broad, verdict.outside) == (True, ("data/unlisted.txt",))
    assert set(verdict.durations) == {listed, unlisted}
    assert all(seconds >= 0 for seconds in verdict.durations.values())
    assert (verdict.log.parent.parent, verdict.coverage.parent.parent) == (lab.root, lab.root)
    data = coverage.CoverageData(str(verdict.coverage))
    data.read()
    assert {"hooks/plant.py", "scripts/plant.py"} <= {"/".join(path.split("/")[-2:]) for path in data.measured_files()}
    assert any(context.startswith(unlisted) for context in data.measured_contexts())
    assert not lab.flakes.exists()


@pytest.mark.feature("lab-long-recorded-text")
@pytest.mark.parametrize("word", ["hidden", "word "])
def test_a_batch_keeps_its_verdict_and_real_file_when_a_test_handles_an_overlong_text(
    tmp_path: Path, word: str
) -> None:
    node = "tests/test_long_text.py::test_long_text"
    source = f"""from pathlib import Path


def test_long_text():
    try:
        open({word!r} * 1000)
    except OSError:
        pass
    assert Path("data/real.txt").read_text() == "real"
"""
    tree = _tree(tmp_path / "tree", {"tests/test_long_text.py": source, "data/real.txt": "real"})
    lab = _lab(tmp_path, _manifest({node: []}), {})

    verdict = run_tests.run((node,), tree, VENV, 1, lab)

    assert (verdict.outcome, verdict.flaky, verdict.attempts) == ("passed", False, 1)
    assert (verdict.broad, verdict.outside) == (True, ("data/real.txt",))


@pytest.mark.feature("lab-long-recorded-text")
@pytest.mark.parametrize("number", [errno.EACCES, errno.EIO])
def test_outside_surfaces_other_file_probe_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, number: int) -> None:
    error = OSError(number, "file probe failed")

    def fail_probe(path: Path) -> bool:
        raise error

    monkeypatch.setattr(Path, "is_file", fail_probe)

    with pytest.raises(OSError) as caught:
        run_tests.outside({"data/real.txt"}, ("t::one",), tmp_path, _manifest({"t::one": []}))

    assert caught.value is error


@pytest.mark.feature("lab-test-argument-file")
def test_a_batch_runs_only_its_selected_tests_when_a_node_exceeds_the_kernel_argument_limit(tmp_path: Path) -> None:
    parameter = "x" * 354522
    selected = (
        f"tests/test_long.py::test_selected[{parameter}]",
        "tests/test_long.py::test_selected[space and 'quote']",
    )
    tree = _tree(
        tmp_path / "tree",
        {
            "tests/test_long.py": (
                "import pytest\n"
                "@pytest.mark.parametrize('value', [1, 2], ids=['x' * 354522, \"space and 'quote'\"])\n"
                "def test_selected(value):\n    assert value in (1, 2)\n"
                "def test_unselected():\n    raise AssertionError('unselected test ran')\n"
            ),
        },
    )
    lab = _lab(tmp_path, _manifest(dict.fromkeys(selected, [])), {})

    verdict = run_tests.run(selected, tree, VENV, 1, lab)

    assert (verdict.outcome, verdict.flaky, verdict.attempts) == ("passed", False, 1)
    assert set(verdict.durations) == set(selected)
    assert not lab.flakes.exists()


@pytest.mark.feature("lab-test-argument-file")
def test_the_selection_file_reads_back_as_the_batch_nodes_when_a_node_is_outside_ascii(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    selected = ("tests/test_caf\u00e9.py::test_\u00e9", "tests/test_\udcff.py::test_undecodable_file_name")
    parser = argparse.ArgumentParser(fromfile_prefix_chars="@")
    parser.add_argument("nodes", nargs="*")
    read: list[list[str]] = []

    def launch(_box: sandbox.Sandbox, argv: list[str], _timeout: float, _net: bool = False) -> sandbox.Outcome:
        read.append(parser.parse_args(argv[-1:]).nodes)
        record = Path(argv[argv.index("--batch-record") + 1])
        record.write_text(json.dumps({"collected": True, "unfinished": []}))
        return sandbox.Outcome(code=0, log=tmp_path / "log.txt", env={})

    monkeypatch.setattr(sandbox.Sandbox, "run", launch)

    run_tests.run(selected, tmp_path, VENV, 1, _lab(tmp_path, _manifest(dict.fromkeys(selected, [])), {}))

    assert read == [list(selected)]


def test_a_batch_whose_first_collection_fails_is_flaky_with_a_row_per_batch_test(tmp_path: Path) -> None:
    test = "tests/test_broken.py::test_collected"
    tree = _tree(tmp_path / "tree", {"tests/test_broken.py": BROKEN})
    lab = _lab(tmp_path, _manifest({test: []}), {"FLAKE_MARK": str(tmp_path / "mark")})

    verdict = run_tests.run((test,), tree, VENV, 1, lab)

    assert (verdict.outcome, verdict.flaky, verdict.attempts) == ("passed", True, 2)
    [row] = [json.loads(line) for line in lab.flakes.read_text().splitlines()]
    assert (row["test"], row["outcome"], row["attempts"], row["tracebacks"]) == (test, "flaky", 2, [])
    assert row["errors"][0].startswith("pytest exited with code ")


def test_a_batch_the_timeout_kills_is_red_on_both_attempts_without_durations(tmp_path: Path) -> None:
    test = "tests/test_plant.py::test_one_is_two"
    tree = _tree(tmp_path / "tree", {"tests/test_plant.py": "def test_one_is_two():\n    assert 1 == 2\n"})
    lab = dataclasses.replace(_lab(tmp_path, _manifest({test: []}), {}), timeout=0.05)

    verdict = run_tests.run((test,), tree, VENV, 1, lab)

    assert (verdict.outcome, verdict.flaky, verdict.attempts, verdict.durations) == ("failed", False, 2, {})
    assert not lab.flakes.exists()


@pytest.mark.feature("lab-ends-a-native-hang")
@pytest.mark.parametrize(
    ("source", "stacks"),
    [(NATIVE_HANG, ("in test_hung",)), (BLOCKED, ("in test_hung", "in helper_that_holds"))],
    ids=["native", "blocked"],
)
def test_a_hung_test_ends_at_its_limit_with_its_name_and_stacks(
    tmp_path: Path, source: str, stacks: tuple[str, ...]
) -> None:
    test = "tests/test_plant.py::test_hung"
    tree = _tree(tmp_path / "tree", {"tests/test_plant.py": source})

    verdict = run_tests.run((test,), tree, VENV, 1, _lab(tmp_path, _manifest({test: []}), {}))

    log = verdict.log.read_text()
    assert log.count("node down:") == 1, log
    assert (verdict.outcome, verdict.attempts, set(verdict.durations)) == ("failed", 2, {test}), log
    assert f"Timeout: {test} ran past its 4 second limit" in log
    assert [stack for stack in stacks if stack not in log] == [], log


@pytest.mark.feature("lab-ends-a-native-hang")
def test_a_slow_test_inside_its_own_limit_is_not_ended(tmp_path: Path) -> None:
    test = "tests/test_plant.py::test_slow"
    source = "import time\n\nimport pytest\n\n\n@pytest.mark.timeout(30)\ndef test_slow():\n    time.sleep(2)\n"
    tree = _tree(tmp_path / "tree", {"tests/test_plant.py": source})

    verdict = run_tests.run((test,), tree, VENV, 1, _lab(tmp_path, _manifest({test: []}), {}))

    assert (verdict.outcome, verdict.flaky, verdict.attempts) == ("passed", False, 1), verdict.log.read_text()


@pytest.mark.feature("lab-ends-a-native-hang")
def test_the_other_worker_keeps_its_tests_and_coverage_when_a_hung_one_is_replaced(tmp_path: Path) -> None:
    hung = "tests/test_plant.py::test_hung"
    others = [f"tests/test_others.py::test_other[{number}]" for number in range(20)]
    files = {
        "tests/test_plant.py": NATIVE_HANG,
        "tests/test_others.py": OTHERS,
        "scripts/plant.py": "def two():\n    return 2\n",
    }
    tree = _tree(tmp_path / "tree", files)
    lab = _lab(tmp_path, _manifest({test: [] for test in (hung, *others)}), {})

    verdict = run_tests.run((hung, *others), tree, VENV, 2, lab)

    log = verdict.log.read_text()
    assert (verdict.outcome, verdict.broad) == ("failed", False), log
    assert "1 failed, 20 passed" in log, log
    data = coverage.CoverageData(str(verdict.coverage))
    data.read()
    assert set(others) <= {context.split("|")[0] for context in data.measured_contexts()}


@pytest.mark.feature("lab-ends-a-native-hang")
def test_a_crash_in_native_code_keeps_its_stack_in_the_log(tmp_path: Path) -> None:
    test = "tests/test_plant.py::test_crash"
    source = "import ctypes\n\n\ndef test_crash():\n    ctypes.string_at(0)\n"
    tree = _tree(tmp_path / "tree", {"tests/test_plant.py": source})

    verdict = run_tests.run((test,), tree, VENV, 1, _lab(tmp_path, _manifest({test: []}), {}))

    log = verdict.log.read_text()
    assert verdict.outcome == "failed"
    assert "Segmentation fault" in log, log
    assert "in test_crash" in log, log
    assert "Timeout: " not in log, log


@pytest.mark.feature("lab-ends-a-native-hang")
@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("LIMIT", None),
        ("LIMIT", ("-p", "tests.ci_leg_evidence")),
        ("LIMIT", ("--timeout-method=thread",)),
        ("COVERAGE", ()),
        ("_add_native_stacks", lambda folder, log: None),
        ("PYTEST_INVOCATION", ("pytest", "--timeout-method=thread")),
    ],
    ids=["whole", "no-method", "no-plugin", "no-append", "no-stacks", "keyed"],
)
def test_the_registered_check_fails_once_a_part_of_the_limit_is_gone(
    monkeypatch: pytest.MonkeyPatch, name: str, value: object
) -> None:
    from scripts.feature_checks import lab_native_hang
    from scripts.swarm import fresh_proof

    if value is not None:
        monkeypatch.setattr(run_tests, name, value)

    assert fresh_proof.CHECKS["lab-native-hang-ends"] is lab_native_hang.ended
    assert lab_native_hang.ended() is (value is None)


def test_the_environment_puts_the_venv_first_and_the_outputs_under_the_attempt_folder(tmp_path: Path) -> None:
    tree, venv, folder = tmp_path / "tree", tmp_path / "venv", tmp_path / "attempt"

    given = run_tests._environment(tree, venv, folder, {"PATH": "/usr/bin", "KEPT": "1"})
    default = run_tests._environment(tree, venv, folder, {})

    assert given == {
        "KEPT": "1",
        "PATH": f"{venv / 'bin'}:/usr/bin",
        "PYTHONPATH": str(folder / "site"),
        "CI_RESULTS": str(folder / "results"),
        "CI_FLAKES": str(folder / "flakes.jsonl"),
        "CI_LEG_EVIDENCE": str(folder / "evidence"),
        "CI_LAB_TREE": str(tree),
        "CI_LAB_OPENED": str(folder / "opened"),
    }
    assert default["PATH"] == f"{venv / 'bin'}:/usr/local/bin:{os.defpath}"


def test_a_flake_with_no_failed_test_writes_one_row_per_batch_test(tmp_path: Path) -> None:
    folder = tmp_path / "attempt"
    folder.mkdir()
    first = run_tests.Attempt(code=2, folder=folder, log=folder / "log.txt")

    rows = run_tests.flake_rows(first, ("tests/test_a.py::test_x@group", "tests/test_a.py::test_y"))

    row = {"errors": ["pytest exited with code 2"], "tracebacks": [], "attempts": 2, "outcome": "flaky"}
    assert rows == [{"test": "tests/test_a.py::test_x", **row}, {"test": "tests/test_a.py::test_y", **row}]


def test_a_flake_row_keeps_the_first_attempts_errors_and_counts_two_attempts(tmp_path: Path) -> None:
    folder = tmp_path / "attempt"
    folder.mkdir()
    failed = {"test": "t::a", "outcome": "failed", "attempts": 1, "errors": ["boom"], "tracebacks": ["tb"]}
    flaky = {**failed, "test": "t::b", "outcome": "flaky", "attempts": 2}
    (folder / "flakes.jsonl").write_text(json.dumps(failed) + "\n" + json.dumps(flaky) + "\n")
    first = run_tests.Attempt(code=1, folder=folder, log=folder / "log.txt")

    rows = run_tests.flake_rows(first, ("t::a", "t::b"))

    assert rows == [{**failed, "outcome": "flaky", "attempts": 2}, flaky]


def test_outside_leaves_out_listed_shared_skipped_and_missing_files(tmp_path: Path) -> None:
    skipped = (".git/HEAD", ".venv/x", ".playwright/x", "node_modules/x", ".pytest_cache/v", ".hypothesis/x")
    shared = (
        "pyproject.toml",
        ".github/test-requirements.lock",
        ".test_durations",
        ".github/x.yml",
        *skipped,
        "pkg/m.pyc",
    )
    for path in ("data/a.txt", "data/b.txt", *shared):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text("")
    (tmp_path / "pkg/__pycache__").mkdir()
    (tmp_path / "pkg/__pycache__/m.txt").write_text("")
    opened = {
        "data/a.txt",
        "data/b.txt",
        "data/missing.txt",
        *shared,
        "pkg/__pycache__/m.txt",
        "data",
    }
    manifest = _manifest({"t::one": ["data/a.txt"], "t::two": []})

    assert run_tests.outside(opened, ("t::one", "t::two"), tmp_path, manifest) == ("data/b.txt",)


@pytest.mark.feature("lab-scheduler-test-units")
def test_outside_lists_every_unshared_file_a_test_module_the_manifest_lacks_opened(tmp_path: Path) -> None:
    for path in ("data/a.txt", "data/b.txt", ".github/test-requirements.lock"):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text("")
    opened = {"data/a.txt", "data/b.txt", ".github/test-requirements.lock"}
    manifest = _manifest({"t::one": ["data/a.txt"]})

    assert run_tests.outside(opened, ("t::one", "tests/test_new.py"), tmp_path, manifest) == ("data/b.txt",)
    assert run_tests.outside(opened, ("tests/test_new.py",), tmp_path, manifest) == ("data/a.txt", "data/b.txt")


@pytest.mark.feature("lab-fail-once-fixture")
def test_a_fail_once_plant_is_flaky_inside_one_lab_run_and_green_on_the_next(tmp_path: Path) -> None:
    [edit] = json.loads((ROOT / "tests/ci_lab/plants/unit.fail-once.json").read_text())["edits"]
    test = f"{edit['path']}::test_a_planted_test_fails_its_first_lab_attempt_and_passes_the_retry"
    sources = [Path(inspect.getfile(module)).relative_to(ROOT) for module in (fail_once, open_capture)]
    packages = {str(folder / "__init__.py"): "" for path in sources for folder in path.parents if folder.name}
    copies = {str(path): (ROOT / path).read_text() for path in sources}
    tree = _tree(tmp_path / "tree", {**packages, **copies, edit["path"]: edit["after"]})
    lab = _lab(tmp_path, _manifest({test: []}), {})

    first = run_tests.run((test,), tree, VENV, 1, lab)
    second = run_tests.run((test,), tree, VENV, 1, lab)

    assert (first.outcome, first.flaky, first.attempts) == ("passed", True, 2)
    assert (second.outcome, second.flaky, second.attempts) == ("passed", False, 1)
    rows = [json.loads(line) for line in lab.flakes.read_text().splitlines()]
    assert [(row["test"], row["outcome"], row["attempts"]) for row in rows] == [(test, "flaky", 2)]
    assert "fail once" in rows[0]["errors"][0]
    assert len(list(lab.root.glob("fail-once-*"))) == 1


@pytest.mark.feature("lab-fail-once-fixture")
def test_fail_once_keys_its_lab_marker_by_head_tree_and_node_in_the_runs_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs, node = tmp_path / "runs", "tests/test_plant.py::test_plant"

    def attempt(folder: str, head: str, test: str) -> None:
        (runs / folder / "opened").mkdir(parents=True)
        monkeypatch.setenv(open_capture.OPENED, str(runs / folder / "opened"))
        monkeypatch.setenv(open_capture.TREE, str(tmp_path / "trees" / head))
        fail_once.fail_once(test, tmp_path / "fallback")

    with pytest.raises(pytest.fail.Exception, match="^fail once: "):
        attempt("first", "head-a", node)
    attempt("retry", "head-a", node)
    with pytest.raises(pytest.fail.Exception, match="^fail once: "):
        attempt("other-head", "head-b", node)
    with pytest.raises(pytest.fail.Exception, match="^fail once: "):
        attempt("other-node", "head-a", "tests/test_plant.py::test_other")
    assert len(list(runs.glob("fail-once-*"))) == 3
    assert not (tmp_path / "fallback").exists()


@pytest.mark.feature("lab-fail-once-fixture")
def test_fail_once_falls_back_to_the_pytest_temp_root_outside_the_lab(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(open_capture.TREE, raising=False)
    node = "tests/test_plant.py::test_plant"

    with pytest.raises(pytest.fail.Exception, match="^fail once: "):
        fail_once.fail_once(node, tmp_path)
    fail_once.fail_once(node, tmp_path)

    assert len(list(tmp_path.glob("fail-once-*"))) == 1


IMPORTS = """from ci_lab_fixture_only import VALUE


def test_imports_a_venv_package():
    assert VALUE == "fixture venv"
"""
WRITES = """import sysconfig
from pathlib import Path


def test_writes_purelib():
    (Path(sysconfig.get_path("purelib")) / "ci-lab-written.txt").write_text("written")
"""
ISOLATED = """import os
import sysconfig
from pathlib import Path


def test_isolated():
    written = Path(sysconfig.get_path("purelib")) / "ci-lab-attempt.txt"
    assert not written.exists(), "an earlier attempt's purelib write is visible"
    written.write_text("written")
    mark = Path(os.environ["FLAKE_MARK"])
    if not mark.exists():
        mark.write_text("seen")
        assert False, "first attempt fails"
"""
CHILD = """import os
import subprocess
import sys
from pathlib import Path


def test_child():
    folder = Path(os.environ["TMPDIR"]) / "child"
    folder.mkdir()
    (folder / "test_sample.py").write_text("def test_sample():\\n    assert True\\n")
    env = {{**os.environ, "PYTHONPATH": {root!r}, "DEP_INPUTS_DIR": str(folder / "deps"), "PYTEST_ADDOPTS": ""}}
    argv = [sys.executable, "-m", "pytest", "-q", "-p", "tests.dep_inputs", "-p", "no:cacheprovider", "test_sample.py"]
    child = subprocess.run(argv, cwd=folder, env=env, capture_output=True, text=True)
    assert child.returncode == 0, child.stdout + child.stderr
"""


@pytest.mark.feature("lab-test-unit-private-venv-view")
def test_a_batch_runs_on_the_packages_of_the_venv_it_is_given(tmp_path: Path) -> None:
    test = "tests/test_imports.py::test_imports_a_venv_package"
    venv, purelib = _venv(tmp_path)
    (purelib / "ci_lab_fixture_only.py").write_text('VALUE = "fixture venv"\n')
    tree = _tree(tmp_path / "tree", {"tests/test_imports.py": IMPORTS})
    lab = _lab(tmp_path, _manifest({test: []}), {})

    verdict = run_tests.run((test,), tree, venv, 1, lab)

    assert (verdict.outcome, verdict.attempts) == ("passed", 1), verdict.log.read_text()


@pytest.mark.feature("lab-test-unit-private-venv-view")
def test_a_purelib_write_passes_and_leaves_the_shared_venv_unchanged(tmp_path: Path) -> None:
    test = "tests/test_writes.py::test_writes_purelib"
    venv, purelib = _venv(tmp_path)
    before = sorted(path.name for path in purelib.iterdir())
    tree = _tree(tmp_path / "tree", {"tests/test_writes.py": WRITES})
    lab = _lab(tmp_path, _manifest({test: []}), {})

    verdict = run_tests.run((test,), tree, venv, 1, lab)

    assert (verdict.outcome, verdict.attempts) == ("passed", 1), verdict.log.read_text()
    assert sorted(path.name for path in purelib.iterdir()) == before
    assert not (verdict.coverage.parent / "venv").exists()


@pytest.mark.feature("lab-test-unit-private-venv-view")
def test_a_retry_does_not_see_the_purelib_write_of_the_first_attempt(tmp_path: Path) -> None:
    test = "tests/test_isolated.py::test_isolated"
    venv, purelib = _venv(tmp_path)
    tree = _tree(tmp_path / "tree", {"tests/test_isolated.py": ISOLATED})
    lab = _lab(tmp_path, _manifest({test: []}), {"FLAKE_MARK": str(tmp_path / "mark")})

    verdict = run_tests.run((test,), tree, venv, 1, lab)

    assert (verdict.outcome, verdict.flaky, verdict.attempts) == ("passed", True, 2), verdict.log.read_text()
    assert not (purelib / "ci-lab-attempt.txt").exists()


@pytest.mark.feature("lab-test-unit-private-venv-view")
def test_a_child_pytest_with_the_dep_inputs_plugin_starts_on_a_read_only_venv(tmp_path: Path) -> None:
    test = "tests/test_child.py::test_child"
    venv, purelib = _venv(tmp_path)
    purelib.chmod(0o555)
    tree = _tree(tmp_path / "tree", {"tests/test_child.py": CHILD.format(root=str(ROOT))})
    lab = _lab(tmp_path, _manifest({test: []}), {})

    verdict = run_tests.run((test,), tree, venv, 1, lab)

    assert (verdict.outcome, verdict.attempts) == ("passed", 1), verdict.log.read_text()
