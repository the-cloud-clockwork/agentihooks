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


@pytest.mark.feature("shared-thread-patches-baseline")
@pytest.mark.parametrize(
    "found,baseline,previous,expected",
    [
        ({"kept"}, {"kept": "reason"}, {"kept": "reason"}, ""),
        ({"new"}, {"kept": "reason"}, {"kept": "reason"}, "new shared Thread patch"),
        ({"kept", "new"}, {"kept": "reason", "new": "reason"}, {"kept": "reason"}, "baseline grew"),
        (set(), {"kept": "reason"}, {"kept": "reason"}, "stale"),
        (set(), {}, {"kept": "reason"}, ""),
        ({"kept"}, {"kept": "reason"}, None, ""),
    ],
)
def test_cli_uses_the_protected_baseline_and_reports_every_site(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    found: set[str],
    baseline: dict[str, str],
    previous: dict[str, str] | None,
    expected: str,
) -> None:
    import json
    import subprocess
    import sys

    module = import_module("scripts.ci_thread_patches")
    subprocess.run(["git", "init", "-q", "-b", "dev", str(tmp_path)], check=True)
    path = tmp_path / module.BASELINE
    path.parent.mkdir(parents=True)
    (tmp_path / "fixture").write_text("base")
    if previous is not None:
        path.write_text(json.dumps(previous))
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    subprocess.run(
        ["git", "-c", "user.name=fixture", "-c", "user.email=fixture@example.com", "commit", "-qm", "base"],
        cwd=tmp_path,
        check=True,
    )
    path.write_text(json.dumps(baseline))
    report = tmp_path / "report.json"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "thread-patches",
            "--root",
            str(tmp_path),
            "--base",
            "HEAD",
            "--rule",
            "head",
            "--rule",
            "protected",
            "--report",
            str(report),
        ],
    )
    calls = []

    def scan(root: Path, rule: str) -> set[str]:
        assert root == tmp_path
        calls.append(rule)
        return found if rule == "head" else set()

    monkeypatch.setattr(module, "scan", scan)
    if expected:
        with pytest.raises(SystemExit, match=expected):
            module.main()
    else:
        module.main()
    assert calls == ["head", "protected"]
    assert set(json.loads(report.read_text())) == found


@pytest.mark.feature("shared-thread-patches-baseline")
@pytest.mark.parametrize("baseline", [[], {"kept": ""}, {"kept": " "}, {"kept": 3}])
def test_cli_refuses_unreviewed_baseline_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, baseline: object
) -> None:
    import json
    import sys

    module = import_module("scripts.ci_thread_patches")
    path = tmp_path / module.BASELINE
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(baseline))
    monkeypatch.setattr(sys, "argv", ["thread-patches", "--root", str(tmp_path)])
    monkeypatch.setattr(module, "scan", lambda root, rule: {"kept"})
    with pytest.raises(ValueError, match="requires a review reason"):
        module.main()
