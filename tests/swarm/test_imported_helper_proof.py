import base64
import json
from typing import Any
from urllib.parse import unquote

import pytest

from scripts.swarm import merge_queue
from tests.swarm.test_tests_only_proof import SHA, close, proof

__all__ = ["proof"]


@pytest.fixture
def sources(proof: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    kept: dict[str, str] = {}
    download = merge_queue.GitHubSourceControl.download

    def fetch(self: Any, path: str, *, deadline: Any) -> bytes:
        if "/contents/" in path:
            name, _, ref = path.split("/contents/", 1)[1].partition("?ref=")
            assert ref == SHA
            text = kept[unquote(name)]
            return json.dumps({"content": base64.b64encode(text.encode()).decode()}).encode()
        return download(self, path, deadline=deadline)

    monkeypatch.setattr(merge_queue.GitHubSourceControl, "download", fetch)
    return kept


@pytest.mark.feature("tests-only-imported-helper-proof")
@pytest.mark.parametrize("name", ["no_store", "test_support"])
@pytest.mark.parametrize(
    "statement",
    [
        "from tests.swarm.{name} import helper",
        "import tests.swarm.{name}",
        "from .{name} import helper",
        "from . import {name}",
    ],
)
def test_a_changed_helper_closes_when_an_importing_test_passed(
    proof: dict[str, Any], sources: dict[str, str], name: str, statement: str
) -> None:
    helper = f"tests/swarm/{name}.py"
    proof["files"] = [{"filename": helper}]
    sources[helper] = "def helper():\n    return None\n"
    sources["tests/swarm/test_example.py"] = statement.format(name=name) + "\ndef test_one():\n    pass\n"
    assert close() == ""


@pytest.mark.feature("tests-only-imported-helper-proof")
@pytest.mark.parametrize(
    "definition",
    [
        "def test_own():\n    pass\n",
        "async def test_own():\n    pass\n",
        "class TestOwn:\n    def test_own(self):\n        pass\n",
    ],
)
def test_a_module_holding_tests_still_needs_its_own_run(
    proof: dict[str, Any], sources: dict[str, str], definition: str
) -> None:
    helper = "tests/swarm/no_store.py"
    proof["files"] = [{"filename": helper}]
    proof["manifest"] = (
        "manifest",
        {"units": [helper], "tests": {"tests/swarm/test_example.py::test_one": {"units": [0]}}},
    )
    sources[helper] = definition
    sources["tests/swarm/test_example.py"] = "from .no_store import helper\n"
    assert helper in close()


@pytest.mark.feature("tests-only-imported-helper-proof")
@pytest.mark.parametrize("failure", ["unrelated", "skipped", "unselected", "syntax", "missing"])
def test_a_helper_needs_readable_source_and_a_selected_passing_importer(
    proof: dict[str, Any], sources: dict[str, str], failure: str
) -> None:
    helper = "tests/swarm/no_store.py"
    proof["files"] = [{"filename": helper}]
    sources[helper] = "def helper():\n    pass\n"
    sources["tests/swarm/test_example.py"] = "from .no_store import helper\n"
    if failure == "unrelated":
        sources["tests/swarm/test_example.py"] = "from .no_store_other import helper\n"
    elif failure == "skipped":
        proof["log"] = proof["log"].replace("PASSED", "SKIPPED")
    elif failure == "unselected":
        proof["record"]["paths"] = ["tests/swarm/test_other.py"]
    elif failure == "syntax":
        sources[helper] = "def broken("
    else:
        sources.pop(helper)
    assert helper in close()
