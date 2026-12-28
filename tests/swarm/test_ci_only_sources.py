import base64
import hashlib
from collections.abc import Callable
from typing import Any

import pytest

from scripts.storage.errors import StoreError
from scripts.swarm import ci_only_sources, fresh_proof, store
from tests.store_double import StoreDouble
from tests.swarm.test_tests_only_proof import OLD, SHA, close, proof

_fixture = proof


@pytest.fixture
def sources() -> dict[str, str]:
    return {
        "pyproject.toml": '[project.scripts]\napp = "runtime:main"\n',
        "runtime.py": "def main():\n    return None\n",
        ".github/workflows/check.yml": "jobs:\n  check:\n    steps:\n      - run: bash packaging/proof.sh\n",
        "packaging/proof.sh": "python -m ci.check\n",
        "ci/__init__.py": "",
        "ci/check.py": "from ci import helper\n",
        "ci/helper.py": "value = 1\n",
    }


def repository(sources: dict[str, str], truncated: bool = False) -> Callable[[str], Any]:
    blobs = {hashlib.sha256(path.encode()).hexdigest(): text for path, text in sources.items()}
    tree = [{"path": path, "type": "blob", "sha": hashlib.sha256(path.encode()).hexdigest()} for path in sources]

    def read(path: str) -> Any:
        if "/git/trees/" in path:
            return {"tree": tree, "truncated": truncated}
        if "/git/blobs/" in path:
            return {"encoding": "base64", "content": base64.b64encode(blobs[path.rsplit("/", 1)[1]].encode()).decode()}
        raise AssertionError(path)

    return read


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
def test_workflow_commands_and_packaging_determine_ci_only_sources(sources: dict[str, str]) -> None:
    from scripts.swarm import ci_only_sources

    eligible = ci_only_sources.eligible("o/r", SHA, repository(sources))
    assert {"packaging/proof.sh", "ci/check.py", "ci/helper.py"} <= eligible
    assert "runtime.py" not in eligible
    assert ".github/workflows/check.yml" not in eligible


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
@pytest.mark.parametrize(
    "runtime",
    [
        "from ci import check\n",
        "def main():\n    from ci import check\n",
        'target = "ci.check"\n',
    ],
)
def test_runtime_dependencies_keep_the_session_requirement(sources: dict[str, str], runtime: str) -> None:
    from scripts.swarm import ci_only_sources

    sources["runtime.py"] = runtime
    eligible = ci_only_sources.eligible("o/r", SHA, repository(sources))
    assert "ci/check.py" not in eligible
    assert "ci/helper.py" not in eligible


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
def test_packaged_console_entrypoints_keep_the_session_requirement(sources: dict[str, str]) -> None:
    from scripts.swarm import ci_only_sources

    sources["pyproject.toml"] = '[project.scripts]\napp = "ci.check:main"\n'
    assert "ci/check.py" not in ci_only_sources.eligible("o/r", SHA, repository(sources))


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
def test_service_startup_keeps_the_session_requirement(sources: dict[str, str]) -> None:
    from scripts.swarm import ci_only_sources

    sources["Dockerfile"] = 'CMD ["bash", "packaging/proof.sh"]\n'
    assert not ci_only_sources.eligible("o/r", SHA, repository(sources))


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
@pytest.mark.parametrize(
    "runtime",
    [
        "import importlib\ndef main(target):\n    return importlib.import_module(target)\n",
        "import importlib\nloader = importlib.import_module\n",
        "import importlib\nloader = getattr(importlib, 'import_' + 'module')\n",
    ],
)
def test_unresolved_dynamic_imports_keep_the_session_requirement(sources: dict[str, str], runtime: str) -> None:
    from scripts.swarm import ci_only_sources

    sources["runtime.py"] = runtime
    assert not ci_only_sources.eligible("o/r", SHA, repository(sources))


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
@pytest.mark.parametrize("missing", ["pyproject.toml", "packaging/proof.sh"])
def test_incomplete_packaging_evidence_keeps_the_session_requirement(sources: dict[str, str], missing: str) -> None:
    from scripts.swarm import ci_only_sources

    sources.pop(missing)
    assert not ci_only_sources.eligible("o/r", SHA, repository(sources))


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
def test_a_truncated_source_tree_keeps_the_session_requirement(sources: dict[str, str]) -> None:
    from scripts.swarm import ci_only_sources

    assert not ci_only_sources.eligible("o/r", SHA, repository(sources, truncated=True))


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
@pytest.mark.parametrize("executed", [True, False])
def test_a_ci_source_fix_requires_execution_of_its_recorded_consumers(
    sources: dict[str, str], proof: dict[str, Any], monkeypatch: pytest.MonkeyPatch, executed: bool
) -> None:
    read, source = fresh_proof._read, repository(sources)

    def github(path: str) -> Any:
        return source(path) if "/git/" in path else read(path)

    monkeypatch.setattr(fresh_proof, "_read", github)
    proof["files"] = [{"filename": "ci/check.py"}]
    proof["manifest"] = (
        "record",
        {"units": [], "tests": {"tests/swarm/test_example.py::test_one": {"units": [], "files": ["ci/check.py"]}}},
    )
    if not executed:
        proof["log"] = ""
    result = close()
    assert result == "" if executed else "green dev run" in result


