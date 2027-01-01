"""A lab test batch runs its tests when the head no longer matches the manifest the batch was cut from."""

import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_lab import expand_tests, run_tests
from scripts.ci_lab.digests import Toolchain
from scripts.ci_lab.units import Priority
from tests.ci_lab import test_scheduler as fixtures
from tests.ci_lab.test_run_tests import VENV, _lab, _manifest, _tree, bubblewrap

__all__ = ["bubblewrap"]

ROOT = Path(__file__).resolve().parents[2]
TOOLCHAIN = Toolchain("3.12", {}, "lock", "project", "image", {})
KEPT = "tests/test_kept.py"
MOVED = "tests/test_moved.py"
GONE = "tests/test_gone.py"
staticless = fixtures.staticless


def _records(*tests: str) -> dict[str, Any]:
    return {"units": [], "tests": {test: {"units": [], "files": [], "escapes": False} for test in tests}}


@pytest.mark.feature("lab-stale-test-names")
def test_a_listed_module_changed_since_the_manifest_runs_whole_and_a_gone_one_makes_no_unit() -> None:
    manifest = _records(f"{KEPT}::test_a", f"{MOVED}::test_old", f"{GONE}::test_a")
    tree = {KEPT: b"def test_a():\n    pass\n", MOVED: b"def test_new():\n    pass\n"}
    former = {KEPT: "1", MOVED: "2", GONE: "3"}

    found = expand_tests.units(manifest, tree, {KEPT: "1", MOVED: "9"}, {}, TOOLCHAIN, former)

    assert [unit.members for unit in found] == [(f"{KEPT}::test_a",), (MOVED,)]


@pytest.mark.feature("lab-stale-test-names")
def test_a_whole_module_unit_rekeys_on_a_file_its_manifest_tests_opened() -> None:
    manifest = _records(f"{MOVED}::test_old")
    manifest["tests"][f"{MOVED}::test_old"]["outside"] = ["docs/guide.md"]

    def key(guide: bytes) -> str:
        tree = {MOVED: b"def test_new():\n    pass\n", "docs/guide.md": guide}
        (unit,) = expand_tests.units(manifest, tree, {MOVED: "9"}, {}, TOOLCHAIN, {MOVED: "2"})
        return unit.key

    assert key(b"one") == key(b"one")
    assert key(b"one") != key(b"two")


@pytest.mark.feature("lab-stale-test-names")
@pytest.mark.usefixtures("staticless")
@pytest.mark.parametrize("tier", [Priority.PROMOTION, Priority.BACKFILL, Priority.QUEUE])
def test_a_head_runs_a_test_module_changed_since_the_manifest_whole(tmp_path: Path, tier: Priority) -> None:
    suite = fixtures._suite(tmp_path, fixtures.DELIVERY["lab"])
    fixtures._git(suite.repo, "switch", "-q", "-c", "renamed", suite.base)
    base = fixtures._commit(suite.repo, {"tests/test_beta.py": "def test_renamed():\n    pass\n"})
    head = fixtures._commit(suite.repo, {"scripts/alpha.py": fixtures.ALPHA.replace("return 2", "return 3")})
    request = replace(suite.request(tier, head), base=base)

    found = fixtures.Port(fixtures.SUITE_MANIFEST).expander(tmp_path).expand(request)

    whole = [("tests/test_beta.py",)]
    listed = [] if tier == Priority.QUEUE else [(fixtures.FIRST_TEST,), (fixtures.OTHER_TEST,)]
    assert [unit.members for unit in found.gates["unit"]] == listed + whole


ENVIRONMENTS = "\n\n".join(
    f"@pytest.mark.{mark}\ndef test_{mark}():\n    raise AssertionError\n" for mark in ("docker", "network")
)


@pytest.mark.feature("lab-leaves-docker-and-network-tests-out")
def test_docker_and_network_tests_are_left_out_and_browser_tests_run(tmp_path: Path) -> None:
    passing = "@pytest.mark.browser\ndef test_browser():\n    pass\n\n\ndef test_plain():\n    pass\n"
    source = f"import pytest\n\n\n{ENVIRONMENTS}\n\n{passing}"
    path = "tests/test_marked.py"
    manifest = _records(*(f"{path}::test_{name}" for name in ("browser", "docker", "network", "plain")))

    (unit,) = expand_tests.units(manifest, {path: source.encode()}, {}, {}, TOOLCHAIN)
    markers = "[pytest]\nmarkers =\n    browser: b\n    docker: d\n    network: n\n"
    tree = _tree(tmp_path / "tree", {path: source, "pytest.ini": markers})
    verdict = run_tests.run((path,), tree, VENV, 1, _lab(tmp_path, _manifest({}), {}))

    kept = {f"{path}::test_browser", f"{path}::test_plain"}
    assert set(unit.members) == kept
    assert (verdict.outcome, set(verdict.durations)) == ("passed", kept), verdict.log.read_text()


