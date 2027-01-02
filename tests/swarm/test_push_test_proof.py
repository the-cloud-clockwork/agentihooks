import pytest

from scripts.swarm import push_test_proof


@pytest.mark.feature("bundle-tests-close-on-push")
def test_a_selected_file_needs_its_own_passed_case() -> None:
    text = "\n".join(
        [
            "##[group]Run set -euo pipefail",
            'read -ra files <<< "$FILES"',
            'python -m pytest -q "${files[@]}"',
            "FILES: tests/test_changed.py tests/test_other.py",
            "##[endgroup]",
            "tests/test_other.py::test_pass PASSED [100%]",
            "1 passed, 1 skipped in 0.1s",
        ]
    )
    assert "tests/test_changed.py" not in push_test_proof._selected(text)


@pytest.mark.feature("bundle-tests-close-on-push")
def test_execution_evidence_does_not_cross_step_boundaries() -> None:
    text = "\n".join(
        [
            "##[group]Run echo selection",
            "FILES: tests/test_changed.py",
            "##[endgroup]",
            "##[group]Run set -euo pipefail",
            'read -ra files <<< "$FILES"',
            'python -m pytest -q "${files[@]}"',
            "##[endgroup]",
            "tests/test_changed.py::test_pass PASSED [100%]",
            "1 passed in 0.1s",
        ]
    )
    assert not push_test_proof._selected(text)
