"""The lab's test count unit on a head that dropped a package its base still imports: the base side gets the package, the
head side never sees it, and a lost test stays refused."""

import json
import os
import shutil
import subprocess
import sys
import sysconfig
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, cast

import pytest

from scripts import ci_wiring
from scripts.ci_lab import executors, static_gates, venvs
from scripts.ci_lab.outcomes import FAILED, PASSED
from scripts.ci_lab.sandbox import CannotRun, PortAllocator
from scripts.ci_lab.worker import Finished
from scripts.ci_lab.worktrees import Worktrees
from scripts.feature_checks import lab_count_base_packages
from scripts.swarm import fresh_proof
from tests.ci_lab import test_executors, test_venvs

ROOT = Path(__file__).resolve().parents[2]
COUNT = "test-count/hold-the-base-revision-s-test-count"
LOCK = ".github/test-requirements.lock"
KEPT = "kept-dependency==1.0\n"
DROPPED = "dropped-dependency==8.1.0 \\\n    --hash=sha256:aa\n"
IMPORTS = "import dropped_dependency\n"
TESTS = "def test_a():\n    pass\n\n\ndef test_b():\n    pass\n"
CARRIED = ("tests/count_floor.py", "scripts/ci_cpu_quota.py")
MISS = "Because dropped-dependency was not found in the cache and you require dropped-dependency==8.1.0"
UV = """#!{python}
import json, os, pathlib, sys
argv = sys.argv[1:]
with open({record!r}, "a") as record:
    offline = os.environ.get("UV_OFFLINE", "")
    record.write(json.dumps({{"argv": argv, "offline": offline, "cwd": os.getcwd()}}) + "\\n")
if {miss!r}:
    print({miss!r})
    sys.exit(1)
folder = pathlib.Path(argv[argv.index("--target") + 1])
folder.mkdir()
for pin in argv[argv.index("--no-deps") + 1 :]:
    (folder / (pin.partition("==")[0].replace("-", "_") + ".py")).write_text("")
"""


@dataclass(frozen=True)
class Lab:
    """A worker pod over one repository's base and head trees, with a stand in uv that records its calls."""

    folder: Path
    trees: dict[str, Path]
    pod: executors.Pod

    def commit(self, name: str, files: dict[str, str]) -> None:
        """Cut the tree of a revision from the one before it with the files written."""
        source = self.folder / "source"
        for path, text in files.items():
            (source / path).parent.mkdir(parents=True, exist_ok=True)
            (source / path).write_text(text)
        git = [*test_executors.GIT, "-C", str(source)]
        subprocess.run([*git, "add", "--all"], check=True)
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", name], check=True)
        subprocess.run([*git, "worktree", "add", "-q", "--detach", str(self.folder / name)], check=True)
        self.trees[{"base": "b1", "head": "h1"}[name]] = self.folder / name

    def uv(self, miss: str = "") -> None:
        script = self.folder / "bin" / "uv"
        script.write_text(UV.format(python=sys.executable, record=str(self.folder / "uv.jsonl"), miss=miss))
        script.chmod(0o755)

    def installs(self) -> list[dict[str, Any]]:
        record = self.folder / "uv.jsonl"
        return [json.loads(line) for line in record.read_text().splitlines()] if record.exists() else []

    def grade(self) -> Finished:
        return executors.static(self.pod, test_executors.lease("static", "k", (COUNT,)), self.pod.runs)


