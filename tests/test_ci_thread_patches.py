from importlib import import_module
from pathlib import Path

import pytest


@pytest.mark.feature("shared-thread-patches-baseline")
@pytest.mark.parametrize(
    "found,baseline,previous,expected",
    [
        ({"old"}, {"old"}, {"old"}, []),
        (set(), set(), {"old"}, []),
        ({"new"}, {"old"}, {"old"}, ["new", "stale"]),
        ({"old", "new"}, {"old", "new"}, {"old"}, ["grew"]),
        (set(), {"old"}, {"old"}, ["stale"]),
    ],
)
def test_shared_thread_baseline_only_shrinks(
    found: set[str], baseline: set[str], previous: set[str], expected: list[str]
) -> None:
    check = import_module("scripts.ci_thread_patches").check

    problems = check(found, baseline, previous)
    assert len(problems) == len(expected)
    for word in expected:
        assert any(word in problem for problem in problems)


@pytest.mark.feature("shared-thread-patches-baseline")
def test_finding_identity_keeps_the_exact_site_but_ignores_line_shifts(tmp_path: Path) -> None:
    sites = import_module("scripts.ci_thread_patches").sites

    source = tmp_path / "tests/test_fixture.py"
    source.parent.mkdir()
    body = 'def test_shared(mp, module):\n    mp.setattr(module.threading, "Thread", factory)\n'
    source.write_text(body)
    report = {"results": [{"path": "tests/test_fixture.py", "start": {"line": 2}, "end": {"line": 2}}]}
    original = sites(tmp_path, report)
    source.write_text("\n" + body)
    report["results"][0]["start"]["line"] = 3
    report["results"][0]["end"]["line"] = 3
    assert sites(tmp_path, report) == original
    source.write_text("\n" + body.replace("factory", "other"))
    assert sites(tmp_path, report) != original


@pytest.mark.feature("shared-thread-patches-baseline")
@pytest.mark.parametrize(
    "report", [{"results": [], "errors": [{"message": "timeout"}]}, {"results": [], "paths": {"scanned": []}}]
)
def test_shared_thread_scan_refuses_errors_and_an_empty_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, report: dict[str, object]
) -> None:
    import json
    import subprocess

    module = import_module("scripts.ci_thread_patches")

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        assert command[-1] == "tests"
        assert kwargs["check"] is True
        return subprocess.CompletedProcess(["semgrep"], 0, stdout=json.dumps(report))

    monkeypatch.setattr(module.subprocess, "run", run)
    with pytest.raises(ValueError, match="did not complete"):
        module.scan(tmp_path, "rule.yml")
