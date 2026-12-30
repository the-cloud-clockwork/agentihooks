from collections.abc import Callable
from typing import Any
from unittest.mock import patch

import pytest

from scripts.feature_checks import tests_only_close
from scripts.storage.errors import StoreError
from scripts.swarm import ci_only_sources, fresh_proof, merge_queue, store, tests_only_proof
from tests.store_double import StoreDouble
from tests.swarm.test_tests_only_proof import OLD, SHA, close, proof

_fixture = proof
SCRIPTS = ("packaging/proof.sh", "ci/check.py", "ci/helper.py", "runtime.py")


@pytest.fixture
def sources() -> dict[str, str]:
    return {
        "pyproject.toml": '[project.scripts]\napp = "runtime:main"\n',
        "runtime.py": "def main():\n    return None\n",
        ".github/workflows/check.yml": "on: push\njobs:\n  check:\n    steps:\n      - run: bash packaging/proof.sh\n",
        "packaging/proof.sh": "python -m ci.check\n",
        "ci/__init__.py": "",
        "ci/check.py": "from ci import helper\n",
        "ci/helper.py": "value = 1\n",
    }


def repository(sources: dict[str, str], truncated: bool = False) -> Callable[[str], Any]:
    tree = [{"path": path, "type": "blob", "sha": path} for path in sources]

    def read(path: str) -> Any:
        if "/git/trees/" in path:
            return {"tree": tree, "truncated": truncated}
        raise AssertionError(path)

    return read


def packed(sources: dict[str, str]) -> Callable[..., bytes]:
    def download(reader: Any, path: str, *, deadline: Any) -> bytes:
        return tests_only_close.archive(sources)

    return download


def placed(repo: str, sha: str, read: Callable[[str], Any], *scripts: str) -> bool:
    """Whether the judge places these sources, not when it holds one or a read failed."""
    try:
        found = ci_only_sources.place(repo, sha, set(scripts), read)
    except tests_only_proof.UNREADABLE:
        return False
    return not isinstance(found, ci_only_sources.Held)


def eligible(sources: dict[str, str], truncated: bool = False) -> set[str]:
    with (
        patch.object(merge_queue.GitHubSourceControl, "download", packed(sources)),
        patch.object(store, "shared_client", return_value=None),
    ):
        read = repository(sources, truncated)
        return {path for path in (*SCRIPTS, *sources) if placed("o/r", SHA, read, path)}


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
def test_workflow_commands_and_packaging_determine_ci_only_sources(sources: dict[str, str]) -> None:
    assert eligible(sources) >= {"packaging/proof.sh", "ci/check.py", "ci/helper.py"}
    assert not {"runtime.py", ".github/workflows/check.yml"} & eligible(sources)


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
    sources["runtime.py"] = runtime
    assert not {"ci/check.py", "ci/helper.py"} & eligible(sources)


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
def test_packaged_console_entrypoints_keep_the_session_requirement(sources: dict[str, str]) -> None:
    sources["pyproject.toml"] = '[project.scripts]\napp = "ci.check:main"\n'
    assert "ci/check.py" not in eligible(sources)


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
def test_service_startup_keeps_the_session_requirement(sources: dict[str, str]) -> None:
    sources["Dockerfile"] = 'CMD ["bash", "packaging/proof.sh"]\n'
    assert not eligible(sources)


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
@pytest.mark.parametrize(
    "runtime",
    [
        "import importlib\ndef main(target):\n    return importlib.import_module(f'ci.{target}')\n",
        "import importlib\nloader = getattr(importlib, 'import_' + 'module')\nfound = loader('ci.' + 'check')\n",
        "from pathlib import Path\nfound = [path.read_text() for path in Path('ci').glob('*.py')]\n",
    ],
)
def test_unresolved_dynamic_imports_keep_the_session_requirement(sources: dict[str, str], runtime: str) -> None:
    sources["runtime.py"] = runtime
    assert not {"ci/check.py", "ci/helper.py"} & eligible(sources)


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
@pytest.mark.parametrize("missing", [".github/workflows/check.yml", "packaging/proof.sh"])
def test_incomplete_packaging_evidence_keeps_the_session_requirement(sources: dict[str, str], missing: str) -> None:
    sources.pop(missing)
    assert not eligible(sources)


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
def test_a_truncated_source_tree_keeps_the_session_requirement(sources: dict[str, str]) -> None:
    assert not eligible(sources, truncated=True)


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
@pytest.mark.parametrize("executed", [True, False])
def test_a_ci_source_fix_requires_execution_of_its_recorded_consumers(
    sources: dict[str, str], proof: dict[str, Any], monkeypatch: pytest.MonkeyPatch, executed: bool
) -> None:
    read, source = fresh_proof._read, repository(sources)
    report = merge_queue.GitHubSourceControl.download

    def github(path: str) -> Any:
        return source(path) if "/git/" in path else read(path)

    def download(reader: Any, path: str, *, deadline: Any) -> bytes:
        return tests_only_close.archive(sources) if "/tarball/" in path else report(reader, path, deadline=deadline)

    monkeypatch.setattr(fresh_proof, "_read", github)
    monkeypatch.setattr(merge_queue.GitHubSourceControl, "download", download)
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

    def __init__(self, sources: dict[str, str], monkeypatch: pytest.MonkeyPatch, truncated: bool = False) -> None:
        self.source, self.archive = repository(sources, truncated), packed(sources)
        self.asked: list[str] = []
        self.kind = ""
        self.answer: Any = None

        def download(reader: Any, path: str, *, deadline: Any) -> bytes:
            return self.reply(path, lambda: self.archive(reader, path, deadline=deadline))

        monkeypatch.setattr(merge_queue.GitHubSourceControl, "download", download)

    def breaks(self, kind: str, answer: Any) -> None:
        self.kind, self.answer = kind, answer

    def reply(self, path: str, whole: Callable[[], Any]) -> Any:
        self.asked.append(path)
        if not self.kind or self.kind not in path:
            return whole()
        if self.answer is None:
            raise store.SwarmError("GitHub API: timed out")
        return self.answer

    def __call__(self, path: str) -> Any:
        return self.reply(path, lambda: self.source(path))