@pytest.fixture
def lab(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Lab:
    tools = tmp_path / "bin"
    tools.mkdir()
    bwrap = tools / "bwrap"
    bwrap.write_text(
        f'#!/bin/sh\necho "$@" >> "{tmp_path}/bwrap.calls"\nwhile [ "$1" != "--" ]; do shift; done\nshift\nexec "$@"\n'
    )
    bwrap.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}{os.pathsep}{os.environ['PATH']}")
    venv = tmp_path / "shared"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True)
    [purelib] = venv.glob("lib/python*/site-packages")
    (purelib / "installed.pth").write_text(f"{sysconfig.get_path('purelib')}\n")
    monkeypatch.setattr(executors.venvs, "venv_for", test_executors.Recorder((venv, False)))
    monkeypatch.setattr(venvs, "BASE_ONLY", ROOT / ".github/scripts/base-only-deps.sh", raising=False)
    trees = {"g1": ROOT}
    node = tmp_path / "node"
    node.mkdir()
    (node / "warmed-lock").write_text("lock\n")
    pod = executors.Pod(
        executors.Trees(cast("Worktrees", test_executors.FakeWorktrees(trees))),
        tmp_path / "pod",
        PortAllocator(41100, 41999, 10),
        {"LANG": "C.UTF-8"},
        120.0,
        node_cache=node,
    )
    pod.runs.mkdir(parents=True)
    source = tmp_path / "source"
    for path in CARRIED:
        (source / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / path, source / path)
    subprocess.run([*test_executors.GIT, "init", "-q", str(source)], check=True)
    made = Lab(tmp_path, trees, pod)
    made.uv()
    files = {LOCK: KEPT + DROPPED, "tests/__init__.py": "", "tests/conftest.py": IMPORTS, "tests/test_kept.py": TESTS}
    made.commit("base", files)
    return made


@pytest.mark.feature("lab-count-base-only-packages")
def test_a_base_that_imports_a_package_the_head_dropped_is_counted(lab: Lab) -> None:
    lab.commit("head", {LOCK: KEPT, "tests/conftest.py": ""})

    finished = lab.grade()

    assert "head collects 2 tests, base floor 2" in finished.log.read_text()
    assert finished.outcome == PASSED
    [install] = lab.installs()
    assert install["argv"][:2] == ["pip", "install"]
    assert install["argv"][-2:] == ["--no-deps", "dropped-dependency==8.1.0"]
    assert (install["offline"], install["cwd"]) == ("1", str(lab.trees["b1"].resolve()))
    assert "--unshare-net" in (lab.folder / "bwrap.calls").read_text().splitlines()[0]
    assert not (lab.pod.runs / "venv").exists()


@pytest.mark.feature("lab-count-base-only-packages")
def test_a_head_that_dropped_the_package_and_lost_a_test_is_refused(lab: Lab) -> None:
    lost = TESTS.partition("\n\n\n")[0] + "\n"
    lab.commit("head", {LOCK: KEPT, "tests/conftest.py": "", "tests/test_kept.py": lost})

    finished = lab.grade()

    assert finished.outcome == FAILED
    assert "tests/test_kept.py::test_b is in the base and not in the head" in finished.log.read_text()


@pytest.mark.feature("lab-count-base-only-packages")
def test_a_head_that_still_imports_the_package_it_dropped_is_refused(lab: Lab) -> None:
    lab.commit("head", {LOCK: KEPT})

    finished = lab.grade()

    assert finished.outcome == FAILED
    log = finished.log.read_text()
    assert "No module named 'dropped_dependency'" in log
    assert "Collecting the head tests failed" in log
    assert "Collecting the base tests failed" not in log


@pytest.mark.feature("lab-count-base-only-packages")
def test_a_package_the_node_cache_lacks_refuses_the_unit_by_name(lab: Lab) -> None:
    lab.commit("head", {LOCK: KEPT, "tests/conftest.py": ""})
    lab.uv(miss=MISS)

    with pytest.raises(CannotRun, match="^uv cache miss for .*: dropped-dependency; its log is ") as refused:
        lab.grade()

    assert refused.value.missing == ("dropped-dependency",)


