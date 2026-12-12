from pathlib import Path

from scripts.ci_test_helpers import helpers


def _git(root: Path, *args: str) -> str:
    return str(root) + " ".join(args)


def listed_without_helpers(comparison: str) -> list[str]:
    # ruleid: feature-mutation-pathspec-omits-ci-test-helpers
    return ["git", "diff", "--name-only", comparison, "--", "hooks/", "scripts/", ".github/coverage/"]


def called_without_helpers(root: Path, comparison: str) -> str:
    # ruleid: feature-mutation-pathspec-omits-ci-test-helpers
    return _git(root, "diff", "--name-only", comparison, "--", "hooks/", "scripts/", ".github/coverage/")


def listed_with_helpers(root: Path, comparison: str) -> list[str]:
    # ok: feature-mutation-pathspec-omits-ci-test-helpers
    return ["git", "diff", "--name-only", comparison, "--", "hooks/", "scripts/", ".github/coverage/", *helpers(root)]


def called_with_helpers(root: Path, comparison: str) -> str:
    # ok: feature-mutation-pathspec-omits-ci-test-helpers
    return _git(
        root, "diff", "--name-only", comparison, "--", "hooks/", "scripts/", ".github/coverage/", *helpers(root)
    )


def sources_without_tests(paths: list[str]) -> list[str]:
    # ruleid: feature-mutation-pathspec-omits-ci-test-helpers
    return [
        "hooks/",
        "scripts/",
        *([".github/coverage/"] if any(p.startswith(".github/coverage/") for p in paths) else []),
    ]


def sources_with_tests(paths: list[str]) -> list[str]:
    # ok: feature-mutation-pathspec-omits-ci-test-helpers
    return [
        "hooks/",
        "scripts/",
        *([".github/coverage/"] if any(p.startswith(".github/coverage/") for p in paths) else []),
        *(["tests/"] if any(p.startswith("tests/") for p in paths) else []),
    ]