class GitHub:
    """A repository that lists what it was asked, and answers the reads of one kind with a break while it has one."""

    def __init__(self, sources: dict[str, str], truncated: bool = False) -> None:
        self.source = repository(sources, truncated)
        self.asked: list[str] = []
        self.kind = ""
        self.answer: dict[str, Any] | None = None

    def breaks(self, kind: str, answer: dict[str, Any] | None) -> None:
        self.kind, self.answer = kind, answer

    def __call__(self, path: str) -> Any:
        self.asked.append(path)
        if not self.kind or self.kind not in path:
            return self.source(path)
        if self.answer is None:
            raise store.SwarmError("GitHub API: timed out")
        return self.answer


@pytest.fixture
def kept(monkeypatch: pytest.MonkeyPatch) -> Any:
    client = StoreDouble()
    monkeypatch.setattr(store, "shared_client", lambda: client)
    return client


@pytest.mark.feature("landed-fix-sources-read-once")
def test_two_passes_over_one_landed_fix_read_its_sources_once(
    sources: dict[str, str], proof: dict[str, Any], kept: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    read, github = fresh_proof._read, GitHub(sources)
    monkeypatch.setattr(fresh_proof, "_read", lambda path: github(path) if "/git/" in path else read(path))
    proof["files"] = [{"filename": "ci/check.py"}]
    consumer = {"units": [], "files": ["ci/check.py"]}
    proof["manifest"] = ("record", {"units": [], "tests": {"tests/swarm/test_example.py::test_one": consumer}})
    assert close() == ""
    asked = len(github.asked)
    assert asked
    assert close() == ""
    assert len(github.asked) == asked


@pytest.mark.feature("landed-fix-sources-read-once")
@pytest.mark.parametrize(
    ("kind", "answer"),
    [
        ("/git/trees/", None),
        ("/git/trees/", {}),
        ("/git/trees/", {"truncated": False, "tree": [{}]}),
        ("/git/blobs/", None),
        ("/git/blobs/", {}),
        ("/git/blobs/", {"encoding": "none", "content": ""}),
    ],
)
def test_a_failed_or_malformed_read_is_asked_again(
    sources: dict[str, str], kept: Any, kind: str, answer: dict[str, Any] | None
) -> None:
    github = GitHub(sources)
    github.breaks(kind, answer)
    assert ci_only_sources.eligible("o/r", SHA, github) == set()
    github.breaks("", None)
    assert "ci/check.py" in ci_only_sources.eligible("o/r", SHA, github)


@pytest.mark.feature("landed-fix-sources-read-once")
@pytest.mark.parametrize("truncated", [True, False])
def test_a_commit_found_not_eligible_stays_so_without_another_read(
    sources: dict[str, str], kept: Any, truncated: bool
) -> None:
    if not truncated:
        sources.pop("packaging/proof.sh")
    github = GitHub(sources, truncated)
    assert ci_only_sources.eligible("o/r", SHA, github) == set()
    asked = len(github.asked)
    assert ci_only_sources.eligible("o/r", SHA, github) == set()
    assert len(github.asked) == asked


@pytest.mark.feature("landed-fix-sources-read-once")
@pytest.mark.parametrize(("repo", "sha", "judge"), [("o/r", OLD, ""), ("o/other", SHA, ""), ("o/r", SHA, "later")])
def test_no_commit_is_judged_by_the_answer_of_another(
    sources: dict[str, str], kept: Any, monkeypatch: pytest.MonkeyPatch, repo: str, sha: str, judge: str
) -> None:
    assert "ci/check.py" in ci_only_sources.eligible("o/r", SHA, repository(sources))
    if judge:
        monkeypatch.setattr(ci_only_sources, "JUDGE", judge)
    sources["runtime.py"] = "from ci import check\n"
    assert "ci/check.py" not in ci_only_sources.eligible(repo, sha, repository(sources))


@pytest.mark.feature("landed-fix-sources-read-once")
@pytest.mark.parametrize("broken", ["get", "set"])
def test_a_store_that_fails_changes_no_answer(
    sources: dict[str, str], kept: Any, monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    def refuse(*args: Any, **options: Any) -> None:
        raise StoreError("not permitted")

    monkeypatch.setattr(kept, broken, refuse)
    assert "ci/check.py" in ci_only_sources.eligible("o/r", SHA, repository(sources))


@pytest.mark.feature("landed-fix-sources-read-once")
def test_a_kept_answer_expires(sources: dict[str, str], kept: Any) -> None:
    ci_only_sources.eligible("o/r", SHA, repository(sources))
    (key,) = kept.scan_iter(f"{store.PREFIX}:ci-only-sources:*")
    assert 0 < kept.ttl(key) <= ci_only_sources.KEPT_S
