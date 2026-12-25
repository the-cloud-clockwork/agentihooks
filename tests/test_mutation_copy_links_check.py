"""The fresh session check that a repository link stays a link in the copy a mutation statistics round tests."""

import subprocess
import sys
from pathlib import Path

import pytest

from scripts.ci_mutation import links
from scripts.feature_checks import mutation_copy_links
from scripts.swarm import fresh_proof
from tests.swarm.hold_discovery import tracked

ROOT = Path(__file__).resolve().parents[1]
WITHOUT_ENGINE = """
import sys

sys.modules.update(dict.fromkeys(("libcst", "mutmut", "pytest")))
from scripts.feature_checks import mutation_copy_links

print(mutation_copy_links.kept())
"""

pytestmark = pytest.mark.unit


@pytest.mark.feature("mutation-stats-round-runs-to-the-end")
@pytest.mark.parametrize("fault", ["", "left as a copy", "names another file", "plain file linked"])
def test_the_link_check_needs_the_link_back_and_the_plain_file_kept(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    restore = links.restore_links

    def left(work: Path) -> None:
        return None

    def elsewhere(work: Path) -> None:
        restore(work)
        linked = work / "mutants/tree/linked.json"
        linked.unlink()
        linked.symlink_to("other.json")

    def every_file(work: Path) -> None:
        restore(work)
        plain = work / "mutants/tree/plain.json"
        plain.unlink()
        plain.symlink_to(work / "tree/plain.json")

    faults = {"left as a copy": left, "names another file": elsewhere, "plain file linked": every_file}
    if fault:
        monkeypatch.setattr(links, "restore_links", faults[fault])
    assert mutation_copy_links.kept() is not bool(fault)
    assert fresh_proof.CHECKS["mutation-copy-links"]() is not bool(fault)


@pytest.mark.feature("mutation-stats-round-runs-to-the-end")
def test_the_link_check_runs_in_a_session_without_the_mutation_engine() -> None:
    source = tracked(ROOT / "scripts", ROOT).parent
    done = subprocess.run(
        [sys.executable, "-c", WITHOUT_ENGINE], cwd=source, capture_output=True, text=True, timeout=60, check=False
    )
    assert (done.stdout, done.returncode) == ("True\n", 0), done.stderr
