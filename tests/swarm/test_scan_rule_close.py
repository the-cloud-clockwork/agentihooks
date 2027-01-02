from typing import Any

import pytest

from scripts.feature_checks import tests_only_close
from scripts.swarm import ci_only_sources, done_gate, fresh_proof, merge_queue, tests_only_proof
from tests.swarm.test_tests_only_proof import SHA, _read, close
from tests.swarm.test_tests_only_proof import proof as proof

RULE = ".semgrep-incidents/supervision-clock-replaced-process-wide.yml"
EXAMPLE = RULE.removesuffix(".yml") + ".py"
TESTS = (
    "tests/own_clock.py",
    "tests/test_ci_semgrep.py",
    "tests/test_own_clock.py",
    "tests/test_swarm_v2_deployed_capture.py",
    "tests/test_swarm_v2_deployed_runtime.py",
    "tests/test_swarm_v2_supervision.py",
    "tests/test_swarm_v2_supervision_processes.py",
    "tests/test_swarm_v2_supervision_runtime.py",
    "tests/test_swarm_v2_supervision_validation.py",
)
WORKFLOWS = (".github/workflows/proofs.yml", ".github/workflows/semgrep.yml")


@pytest.fixture
def supervision(proof: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    paths = [
        *WORKFLOWS,
        RULE,
        EXAMPLE,
        "changelog.d/engineer-323133-32189-2.md",
        "feature-map.d/5b86c24837f97f5a7244e2e4bdf32c73e587848af5ace363917bc51a1c4ff477.json",
        *TESTS,
    ]
    proof["files"] = [{"filename": path} for path in paths]
    proof["record"]["paths"] = list(TESTS[1:])
    proof["log"] = "\n".join(f"PASSED {path}::test_rule" for path in TESTS[1:])
    proof["manifest"] = (
        "record",
        {"units": [], "tests": {"tests/test_ci_semgrep.py::test_rule": {"units": [], "files": [RULE, EXAMPLE]}}},
    )
    proof["workflow_conclusion"] = "success"

    def placed(*args: Any, **kwargs: Any) -> ci_only_sources.Placed | ci_only_sources.Held:
        if args[2]:
            return ci_only_sources.Held(min(args[2]), tests_only_proof.SEEN)
        return {path: frozenset({ci_only_sources.Step(path, "rule gate", "judge")}) for path in WORKFLOWS}

    def read(path: str) -> Any:
        if "/jobs?" in path and "/attempts/" not in path:
            return {
                "jobs": [
                    {
                        "name": "rule gate",
                        "conclusion": "success",
                        "steps": [{"name": "judge", "conclusion": proof["workflow_conclusion"]}],
                    }
                ]
            }
        return _read(proof, path)

    original = merge_queue.GitHubSourceControl.download

    def download(reader: Any, path: str, *, deadline: Any) -> bytes:
        if "/tarball/" not in path:
            return original(reader, path, deadline=deadline)
        sources = {
            name: "CLOCK = 1\n" if name == TESTS[0] else "import tests.own_clock\ndef test_rule(): pass\n"
            for name in TESTS
        }
        sources.update(_scanner_sources(RULE, EXAMPLE, TESTS[1], "test_rule"))
        if proof.get("report_only"):
            sources[TESTS[1]] = "from pathlib import Path\ndef test_rule():\n    Path('report.json').read_text()\n"
        return tests_only_close.archive(sources)

    monkeypatch.setattr(ci_only_sources, "place", placed)
    monkeypatch.setattr(fresh_proof, "_read", read)
    monkeypatch.setattr(merge_queue.GitHubSourceControl, "download", download)
    return proof


def _scanner_sources(rule: str, fixture: str, test: str, case: str) -> dict[str, str]:
    return {
        rule: "rules:\n  - id: close-probe\n    languages: [python]\n    message: probe\n    severity: ERROR\n    pattern: bad()\n",
        fixture: "# ruleid: close-probe\nbad()\n# ok: close-probe\ngood()\n",
        test: f"import subprocess\ndef {case}():\n    subprocess.run({['semgrep', 'test', '--strict', rule]!r}, check=True)\n",
    }


@pytest.mark.feature("tests-only-scan-rules")
def test_supervision_landing_closes_on_executed_rule_consumers(supervision: dict[str, Any]) -> None:
    assert close() == ""


@pytest.mark.feature("tests-only-scan-rules")
def test_unjudged_rule_stays_open_with_its_name(supervision: dict[str, Any]) -> None:
    supervision["manifest"] = None
    result = close()
    assert result and RULE in result


@pytest.mark.feature("tests-only-scan-rules")
def test_rule_beside_hook_keeps_the_session_requirement(supervision: dict[str, Any]) -> None:
    supervision["files"].append({"filename": "hooks/context/scan_probe.py"})
    result = close()
    assert "hooks/context/scan_probe.py" in result and fresh_proof.NAMELESS in result


@pytest.mark.parametrize("folder", done_gate.RULES)
@pytest.mark.parametrize("instruction", ["AGENTS.md", "CLAUDE.md", "SKILL.md"])
@pytest.mark.feature("tests-only-scan-rules")
def test_scan_folders_keep_instruction_protection(folder: str, instruction: str) -> None:
    path = folder + instruction
    assert tests_only_proof._collect([{"filename": path}], SHA, tests_only_proof._Files()) == ci_only_sources.Held(
        path, tests_only_proof.SEEN
    )


@pytest.mark.parametrize("folder", done_gate.RULES)
@pytest.mark.feature("tests-only-scan-rules")
def test_rule_renamed_from_runtime_keeps_the_session_requirement(proof: dict[str, Any], folder: str) -> None:
    proof["files"] = [{"filename": folder + "rule.yml", "previous_filename": "hooks/probe.py", "status": "renamed"}]
    result = close()
    assert "hooks/probe.py" in result and fresh_proof.NAMELESS in result


@pytest.mark.parametrize("basename", ["own-rule", "test_rule"])
@pytest.mark.parametrize("ending", [".yml", ".py", ".json"])
@pytest.mark.parametrize("folder", done_gate.RULES)
@pytest.mark.feature("tests-only-scan-rules")
def test_each_scan_file_requires_executed_consumer(
    proof: dict[str, Any], folder: str, ending: str, basename: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = folder + basename + ending
    proof["files"].append({"filename": path})
    proof["manifest"] = (
        "record",
        {"units": [], "tests": {"tests/swarm/test_example.py::test_one": {"units": [], "files": [path]}}},
    )
    original = merge_queue.GitHubSourceControl.download

    def download(reader: Any, requested: str, *, deadline: Any) -> bytes:
        if "/tarball/" not in requested:
            return original(reader, requested, deadline=deadline)
        return tests_only_close.archive(
            _scanner_sources(
                folder + basename + ".yml", folder + basename + ".py", "tests/swarm/test_example.py", "test_one"
            )
        )

    monkeypatch.setattr(merge_queue.GitHubSourceControl, "download", download)
    if ending == ".json":
        assert path in close()
    else:
        assert close() == ""
        proof["log"] = ""
        assert path in close()


@pytest.mark.parametrize("field,value", [("workflow_conclusion", "skipped"), ("log", "")])
@pytest.mark.feature("tests-only-scan-rules")
def test_rules_keep_workflow_and_changed_test_obligations(supervision: dict[str, Any], field: str, value: str) -> None:
    supervision[field] = value
    assert close()


@pytest.mark.parametrize("comparison", ["behind", "diverged"])
@pytest.mark.feature("tests-only-scan-rules")
def test_rule_run_must_hold_landing(supervision: dict[str, Any], comparison: str) -> None:
    supervision["run"]["head_sha"] = "b" * 40
    supervision["comparison"] = comparison
    assert close()


@pytest.mark.feature("tests-only-scan-rules")
def test_registered_scan_close_check() -> None:
    from scripts.feature_checks import scan_rule_close

    assert scan_rule_close.closes()


@pytest.mark.feature("tests-only-scan-rules")
def test_only_the_named_rule_consumer_can_prove_the_rule(supervision: dict[str, Any]) -> None:
    supervision["log"] = supervision["log"].replace(
        "PASSED tests/test_ci_semgrep.py::test_rule", "PASSED tests/test_ci_semgrep.py::test_other"
    )
    assert RULE in close()


@pytest.mark.feature("tests-only-scan-rules")
@pytest.mark.parametrize("conclusion", ["success", "skipped", "failure"])
@pytest.mark.parametrize(
    "command", ["semgrep test --strict .semgrep-incidents", "semgrep test --strict .semgrep/features"]
)
def test_scan_own_rule_test_is_a_proof(
    proof: dict[str, Any], monkeypatch: pytest.MonkeyPatch, conclusion: str, command: str
) -> None:
    proof["files"] = [{"filename": RULE}, {"filename": EXAMPLE}]
    proof["run"]["path"] = ".github/workflows/semgrep.yml"
    original = fresh_proof._read

    def read(path: str) -> Any:
        if "/actions/workflows/" in path:
            return {"workflow_runs": [proof["run"]] if "/semgrep.yml/" in path else []}
        if "/jobs?" in path:
            return {
                "jobs": [
                    {
                        "id": 8,
                        "name": "own rules",
                        "conclusion": "success",
                        "steps": [{"name": "rule tests", "conclusion": conclusion}],
                    }
                ]
            }
        return original(path)

    def download(reader: Any, path: str, *, deadline: Any) -> bytes:
        assert "/tarball/" in path
        return tests_only_close.archive(
            {
                ".github/workflows/semgrep.yml": (
                    "on: push\njobs:\n  own:\n    name: own rules\n    steps:\n"
                    "      - name: rule tests\n        run: " + command + "\n"
                ),
                RULE: "rules:\n  - id: close-probe\n    languages: [python]\n    message: probe\n    severity: ERROR\n    pattern: bad()\n",
                EXAMPLE: "# ruleid: close-probe\nbad()\n# ok: close-probe\ngood()\n",
            }
        )

    monkeypatch.setattr(fresh_proof, "_read", read)
    monkeypatch.setattr(merge_queue.GitHubSourceControl, "download", download)
    result = close()
    if conclusion == "success" and command.endswith(".semgrep-incidents"):
        assert result == ""
    else:
        assert RULE in result and fresh_proof.NAMELESS not in result


@pytest.mark.feature("tests-only-scan-rules")
def test_reading_a_rule_report_without_running_the_scanner_is_refused(supervision: dict[str, Any]) -> None:
    supervision["report_only"] = True
    assert RULE in close()


@pytest.mark.feature("tests-only-scan-rules")
@pytest.mark.parametrize("workflow", ["proofs.yml", "test.yml"])
@pytest.mark.parametrize("verified", [True, False])
@pytest.mark.parametrize("checkout", [True, False])
@pytest.mark.parametrize("scanner", [True, False])
@pytest.mark.parametrize("conclusion", ["success", "failure"])
def test_the_current_copied_rule_test_requires_scanning(
    proof: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    scanner: bool,
    conclusion: str,
    workflow: str,
    verified: bool,
    checkout: bool,
) -> None:
    from pathlib import Path

    import yaml

    text = Path(".github/workflows/semgrep.yml").read_text()
    body = yaml.safe_load(text)
    step = next(
        entry
        for entry in body["jobs"]["feature-tests"]["steps"]
        if "semgrep test --json --strict rules" in str(entry.get("run") or "")
    )
    if not scanner:
        text = text.replace("semgrep test --json --strict rules", "cat rules")
    if not verified:
        text = text.replace("sys.exit(1 if problems else 0)", "sys.exit(0)")
    proof["files"] = [{"filename": RULE}, {"filename": EXAMPLE}]
    proof["run"].update(path=f".github/workflows/{workflow}", event="workflow_dispatch", conclusion=conclusion)
    checked = SHA if checkout else "b" * 40
    proof["log"] = f"[command]/usr/bin/git log -1 --format=%H\n{checked}\n"
    original_read = fresh_proof._read
    original_download = merge_queue.GitHubSourceControl.download

    def read(path: str) -> Any:
        if "/actions/workflows/" in path:
            return {"workflow_runs": [proof["run"]] if f"/{workflow}/" in path else []}
        if "/jobs?" in path:
            return {
                "jobs": [
                    {
                        "id": 8,
                        "name": "semgrep / feature-tests",
                        "conclusion": conclusion,
                        "steps": [{"name": step["name"], "conclusion": conclusion}],
                    }
                ]
            }
        return original_read(path)

    def download(reader: Any, path: str, *, deadline: Any) -> bytes:
        if "/tarball/" not in path:
            return original_download(reader, path, deadline=deadline)
        return tests_only_close.archive(
            {
                ".github/workflows/semgrep.yml": text,
                f".github/workflows/{workflow}": "on: workflow_dispatch\njobs:\n  semgrep:\n    uses: ./.github/workflows/semgrep.yml\n",
                RULE: "rules:\n  - id: close-probe\n    languages: [python]\n    message: probe\n    severity: ERROR\n    pattern: bad()\n",
                EXAMPLE: "# ruleid: close-probe\nbad()\n# ok: close-probe\ngood()\n",
            }
        )

    monkeypatch.setattr(fresh_proof, "_read", read)
    monkeypatch.setattr(merge_queue.GitHubSourceControl, "download", download)
    result = close()
    if scanner and verified and checkout and conclusion == "success":
        assert result == ""
    else:
        assert RULE in result


@pytest.mark.feature("tests-only-scan-rules")
def test_a_known_scan_proof_precedes_unrelated_pytest_discovery(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.tick.deadline import Deadline

    run = {"id": 8, "head_sha": SHA}

    def scans(*args: Any) -> Any:
        yield run

    def unrelated(*args: Any) -> Any:
        yield from ()
        raise AssertionError("unrelated pytest report discovery exhausted the close budget")

    monkeypatch.setattr(tests_only_proof, "_scan_runs", scans)
    monkeypatch.setattr(tests_only_proof, "_proof_runs", unrelated)
    monkeypatch.setattr(tests_only_proof, "_rules_unproved", lambda *args: (set(), ""))
    missing, _ = tests_only_proof._missing("o/r", SHA, {RULE}, lambda path: {}, Deadline.after(1, clock=lambda: 0.0))
    assert missing == set()


@pytest.mark.feature("tests-only-scan-rules")
@pytest.mark.parametrize("conclusion", ["success", "failure"])
@pytest.mark.parametrize("holds", [True, False])
def test_development_tests_run_is_found_before_unrelated_proofs(
    monkeypatch: pytest.MonkeyPatch, conclusion: str, holds: bool
) -> None:
    landing = "d739213a5cee18040e6551b95b4f0b20dde964bf"
    run = {
        "id": 53248735187,
        "path": ".github/workflows/test.yml",
        "head_sha": "88481d6519e09d50aff06d1519de9d3472f8bf23",
        "head_branch": "dev",
        "event": "workflow_dispatch",
        "status": "completed",
        "conclusion": conclusion,
        "run_attempt": 2,
    }
    reads: list[str] = []

    def read(endpoint: str) -> Any:
        reads.append(endpoint)
        if "/compare/" in endpoint:
            return {"status": "ahead" if holds else "behind"}
        if "/test.yml/runs?" in endpoint and "head_sha=" not in endpoint:
            return {"workflow_runs": [run]}
        if "/runs?" in endpoint:
            return {"workflow_runs": []}
        raise AssertionError(endpoint)

    found = list(tests_only_proof._scan_runs("o/r", landing, read))
    assert [entry["id"] for entry in found] == ([run["id"]] if holds and conclusion == "success" else [])
    if found:
        first = next(tests_only_proof._scan_runs("o/r", landing, read))
        assert first["_scan_workflow"] == run["path"]
