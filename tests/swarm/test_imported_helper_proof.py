import base64
import re
import subprocess
import tarfile
from typing import Any

import pytest

from scripts.feature_checks.tests_only_close import archive
from scripts.swarm import fresh_proof, merge_queue
from tests.swarm.test_tests_only_proof import SHA, close, proof

__all__ = ["proof"]


@pytest.fixture
def sources(proof: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    kept: dict[str, str] = {}
    proof["source_requests"] = []
    download = merge_queue.GitHubSourceControl.download

    def fetch(self: Any, path: str, *, deadline: Any) -> bytes:
        if "/tarball/" in path:
            assert path.endswith(f"/tarball/{SHA}")
            proof["source_requests"].append(path)
            return archive(kept)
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
@pytest.mark.parametrize("changed_consumer", [False, True])
def test_a_passing_importer_proves_a_helper_but_not_a_changed_skipped_test(
    proof: dict[str, Any], sources: dict[str, str], changed_consumer: bool
) -> None:
    helper = "tests/swarm/no_store.py"
    consumer = "tests/swarm/test_example.py"
    proof["files"] = [{"filename": helper}, *([{"filename": consumer}] if changed_consumer else [])]
    proof["manifest"] = ("manifest", {"units": [helper], "tests": {f"{consumer}::test_one": {"units": [0]}}})
    proof["record"].update(paths=["tests/swarm"], counts={"passed": 1, "skipped": 1})
    proof["log"] = f"SKIPPED {consumer}::test_one\nPASSED tests/swarm/test_other.py::test_one\n"
    sources[helper] = "def helper():\n    pass\n"
    sources[consumer] = "def test_one():\n    pass\n"
    sources["tests/swarm/test_other.py"] = "from .no_store import helper\ndef test_one():\n    pass\n"
    result = close()
    assert consumer in result if changed_consumer else result == ""


@pytest.mark.feature("tests-only-imported-helper-proof")
def test_a_broad_green_run_reads_source_once_to_find_a_late_importer(
    proof: dict[str, Any], sources: dict[str, str]
) -> None:
    helper = "tests/swarm/no_store.py"
    proof["files"] = [{"filename": helper}]
    sources[helper] = "def helper():\n    pass\n"
    for index in range(256):
        sources[f"tests/swarm/test_a{index:03}.py"] = "def test_one():\n    pass\n"
    sources["tests/swarm/test_z.py"] = "from .no_store import helper\ndef test_one():\n    pass\n"
    consumers = sorted(set(sources) - {helper})
    proof["record"].update(paths=["tests/swarm"], items=len(consumers), counts={"passed": len(consumers)})
    proof["log"] = "\n".join(f"PASSED {path}::test_one" for path in consumers)
    assert close() == ""
    assert proof["source_requests"] == [f"repos/o/r/tarball/{SHA}"]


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
@pytest.mark.parametrize("recorded", [False, True])
def test_a_helper_needs_readable_source_and_a_selected_passing_importer(
    proof: dict[str, Any], sources: dict[str, str], failure: str, recorded: bool
) -> None:
    helper = "tests/swarm/no_store.py"
    proof["files"] = [{"filename": helper}]
    sources[helper] = "def helper():\n    pass\n"
    sources["tests/swarm/test_example.py"] = "from .no_store import helper\n"
    if recorded:
        proof["manifest"] = (
            "manifest",
            {"units": [helper], "tests": {"tests/swarm/test_example.py::test_one": {"units": [0]}}},
        )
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


@pytest.mark.feature("close-names-unread-proof")
@pytest.mark.parametrize(
    ("error", "said"),
    [
        (subprocess.TimeoutExpired("gh", 30), "time was up"),
        (
            subprocess.CalledProcessError(1, "gh", stderr=b"gh: https://codeload.example/x?token=made-up (HTTP 502)"),
            "GitHub answered 502",
        ),
        (
            subprocess.CalledProcessError(1, "gh", output="HTTP/2.0 403 Forbidden\r\nAuthorization: token made-up\r\n"),
            "GitHub answered 403",
        ),
        (subprocess.CalledProcessError(4, "gh", stderr=b"token made-up"), "ended with code 4"),
        (tarfile.ReadError("token made-up"), "ReadError"),
    ],
)
def test_the_refusal_and_the_log_name_an_unread_source_archive(
    proof: dict[str, Any],
    sources: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
    said: str,
) -> None:
    helper = "tests/swarm/no_store.py"
    proof["files"] = [{"filename": helper}]
    sources[helper] = "def helper():\n    pass\n"
    sources["tests/swarm/test_example.py"] = "from .no_store import helper\ndef test_one():\n    pass\n"
    assert close() == ""
    assert "scripts.swarm.tests_only_proof" not in {record.name for record in caplog.records}
    download = merge_queue.GitHubSourceControl.download

    def fetch(self: Any, path: str, *, deadline: Any) -> bytes:
        if "/tarball/" in path:
            raise error
        return download(self, path, deadline=deadline)

    monkeypatch.setattr(merge_queue.GitHubSourceControl, "download", fetch)
    refusal = close()
    assert f"needs a green dev run that executed {helper} before it closes" in refusal
    assert "run 7" in refusal and "source archive was not read" in refusal and said in refusal
    lines = [record.getMessage() for record in caplog.records if record.name == "scripts.swarm.tests_only_proof"]
    assert len(lines) == 1
    assert re.fullmatch(rf"{re.escape(refusal)} \(\d+ seconds\)", lines[0])
    assert "made-up" not in refusal


@pytest.mark.feature("close-search-goes-on")
@pytest.mark.parametrize("archived", [True, False])
def test_a_helper_read_by_itself_still_needs_its_importer_from_the_archive(
    proof: dict[str, Any], sources: dict[str, str], monkeypatch: pytest.MonkeyPatch, archived: bool
) -> None:
    helper = "tests/swarm/no_store.py"
    proof["files"] = [{"filename": helper}]
    if archived:
        sources["tests/swarm/test_example.py"] = "from .no_store import helper\ndef test_one():\n    pass\n"
    read, download = fresh_proof._read, merge_queue.GitHubSourceControl.download
    asked: list[str] = []

    def answer(path: str) -> Any:
        if f"/contents/{helper}?ref={SHA}" in path:
            asked.append(path)
            return {"content": base64.b64encode(b"def helper():\n    pass\n").decode()}
        return read(path)

    def fetch(self: Any, path: str, *, deadline: Any) -> bytes:
        if "/tarball/" in path and not archived:
            raise subprocess.TimeoutExpired("gh", 30)
        return download(self, path, deadline=deadline)

    monkeypatch.setattr(fresh_proof, "_read", answer)
    monkeypatch.setattr(merge_queue.GitHubSourceControl, "download", fetch)
    refusal = close()
    assert asked
    if archived:
        assert refusal == ""
    else:
        assert f"executed {helper} before" in refusal and "source archive was not read, time was up" in refusal
