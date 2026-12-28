from typing import Any
from unittest.mock import patch

from scripts.feature_checks import tests_only_close

PAGE = "docs/pillars/swarm.md"


def reads() -> bool:
    from scripts.swarm import fresh_proof

    pages = [
        [PAGE],
        ["docs/reference/ci-lab.md", "docs/reference/index.md"],
        [PAGE, "changelog.d/page.md", "feature-map.d/page.json"],
    ]
    held = [[PAGE, path] for path in (tests_only_close.RUNTIME, "docs/AGENTS.md", "profiles/engineer/README.md")]
    mixed = [PAGE, tests_only_close.TEST]
    return (
        all(_refusal(paths) == "" for paths in pages)
        and all(fresh_proof.NAMELESS in _refusal(paths) for paths in held)
        and _refusal(mixed) == ""
        and "green dev run" in _refusal(mixed, log="")
    )


def _refusal(paths: list[str], log: str = tests_only_close.RAN) -> str:
    github = tests_only_close._github

    def read(endpoint: str, changed: str, runtime: str) -> Any:
        response = github(endpoint, changed, runtime)
        if endpoint.startswith(f"repos/o/r/commits/{tests_only_close.LANDED}?"):
            response["files"] = [{"filename": path} for path in paths]
        if "/actions/workflows/" in endpoint and not any(path.startswith("tests/") for path in paths):
            raise AssertionError("A page only fix must not ask for a test run")
        return response

    with patch.object(tests_only_close, "_github", read):
        return tests_only_close._refusal(paths[0], log=log)
