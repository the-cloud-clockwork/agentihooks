"""A mutation shard uploads only the killing tests it recorded itself, and the merge still hands the whole store on."""

import os
import shutil
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from scripts.ci_mutation.killers import KillMemory
from scripts.ci_mutation.runner import seed_measured_shard
from scripts.ci_mutation.stats import SharedStats
from tests.helpers.workflow_yaml import load_yaml

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
RESTORE = "Restore the tests that killed this branch's earlier mutants"
MUTATE = "Mutate dispatched Python files"
STORE = ".mutation-stats/killers"


def steps(job: str) -> list[dict[str, Any]]:
    """Return the steps of a job of the Tests workflow from the restore of the store on."""
    found = cast("list[dict[str, Any]]", load_yaml(ROOT / ".github/workflows/test.yml")["jobs"][job]["steps"])
    return found[[step.get("name") for step in found].index(RESTORE) :]


def kill(folder: Path, mutant: str) -> None:
    """Record a killed mutant the way a shard does."""
    memory = KillMemory(folder)
    memory.prepare(mutant, ["tests/test_a.py::test_a"])
    memory.pytest_runtest_logreport(cast(Any, SimpleNamespace(failed=True, nodeid="tests/test_a.py::test_a")))


def names(folder: Path) -> set[str]:
    return {path.name for path in folder.iterdir()} if folder.is_dir() else set()


def shard(root: Path, stored: list[str], killed: str) -> Path:
    """Run the shard job's own shell around a shard that restored a store and killed one mutant."""
    temporary = root / "runner"
    temporary.mkdir(parents=True)
    work = root / ".mutation-gate/0-work"
    for step in steps("mutation-shard"):
        if step.get("name") == RESTORE:
            for mutant in stored:
                kill(root / step["with"]["path"], mutant)
        elif step.get("name") == MUTATE:
            for path in temporary.iterdir():
                os.utime(path, (time.time() - 60, time.time() - 60))
            work.mkdir(parents=True)
            seed_measured_shard(SharedStats(root / ".mutation-stats", "head").group(0), "key", work)
            kill(work / "killers", killed)
        elif "killers" in step.get("run", ""):
            environ = {**os.environ, "RUNNER_TEMP": str(temporary)}
            subprocess.run(["bash", "-e", "-c", step["run"]], cwd=root, env=environ, check=True)
            for path in (root / STORE).glob("*"):
                os.utime(path, (time.time() - 120, time.time() - 120))
    return root / ".mutation-killers"


@pytest.mark.feature("mutation-shard-uploads-its-own-killers")
def test_a_shard_that_restored_a_store_and_killed_one_mutant_uploads_one_file(tmp_path: Path) -> None:
    stored = [f"scripts.a.x_f{index}__mutmut_1" for index in range(5)]
    uploaded = shard(tmp_path, stored, "scripts.b.x_g__mutmut_1")
    assert len(names(tmp_path / STORE)) == 5
    assert len(names(uploaded)) == 1
    assert not names(uploaded) & names(tmp_path / STORE)


@pytest.mark.feature("mutation-shard-uploads-its-own-killers")
def test_a_kill_the_store_already_held_is_uploaded_when_the_shard_records_it_again(tmp_path: Path) -> None:
    stored = [f"scripts.a.x_f{index}__mutmut_1" for index in range(5)]
    uploaded = shard(tmp_path, stored, stored[0])
    assert len(names(uploaded)) == 1
    assert names(uploaded) < names(tmp_path / STORE)


@pytest.mark.feature("mutation-shard-uploads-its-own-killers")
def test_a_shard_without_a_store_uploads_what_it_recorded(tmp_path: Path) -> None:
    assert len(names(shard(tmp_path, [], "scripts.b.x_g__mutmut_1"))) == 1


@pytest.mark.feature("mutation-shard-uploads-its-own-killers")
def test_the_merge_hands_the_old_store_and_every_shards_own_files_to_the_next_gate(tmp_path: Path) -> None:
    stored = [f"scripts.a.x_f{index}__mutmut_1" for index in range(5)]
    uploads = [shard(tmp_path / f"{index}", stored, f"scripts.b.x_g{index}__mutmut_1") for index in range(3)]
    merged = tmp_path / "merge"
    for step in steps("mutation"):
        given = step.get("with", {})
        if step.get("name") == RESTORE:
            for mutant in stored:
                kill(merged / given["path"], mutant)
        elif given.get("pattern") == "mutation-killers-*" and "if" in step and "outcome" not in step["if"]:
            assert given["merge-multiple"] is True
            for upload in uploads:
                shutil.copytree(upload, merged / given["path"], dirs_exist_ok=True)
        elif str(step.get("uses", "")).startswith("actions/cache/save@"):
            assert len(names(merged / given["path"])) == 5 + 3
            return
    pytest.fail("The merge job saves no store for the next gate")