@pytest.fixture
def kept(monkeypatch: pytest.MonkeyPatch) -> StoreDouble:
    client = StoreDouble()

    def shared() -> StoreDouble:
        return client

    monkeypatch.setattr(store, "shared_client", shared)
    return client


@pytest.mark.feature("landed-fix-sources-read-once")
def test_two_passes_over_one_landed_fix_read_its_sources_once(
    sources: dict[str, str], proof: dict[str, Any], kept: StoreDouble, monkeypatch: pytest.MonkeyPatch
) -> None:
    read, report = fresh_proof._read, merge_queue.GitHubSourceControl.download
    github = GitHub(sources, monkeypatch)
    archive = merge_queue.GitHubSourceControl.download

    def reads(path: str) -> Any:
        return github(path) if "/git/" in path else read(path)

    def download(reader: Any, path: str, *, deadline: Any) -> bytes:
        return (archive if "/tarball/" in path else report)(reader, path, deadline=deadline)

    monkeypatch.setattr(fresh_proof, "_read", reads)
    monkeypatch.setattr(merge_queue.GitHubSourceControl, "download", download)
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
        ("/tarball/", None),
        ("/tarball/", b""),
        ("/tarball/", b"no archive"),
        ("/tarball/", tests_only_close.archive({"runtime.py": "x" * 5000})[:60]),
        ("/tarball/", tests_only_close.archive({"runtime.py": ""})),
    ],
    ids=[
        "tree-unavailable",
        "tree-empty",
        "tree-malformed",
        "archive-unavailable",
        "archive-empty",
        "archive-invalid",
        "archive-truncated",
        "archive-empty-source",
    ],
)
def test_a_failed_or_malformed_read_is_asked_again(
    sources: dict[str, str], kept: StoreDouble, monkeypatch: pytest.MonkeyPatch, kind: str, answer: Any
) -> None:
    github = GitHub(sources, monkeypatch)
    github.breaks(kind, answer)
    assert not placed("o/r", SHA, github, "ci/check.py")
    github.breaks("", None)
    assert placed("o/r", SHA, github, "ci/check.py")


@pytest.mark.feature("landed-fix-sources-read-once")
@pytest.mark.parametrize("truncated", [True, False])
def test_a_commit_found_not_eligible_stays_so_without_another_read(
    sources: dict[str, str], kept: StoreDouble, monkeypatch: pytest.MonkeyPatch, truncated: bool
) -> None:
    if not truncated:
        sources.pop("packaging/proof.sh")
    github = GitHub(sources, monkeypatch, truncated)
    assert not placed("o/r", SHA, github, "ci/check.py")
    asked = len(github.asked)
    assert not placed("o/r", SHA, github, "ci/check.py")
    assert len(github.asked) == asked


@pytest.mark.feature("landed-fix-sources-read-once")
@pytest.mark.parametrize(("repo", "sha", "judge"), [("o/r", OLD, ""), ("o/other", SHA, ""), ("o/r", SHA, "later")])
def test_no_commit_is_judged_by_the_answer_of_another(
    sources: dict[str, str], kept: StoreDouble, monkeypatch: pytest.MonkeyPatch, repo: str, sha: str, judge: str
) -> None:
    assert placed("o/r", SHA, GitHub(sources, monkeypatch), "ci/check.py")
    if judge:
        monkeypatch.setattr(ci_only_sources, "JUDGE", judge)
    sources["runtime.py"] = "from ci import check\n"
    assert not placed(repo, sha, GitHub(sources, monkeypatch), "ci/check.py")


@pytest.mark.feature("landed-fix-sources-read-once")
def test_no_script_is_judged_by_the_answer_for_another(
    sources: dict[str, str], kept: StoreDouble, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = GitHub(sources, monkeypatch)
    assert placed("o/r", SHA, github, "ci/check.py")
    assert not placed("o/r", SHA, github, "runtime.py")
    assert not placed("o/r", SHA, github, "ci/check.py", "runtime.py")


@pytest.mark.feature("landed-fix-sources-read-once")
@pytest.mark.parametrize("broken", ["get", "set"])
def test_a_store_that_fails_changes_no_answer(
    sources: dict[str, str], kept: StoreDouble, monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    def refuse(*args: Any, **options: Any) -> None:
        raise StoreError("not permitted")

    monkeypatch.setattr(kept, broken, refuse)
    assert placed("o/r", SHA, GitHub(sources, monkeypatch), "ci/check.py")


@pytest.mark.feature("landed-fix-sources-read-once")
def test_a_kept_answer_expires(sources: dict[str, str], kept: StoreDouble, monkeypatch: pytest.MonkeyPatch) -> None:
    placed("o/r", SHA, GitHub(sources, monkeypatch), "ci/check.py")
    (key,) = kept.scan_iter(f"{store.PREFIX}:ci-only-sources:*")
    assert 0 < kept.ttl(key) <= ci_only_sources.KEPT_S
