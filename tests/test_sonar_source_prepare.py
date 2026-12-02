import runpy
import socket
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest
import yaml
from coverage import Coverage, CoverageData
from coverage.exceptions import NotPython
from coverage.parser import PythonParser

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.unit


def _module(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.syspath_prepend(str(ROOT / ".github/coverage"))
    return runpy.run_path(str(ROOT / ".github/coverage/prepared_xml.py"))


def _sources(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "hooks").mkdir()
    (tmp_path / "scripts").mkdir()
    (tmp_path / "hooks/pick.py").write_text("def pick(flag):\n    if flag:\n        return 1\n    return 2\n")
    (tmp_path / "scripts/uncovered.py").write_text("value = (\n    1 + 2\n)\n")
    config = tmp_path / "coverage.ini"
    config.write_text((ROOT / ".github/coverage/coverage.ini").read_text())
    return config


def _data() -> None:
    data = CoverageData()
    data.add_arcs({"hooks/pick.py": [(-1, 1), (1, -1), (-1, 2), (2, 3), (3, -1)]})
    data.touch_files(["scripts/uncovered.py"])
    data.write()


@pytest.mark.feature("sonar-coverage-source-preparation")
def test_sources_are_parsed_before_any_coverage_database_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _sources(tmp_path, monkeypatch)
    prepared = _module(monkeypatch)["prepare"](str(config))
    assert set(prepared) == {str(tmp_path / "hooks/pick.py"), str(tmp_path / "scripts/uncovered.py")}
    assert all(parser.statements for parser in prepared.values())
    assert all(parser._all_arcs is not None for parser in prepared.values())
    assert not (tmp_path / ".coverage").exists()


@pytest.mark.feature("sonar-coverage-source-preparation")
def test_retained_parsers_preserve_exact_xml_without_parsing_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _sources(tmp_path, monkeypatch)
    module = _module(monkeypatch)
    prepared = module["prepare"](str(config))
    _data()
    monkeypatch.setattr("coverage.xmlreport.time.time", lambda: 1700000000)
    ordinary = Coverage(config_file=str(config))
    ordinary.load()
    ordinary.xml_report(outfile="ordinary.xml")

    def forbidden_parse(self: PythonParser) -> None:
        raise AssertionError("The prepared source was parsed again")

    monkeypatch.setattr(PythonParser, "parse_source", forbidden_parse)
    retained = module["PreparedCoverage"](str(config), prepared)
    retained.load()
    retained.xml_report(outfile="retained.xml")
    assert (tmp_path / "retained.xml").read_bytes() == (tmp_path / "ordinary.xml").read_bytes()


@pytest.mark.feature("sonar-coverage-source-preparation")
def test_a_source_parse_error_is_reported_before_coverage_arrives(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _sources(tmp_path, monkeypatch)
    (tmp_path / "hooks/pick.py").write_text("if :\n")
    with pytest.raises(NotPython):
        _module(monkeypatch)["prepare"](str(config))
    assert not (tmp_path / ".coverage").exists()


@pytest.mark.feature("sonar-coverage-source-preparation")
def test_preparation_runs_only_on_pull_requests_before_coverage_is_collected() -> None:
    steps = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]["sonar"]["steps"]
    names = [step.get("name") for step in steps]
    prepare = next(step for step in steps if step.get("id") == "source-parse")
    assert "github.event_name == 'pull_request'" in prepare["if"]
    assert "steps.source.outputs.test_only != 'true'" in prepare["if"]
    assert names.index(prepare["name"]) < names.index("Carry the pull request runs' coverage of the reused tests")
    assert names.index(prepare["name"]) < names.index("Take each shard's coverage as it lands")
    stop = next(step for step in steps if step.get("name") == "Stop the source parser")
    assert "always()" in stop["if"]
    merge = next(step for step in steps if step.get("id") == "merge")
    assert "steps.source-parse.outputs.socket" in merge["env"]["SOURCE_PARSE_SOCKET"]


@pytest.mark.feature("sonar-coverage-source-preparation")
@pytest.mark.parametrize("stop_before_inputs", [False, True])
def test_the_parser_waits_for_coverage_and_returns_the_worker_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stop_before_inputs: bool
) -> None:
    config = _sources(tmp_path, monkeypatch)
    socket = tmp_path / "s"
    script = str(ROOT / ".github/coverage/prepared_xml.py")
    process = subprocess.Popen(
        [sys.executable, script, str(config), "2", "coverage.xml", str(socket)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert process.stdout is not None
        assert process.stdout.readline().strip() == "Prepared 2 Python sources"
        assert not (tmp_path / ".coverage").exists()
        if stop_before_inputs:
            process.terminate()
            assert process.wait(timeout=10) != 0
            assert not socket.exists()
        else:
            _data()
            result = subprocess.run([sys.executable, script, "--finish", str(socket)], capture_output=True, text=True)
            assert result.returncode == 0, result.stdout + result.stderr
            assert process.wait(timeout=10) == 0
            assert (tmp_path / "coverage.xml").is_file()
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=10)


@pytest.mark.feature("sonar-coverage-source-preparation")
def test_a_failed_prepared_worker_fails_the_report(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = _sources(tmp_path, monkeypatch)
    module = _module(monkeypatch)
    prepared = module["prepare"](str(config))
    _data()
    (tmp_path / "hooks/pick.py").unlink()
    prepared.pop(str(tmp_path / "hooks/pick.py"))
    assert module["report"](str(config), 2, tmp_path / "failed.xml", prepared) != 0
    assert not (tmp_path / "failed.xml").exists()


@pytest.mark.feature("sonar-coverage-source-preparation")
def test_a_parser_that_returns_no_status_fails_the_finish(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    address = tmp_path / "s"
    module = _module(monkeypatch)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        listener.bind(str(address))
        listener.listen(1)

        def disconnect() -> None:
            connection, _ = listener.accept()
            connection.close()

        thread = threading.Thread(target=disconnect)
        thread.start()
        try:
            with pytest.raises(RuntimeError, match="status"):
                module["finish"](address)
        finally:
            thread.join(timeout=10)
        assert not thread.is_alive()
