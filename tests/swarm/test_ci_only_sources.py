from collections.abc import Callable
from typing import Any
from unittest.mock import patch

import pytest

from scripts.feature_checks import tests_only_close
from scripts.swarm import ci_only_sources, fresh_proof, github_reads, merge_queue
from tests.swarm.test_tests_only_proof import SHA, close, proof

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


def eligible(sources: dict[str, str], truncated: bool = False) -> set[str]:
    def download(reader: Any, path: str, *, deadline: Any) -> bytes:
        return tests_only_close.archive(sources)

    def fetched(endpoint: str, fetch: Callable[[], str]) -> str:
        return fetch()

    def placed(path: str) -> bool:
        found = ci_only_sources.place("o/r", SHA, {path}, repository(sources, truncated))
        return not isinstance(found, ci_only_sources.Held)

    with (
        patch.object(merge_queue.GitHubSourceControl, "download", download),
        patch.object(github_reads, "job_log", fetched),
    ):
        return {path for path in (*SCRIPTS, *sources) if placed(path)}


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