@pytest.mark.feature("lab-count-base-only-packages")
@pytest.mark.parametrize(("lock", "job"), [(KEPT + DROPPED, "test-count"), (KEPT, "lint")], ids=["same-lock", "lint"])
def test_nothing_is_installed_for_a_base_with_the_same_lock_or_for_another_job(
    monkeypatch: pytest.MonkeyPatch, lab: Lab, lock: str, job: str
) -> None:
    lab.commit("head", {LOCK: lock})
    registry = json.loads((ROOT / static_gates.REGISTRY).read_text())
    workflow = (ROOT / static_gates.WORKFLOW).read_text()
    [count] = [gate for gate in static_gates.discover(workflow, registry, ci_wiring.load(ROOT)) if gate.name == COUNT]
    monkeypatch.setattr(executors, "gate", test_executors.Recorder(replace(count, job=job, run="true")))

    assert lab.grade().outcome == PASSED

    assert lab.installs() == []
    assert not (lab.pod.venvs / "uv-cache").exists()


@pytest.mark.feature("lab-count-base-only-packages")
def test_the_install_reads_the_cache_the_node_loaded_for_the_lock_of_the_base(
    monkeypatch: pytest.MonkeyPatch, lab: Lab
) -> None:
    lab.commit("head", {LOCK: KEPT, "tests/conftest.py": ""})
    asked: list[str] = []
    lent: Callable[..., Any] = venvs.lent_for

    def spied(source: Path, digest: str, root: Path) -> Any:
        asked.append(digest)
        return lent(source, digest, root)

    monkeypatch.setattr(venvs, "lent_for", spied)
    assert lab.grade().outcome == PASSED
    assert asked == [executors.lockfile_digest(lab.trees["b1"])]


@pytest.mark.feature("lab-count-base-only-packages")
def test_the_packages_answer_only_a_process_that_starts_in_the_base(lab: Lab, tmp_path: Path) -> None:
    lab.commit("head", {LOCK: KEPT, "tests/conftest.py": ""})
    base, head = lab.trees["b1"], lab.trees["h1"]
    folder = tmp_path / "unit"
    folder.mkdir()
    viewed = venvs.view(tmp_path / "shared", folder)
    venvs.lend_base(viewed, base, head, executors.lockfile_digest(base), lab.pod.venvs, lab.pod.build)
    link = tmp_path / "link"
    link.symlink_to(base)
    beside = tmp_path / "base-beside"
    beside.mkdir()

    def finds(cwd: Path) -> bool:
        probe = "import importlib.util; print(importlib.util.find_spec('dropped_dependency') is not None)"
        argv = [str(viewed / "bin" / "python"), "-c", probe]
        ran = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, check=True)
        assert ran.stderr == ""
        return ran.stdout == "True\n"

    seen = [finds(cwd) for cwd in (base, link, base / "tests", head, beside, tmp_path)]
    assert seen == [True, True, True, False, False, False]


@pytest.mark.feature("lab-count-base-only-packages")
def test_a_head_that_only_moved_a_pin_gets_no_folder_and_no_hook(lab: Lab, tmp_path: Path) -> None:
    lab.commit("head", {LOCK: KEPT + DROPPED.replace("8.1.0", "9.0")})
    folder = tmp_path / "unit"
    folder.mkdir()
    viewed = venvs.view(tmp_path / "shared", folder)
    before = sorted(viewed.rglob("*"))
    base, head = lab.trees["b1"], lab.trees["h1"]

    venvs.lend_base(viewed, base, head, test_venvs.DIGEST, lab.pod.venvs, lab.pod.build)

    assert sorted(viewed.rglob("*")) == before
    assert lab.installs() == []


@pytest.mark.feature("lab-count-base-only-packages")
def test_the_registered_check_sees_the_base_alone_get_the_package() -> None:
    assert fresh_proof.CHECKS["lab-count-base-packages"] is lab_count_base_packages.lent_to_the_base_alone
    assert lab_count_base_packages.lent_to_the_base_alone()


@pytest.mark.feature("lab-count-base-only-packages")
@pytest.mark.parametrize("source", ["", "import site\nsite.addsitedir({packages!r})\n"], ids=["to none", "to all"])
def test_the_registered_check_fails_once_the_package_reaches_no_side_or_both(
    monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    monkeypatch.setattr(venvs, "LENDER_SOURCE", source)
    assert not lab_count_base_packages.lent_to_the_base_alone()
