"""The fresh session check that the loaded email skill reads the copy of the doc a master on another computer saved."""

from pathlib import Path
from typing import Any

import pytest

from hooks.context import profile_chain
from scripts.feature_checks import progress_email_doc_copy
from scripts.swarm import fresh_proof, progress_email
from tests.swarm.test_fresh_checks import progress_email_bundle

pytestmark = pytest.mark.unit

CHECK = "progress-email-doc-copy"
COPY = """
import os

work_main = main


def stored(action, given=None):
    argv = ["agentihooks", "progress-email", action, "probe"]
    return _state.subprocess.run(argv, input=json.dumps(given)).stdout


def read_doc(key):
    done = subprocess.run(["gws", "docs"])
    if done.returncode:
        raise SystemExit(done.stderr)
    return json.loads(done.stdout)


def main(argv):
    if os.environ.get("AGENTIHOOKS_SWARM"):
        return work_main(argv)
    if argv == ["--save"]:
        return print(stored("save-doc", read_doc("probe")))
    copy = json.loads(stored("doc")) or {"document": read_doc("probe"), "saved_at": 1}
    total = len(copy["document"]["tabs"])
    print(json.dumps({"doc": {"total": total}, "doc_read_at": copy["saved_at"] if argv else None}))
"""


def with_doc_copy(state: dict[str, Any], copy: str = COPY) -> dict[str, Any]:
    """Give the made up bundle of the state a collector that saves and reads the doc as copy says."""
    folder = "profiles/master/.claude/skills/swarm-progress-notification-email/scripts"
    scripts = Path(state["bundle"]["path"]) / folder
    (scripts / "collect.py").write_text((scripts / "collect.py").read_text() + copy)
    (scripts / "_state.py").write_text((scripts / "_state.py").read_text() + "\nimport subprocess\n")
    return state


@pytest.mark.feature("progress-email-doc-copy")
@pytest.mark.parametrize(
    ("kept", "broken", "expected"),
    [
        ("", "", True),
        ('json.loads(stored("doc"))', '{"document": read_doc("probe"), "saved_at": 1}', False),
        ('print(stored("save-doc", read_doc("probe")))', "print(read_doc('probe'))", False),
        ('stored("save-doc", read_doc("probe"))', '[stored("save-doc", read_doc("probe")), read_doc("probe")]', False),
        ('copy["saved_at"] if argv else None', "None", False),
        ('copy["saved_at"] if argv else None', 'copy["saved_at"]', False),
    ],
    ids=["copy read", "read live", "nothing saved", "words printed", "old copy unnamed", "fresh copy named"],
)
def test_the_check_passes_only_when_the_sender_reads_the_saved_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kept: str, broken: str, expected: bool
) -> None:
    assert fresh_proof.CHECKS[CHECK] is progress_email_doc_copy.holds
    copy = COPY.replace(kept, broken) if kept else COPY
    state = with_doc_copy(progress_email_bundle(tmp_path / "bundle"), copy)
    monkeypatch.setattr(profile_chain, "read_state", lambda: state)
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "sw")
    assert fresh_proof.CHECKS[CHECK]() is expected


@pytest.mark.feature("progress-email-doc-copy")
def test_the_check_fails_once_the_command_keeps_no_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state = with_doc_copy(progress_email_bundle(tmp_path / "bundle"))
    monkeypatch.setattr(profile_chain, "read_state", lambda: state)

    def dropped(*_: Any) -> None:
        return None

    monkeypatch.setattr(progress_email, "save_copy", dropped)
    assert not fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("progress-email-doc-copy")
def test_the_check_fails_without_a_bundle(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENTIHOOKS_BUNDLE_PATH", raising=False)
    monkeypatch.setattr(profile_chain, "read_state", lambda: {})
    assert not fresh_proof.CHECKS[CHECK]()