@pytest.mark.feature("lab-stale-test-names")
def test_a_batch_naming_a_test_the_head_lacks_runs_its_module_and_is_no_flake(tmp_path: Path) -> None:
    batch = (f"{MOVED}::test_kept", f"{MOVED}::test_case[old]")
    source = (
        "import pytest\n\n\ndef test_kept():\n    pass\n\n\n"
        "@pytest.mark.parametrize('name', ['new'])\ndef test_case(name):\n    pass\n"
    )
    tree = _tree(tmp_path / "tree", {MOVED: source})
    lab = _lab(tmp_path, _manifest(dict.fromkeys(batch, [])), {})

    verdict = run_tests.run(batch, tree, VENV, 1, lab)

    assert (verdict.outcome, verdict.flaky, verdict.attempts) == ("passed", False, 1), verdict.log.read_text()
    assert set(verdict.durations) == {f"{MOVED}::test_kept", f"{MOVED}::test_case[new]"}
    assert not lab.flakes.exists()


@pytest.mark.feature("lab-stale-test-names")
def test_a_stale_batch_whose_module_fails_stays_red_after_a_retry(tmp_path: Path) -> None:
    batch = (f"{MOVED}::test_old",)
    tree = _tree(tmp_path / "tree", {MOVED: "def test_new():\n    assert 1 == 2\n"})

    verdict = run_tests.run(batch, tree, VENV, 1, _lab(tmp_path, _manifest({batch[0]: []}), {}))

    assert (verdict.outcome, verdict.attempts) == ("failed", 2)
    assert "assert 1 == 2" in verdict.log.read_text()


@pytest.mark.feature("lab-stale-test-names")
def test_a_module_that_fails_to_import_stays_red(tmp_path: Path) -> None:
    batch = (f"{MOVED}::test_a",)
    tree = _tree(tmp_path / "tree", {MOVED: "import no_such_module\n\n\ndef test_a():\n    pass\n"})

    verdict = run_tests.run(batch, tree, VENV, 1, _lab(tmp_path, _manifest({batch[0]: []}), {}))

    assert verdict.outcome == "failed"
    assert "no_such_module" in verdict.log.read_text()


@pytest.mark.feature("lab-stale-test-names")
@pytest.mark.parametrize("partitioned", [False, True])
def test_a_whole_module_that_holds_no_test_is_green(tmp_path: Path, partitioned: bool) -> None:
    tree = _tree(tmp_path / "tree", {MOVED: "def helper():\n    return 1\n"})

    member = f"{MOVED}@ci-lab-shard-0-2" if partitioned else MOVED
    verdict = run_tests.run((member,), tree, VENV, 1, _lab(tmp_path, _manifest({}), {}))

    assert (verdict.outcome, verdict.flaky, verdict.attempts) == ("passed", False, 1), verdict.log.read_text()


@pytest.mark.feature("lab-unit-path-holds-image-tools")
def test_a_unit_finds_the_tools_the_worker_image_installs(tmp_path: Path) -> None:
    path = run_tests._environment(tmp_path, tmp_path / "venv", tmp_path, {})["PATH"]
    assert path.split(os.pathsep) == [str(tmp_path / "venv/bin"), "/usr/local/bin", *os.defpath.split(os.pathsep)]


COLLECT = """
import sys
sys.meta_path[:] = [finder for finder in sys.meta_path if "editable" not in repr(finder).lower()]
import pytest
sys.exit(pytest.main(["--collect-only", "-q", "-p", "no:cacheprovider", *sys.argv[1:]]))
"""


@pytest.mark.feature("suite-scripts-folder-last-on-path")
def test_a_profile_guard_file_collects_alone_without_an_editable_install() -> None:
    environment = {name: value for name, value in os.environ.items() if not name.startswith(("PYTEST_", "COV_"))}
    environment.pop("PYTHONPATH", None)
    alone = "tests/profiles/test_read_only_shell_tags.py"
    ran = subprocess.run(
        [sys.executable, "-c", COLLECT, alone], cwd=ROOT, env=environment, capture_output=True, text=True
    )
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert f"{alone}::" in ran.stdout
