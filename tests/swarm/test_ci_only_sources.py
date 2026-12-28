import base64
import hashlib
from collections.abc import Callable
from typing import Any

import pytest

from scripts.swarm import fresh_proof
from tests.swarm.test_tests_only_proof import SHA, close, proof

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
