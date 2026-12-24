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
@pytest.mark.parametrize(
    "statement",
    [
        'mp.setattr(threading, "Thread", factory)',
        'patch("threading.Thread", factory)',
        'patch.object(threading.Thread, "start", new=factory)',
    ],
)
def test_mock_patch_findings_use_the_existing_baseline(tmp_path: Path, statement: str) -> None:
    module = import_module("scripts.ci_thread_patches")
    source = tmp_path / "test_fixture.py"
    source.write_text(f"def test_replacement():\n    {statement}\n")
    report = {"results": [{"path": "test_fixture.py", "start": {"line": 2}, "end": {"line": 2}}]}
    found = module.sites(tmp_path, report)
    assert len(found) == 1
    assert next(iter(found)).startswith("test_fixture.py::test_replacement::")
    assert module.check(found, set(), set()) == [f"new shared Thread patch: {next(iter(found))}"]
    assert module.check(found, found, found) == []


@pytest.mark.feature("shared-thread-patches-baseline")
@pytest.mark.parametrize(
    "source,line,column,name",
    [
        ('@patch("threading.Thread")\ndef test_shared():\n    pass\n', 1, 2, ""),
        ('def test_shared():\n    with patch("threading.Thread"):\n        pass\n', 2, 10, "test_shared"),
        ('def test_shared():\n    with patch.object(threading.Thread, "start"):\n        pass\n', 2, 10, "test_shared"),
    ],
)
def test_mock_patch_headers_keep_exact_call_identities(
    tmp_path: Path, source: str, line: int, column: int, name: str
) -> None:
    import ast
    import hashlib

    module = import_module("scripts.ci_thread_patches")
    path = tmp_path / "test_fixture.py"
    path.write_text(source)
    call = next(node for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Call))
    normalized = ast.Module(body=[ast.Expr(value=call)], type_ignores=[])
    digest = hashlib.sha256(ast.dump(normalized).encode()).hexdigest()
    report = {"results": [{"path": path.name, "start": {"line": line, "col": column}, "end": {"line": line}}]}
    found = module.sites(tmp_path, report)
    assert found == {f"{path.name}::{name}::{digest}::0"}
    assert module.check(found, set(), set()) == [f"new shared Thread patch: {next(iter(found))}"]
    assert module.check(found, found, found) == []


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
@pytest.mark.parametrize("multiline", [False, True])
def test_finding_identity_tracks_nested_final_line_and_repeated_sites(tmp_path: Path, multiline: bool) -> None:
    sites = import_module("scripts.ci_thread_patches").sites
    source = tmp_path / "tests/test_fixture.py"
    source.parent.mkdir()
    prefix = "class Holder:\n    def outer(self):\n        def inner():\n            before = 1\n"
    patch = '            mp.setattr(module.threading, "Thread", factory)\n'
    if multiline:
        patch = '            mp.setattr(\n                module.threading, "Thread", factory\n            )\n'
    source.write_text(prefix + patch)
    result = {"path": str(source), "start": {"line": 5}, "end": {"line": 7 if multiline else 5}}
    original = sites(tmp_path, {"results": [result]})
    assert len(original) == 1
    key = next(iter(original))
    assert key.startswith("tests/test_fixture.py::Holder.outer.inner::")
    assert key.endswith("::0")
    source.write_text(prefix.replace("before = 1", "other = 2") + patch)
    assert sites(tmp_path, {"results": [result]}) == original
    assert sites(tmp_path, {"results": [result, result]}) == {key, key[:-1] + "1"}
    source.write_text('class Holder:\n    def outer(self): mp.setattr(module.threading, "Thread", factory)\n')
    inline = {"path": str(source), "start": {"line": 2}, "end": {"line": 2}}
    assert next(iter(sites(tmp_path, {"results": [inline]}))).startswith("tests/test_fixture.py::Holder.outer::")


@pytest.mark.feature("shared-thread-patches-baseline")
def test_successful_scan_reads_all_sites_with_the_guard_options(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json
    import subprocess

    module = import_module("scripts.ci_thread_patches")
    source = tmp_path / "tests/test_fixture.py"
    source.parent.mkdir()
    source.write_text('mp.setattr(module.threading, "Thread", factory)\n')
    report = {
        "results": [{"path": "tests/test_fixture.py", "start": {"line": 1}, "end": {"line": 1}}],
        "errors": [],
        "paths": {"scanned": ["tests/test_fixture.py"]},
    }

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        assert command == [
            "semgrep",
            "scan",
            "--json",
            "--strict",
            "--timeout",
            "30",
            "--metrics",
            "off",
            "--disable-version-check",
            "--x-ignore-semgrepignore-files",
            "--config",
            "rule.yml",
            "tests",
        ]
        assert kwargs["cwd"] == tmp_path
        assert kwargs["capture_output"] is True
        assert kwargs["check"] is True
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps(report))

    monkeypatch.setattr(module.subprocess, "run", run)
    assert module.scan(tmp_path, "rule.yml") == module.sites(tmp_path, report)


@pytest.mark.feature("shared-thread-patches-baseline")
@pytest.mark.parametrize(
    "report",
    [
        {"results": [], "errors": [{"message": "timeout"}], "paths": {"scanned": ["tests/test_fixture.py"]}},
        {"results": [], "paths": {"scanned": []}},
        {"results": []},
    ],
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
    with pytest.raises(ValueError, match="did not complete") as failure:
        module.scan(tmp_path, "rule.yml")
    if report.get("errors"):
        assert "timeout" in str(failure.value)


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


@pytest.mark.feature("shared-thread-patches-baseline")
@pytest.mark.parametrize("explicit_root", [True, False])
def test_cli_defaults_to_the_current_root_and_verifies_the_development_base(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], explicit_root: bool
) -> None:
    import json
    import subprocess
    import sys

    module = import_module("scripts.ci_thread_patches")
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "dev", str(root)], check=True)
    path = root / module.BASELINE
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"kept": "reviewed"}))
    subprocess.run(["git", "add", "."], cwd=root, check=True)
    subprocess.run(
        ["git", "-c", "user.name=fixture", "-c", "user.email=fixture@example.com", "commit", "-qm", "base"],
        cwd=root,
        check=True,
    )
    subprocess.run(["git", "update-ref", "refs/remotes/origin/dev", "HEAD"], cwd=root, check=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.chdir(outside if explicit_root else root)
    monkeypatch.setattr(sys, "argv", ["thread-patches", *(["--root", str(root)] if explicit_root else [])])

    def scan(selected: Path, rule: str) -> set[str]:
        assert selected == root
        assert rule == module.RULE
        return {"kept"}

    monkeypatch.setattr(module, "scan", scan)
    module.main()
    assert capsys.readouterr().out == "Shared Thread patches: 1, reviewed suppressions: 1, previous: 1\n"
    arguments = list(sys.argv)
    monkeypatch.setattr(sys, "argv", [*arguments, "--base", "HEAD..HEAD"])
    with pytest.raises(subprocess.CalledProcessError):
        module.main()
    monkeypatch.setattr(sys, "argv", arguments)
    subprocess.run(["git", "update-ref", "-d", "refs/remotes/origin/dev"], cwd=root, check=True)
    with pytest.raises(subprocess.CalledProcessError):
        module.main()
