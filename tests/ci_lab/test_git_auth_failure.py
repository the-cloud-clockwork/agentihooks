"""The text the CI lab gives for a head expansion that failed."""

from subprocess import CalledProcessError

import pytest

from scripts.ci_lab import git_auth

pytestmark = pytest.mark.unit
EXITED = "Command '['git', 'fetch', 'origin']' returned non-zero exit status 128."


def failed(stderr: str | bytes | None, remote: str = "origin") -> str:
    return git_auth.failure(CalledProcessError(128, ["git", "fetch", remote], stderr=stderr))


@pytest.mark.feature("lab-expansion-names-the-git-error")
@pytest.mark.parametrize(
    ("stderr", "expected"),
    [
        ("fatal: no\n  such\tref\n", f"{EXITED}: fatal: no such ref"),
        (b"fatal: no\n  such\tref\n", f"{EXITED}: fatal: no such ref"),
        (b"fatal: bad \xff byte", f"{EXITED}: fatal: bad \ufffd byte"),
        (None, EXITED),
        ("", EXITED),
        (b" \n", EXITED),
    ],
)
def test_a_failed_git_command_adds_its_error_output_on_one_line(stderr: str | bytes | None, expected: str) -> None:
    assert failed(stderr) == expected


@pytest.mark.feature("lab-expansion-names-the-git-error")
def test_a_credential_is_masked_in_the_command_and_in_its_output_before_the_cut() -> None:
    remote = "https://user:word@github.com/owner/repo"
    masked = "https://***@github.com/owner/repo"
    exited = f"Command '['git', 'fetch', '{masked}']' returned non-zero exit status 128."
    assert failed(None, remote) == exited
    assert failed(f"cannot read {remote}", remote) == f"{exited}: cannot read {masked}"
    kept = "x" * (git_auth.ERROR_CHARS - len(masked) - 1)
    assert failed(f"{remote} {kept}yy") == f"{EXITED}: {masked} {kept}"


@pytest.mark.feature("lab-expansion-names-the-git-error")
def test_a_failure_outside_git_keeps_its_own_text() -> None:
    assert git_auth.failure(ValueError("no plan for https://user:word@host")) == "no plan for https://user:word@host"
