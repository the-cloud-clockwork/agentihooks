import hashlib
import json
import os
import re
import signal
import subprocess
import time
from pathlib import Path

import pytest

from scripts.ci_lab import rule_packs

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
WORKER = ROOT / ".github/scripts/semgrep-parallel.sh"
FAKE = r"""#!/usr/bin/env bash
set -u
if [[ "${FAKE_IGNORE_TERM:-0}" == 1 ]]; then trap '' TERM; fi
role=own
report=""
for arg in "$@"; do
  case "$arg" in
    --test) role=fixture ;;
    --baseline-commit) role=baseline ;;
    --json-output=*) report="${arg#--json-output=}" ;;
  esac
done
echo "$role pid=$$ pwd=$PWD args=$*" >> "$FAKE_DIR/calls"
if [[ "$role" == fixture ]]; then exit "${FAKE_FIXTURE_EXIT:-0}"; fi
touch "$FAKE_DIR/$role.started"
if [[ "${FAKE_BARRIER:-0}" == 1 ]]; then
  other=own
  [[ "$role" == own ]] && other=baseline
  for _ in $(seq 200); do [[ -e "$FAKE_DIR/$other.started" ]] && break; sleep 0.05; done
  [[ -e "$FAKE_DIR/$other.started" ]] || exit 99
fi
if [[ "$role" == baseline && -e probe.txt ]]; then echo baseline > probe.txt; fi
if [[ "${FAKE_CHILD:-0}" == 1 ]]; then
  sleep 300 &
  echo "$! $$" >> "$FAKE_DIR/pids"
  wait
fi
attempt=1
if [[ "$role" == baseline ]]; then
  echo x >> "$FAKE_DIR/attempts"
  attempt="$(wc -l < "$FAKE_DIR/attempts")"
fi
sleep "$(printenv "FAKE_${role^^}_SLEEP_$attempt" || printenv "FAKE_${role^^}_SLEEP" || echo 0)"
if [[ "$role" == own ]]; then cat probe.txt >> "$FAKE_DIR/own.read"; fi
if [[ -n "$report" ]]; then printf '%s' "$(printenv "FAKE_REPORT_$attempt" || echo '{"results": [], "errors": []}')" > "$report"; fi
exit "$(printenv "FAKE_${role^^}_EXIT_$attempt" || printenv "FAKE_${role^^}_EXIT" || echo 0)"
"""
TIMEOUTS_ONLY = json.dumps({"results": [], "errors": [{"type": "Timeout", "rule_id": "slow", "path": "a.py"}]})
RESCANNED = json.dumps({"results": [], "errors": [], "paths": {"scanned": ["a.py"]}})


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-c", "user.name=lab", "-c", "user.email=lab@example.com", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / ".semgrep").mkdir(parents=True)
    (repo / ".semgrep/rule.yml").write_text("rules: []\n")
    (repo / "probe.txt").write_text("head\n")
    _git(repo, "init", "--quiet")
    _git(repo, "add", "--all")
    _git(repo, "commit", "--quiet", "--message", "head")
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "semgrep").write_text(FAKE)
    (fake / "semgrep").chmod(0o755)
    (tmp_path / "runner" / "grader").mkdir(parents=True)
    (tmp_path / "fake").mkdir()
    return repo


def _env(repo: Path, fake: dict[str, str]) -> dict[str, str]:
    tmp = repo.parent
    return {
        **os.environ,
        "PATH": os.pathsep.join((str(tmp / "bin"), "/usr/bin", "/bin")),
        "RUNNER_TEMP": str(tmp / "runner"),
        "FAKE_DIR": str(tmp / "fake"),
        "RULES": ".semgrep",
        "BASE": _git(repo, "rev-parse", "HEAD"),
        "CONFIGS": "p/ci .semgrep-incidents",
        "EXCLUDE_RULES": "yaml.github-actions.security.mutable-tag",
        "TIMEOUT": "30",
        "WORKER_SECONDS": "20",
        "WORKER_GRACE": "1",
        **fake,
    }


def _default_signals() -> None:
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    signal.signal(signal.SIGTERM, signal.SIG_DFL)


def _spawn(cwd: Path, env: dict[str, str], mode: str) -> subprocess.Popen[str]:
    return subprocess.Popen(
        ["bash", str(WORKER), mode],
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,
        preexec_fn=_default_signals,
    )


def _start(repo: Path, mode: str = "parallel", **fake: str) -> subprocess.Popen[str]:
    return _spawn(repo, _env(repo, fake), mode)


def _finish(process: subprocess.Popen[str]) -> tuple[int, str]:
    try:
        output, _ = process.communicate(timeout=60)
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=10)
    return process.returncode, output


def _run(repo: Path, mode: str = "parallel", **fake: str) -> tuple[int, str]:
    return _finish(_start(repo, mode, **fake))


def _calls(repo: Path, role: str) -> list[str]:
    calls = repo.parent / "fake" / "calls"
    lines = calls.read_text().splitlines() if calls.exists() else []
    return [line for line in lines if line.startswith(f"{role} ")]


def _alive(pid: int) -> bool:
    try:
        return (Path("/proc") / str(pid) / "stat").read_text().split()[2] != "Z"
    except (FileNotFoundError, ProcessLookupError):
        return False


def _private_trees(repo: Path) -> list[str]:
    listed = _git(repo, "worktree", "list", "--porcelain").splitlines()
    return [line for line in listed if line.startswith("worktree ") and line != f"worktree {repo}"]


def _wait_for(path: Path, count: int) -> None:
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if path.exists() and len(path.read_text().split()) >= count:
            return
        time.sleep(0.05)
    raise AssertionError(f"{path} never held {count} entries")


@pytest.mark.wall_clock
@pytest.mark.feature("semgrep-strict-workers-concurrent")
def test_both_workers_start_before_either_ends_and_both_passing_pass(repo: Path) -> None:
    code, output = _run(repo, FAKE_BARRIER="1", FAKE_OWN_SLEEP="0.5")
    assert code == 0, output
    assert "own worker: passed" in output
    assert "baseline worker: passed" in output
    assert "workers overlapped for" in output
    assert len(_calls(repo, "own")) == len(_calls(repo, "baseline")) == 1


@pytest.mark.feature("semgrep-strict-workers-concurrent")
@pytest.mark.parametrize(("mode", "other"), [("own", "baseline"), ("baseline", "own")])
def test_a_named_scan_runs_alone_and_reports_its_own_time(repo: Path, mode: str, other: str) -> None:
    code, output = _run(repo, MODES=mode)
    assert code == 0, output
    assert f"{mode} worker: passed, ran from 0.0 s to " in output
    assert f"{other} worker:" not in output
    assert len(_calls(repo, mode)) == 1
    assert _calls(repo, other) == []
    assert _private_trees(repo) == []


@pytest.mark.feature("semgrep-strict-worker-deadline")
@pytest.mark.parametrize("mode", ["own", "baseline"])
def test_a_named_scan_past_its_deadline_fails(repo: Path, mode: str) -> None:
    code, output = _run(repo, MODES=mode, WORKER_SECONDS="2", **{f"FAKE_{mode.upper()}_SLEEP": "30"})
    assert code != 0
    assert f"{mode} worker: timed out at its 2 s deadline" in output


@pytest.mark.feature("semgrep-strict-worker-failure")
@pytest.mark.parametrize(("modes", "message"), [("", "MODES names no scan"), ("other", "MODES names no scan other")])
def test_a_coordinator_told_to_run_no_known_scan_fails(repo: Path, modes: str, message: str) -> None:
    code, output = _run(repo, MODES=modes)
    assert code != 0
    assert message in output
    assert not (repo.parent / "fake" / "calls").exists()


@pytest.mark.feature("semgrep-strict-worker-failure")
def test_a_scan_named_twice_fails_since_one_result_would_hide_the_other(repo: Path) -> None:
    code, output = _run(repo, MODES="own own")
    assert code != 0
    assert "MODES names the scan own twice" in output


@pytest.mark.feature("semgrep-strict-workers-concurrent")
def test_own_scans_the_head_while_baseline_rewrites_its_private_tree(repo: Path) -> None:
    code, output = _run(repo, FAKE_BARRIER="1", FAKE_OWN_SLEEP="0.5")
    assert code == 0, output
    assert (repo.parent / "fake" / "own.read").read_text() == "head\n"
    assert (repo / "probe.txt").read_text() == "head\n"
    [own] = _calls(repo, "own")
    [baseline] = _calls(repo, "baseline")
    assert f"pwd={repo} " in own
    assert f"pwd={repo} " not in baseline
    assert f"pwd={repo.parent / 'runner'}/" in baseline
    assert _private_trees(repo) == []


@pytest.mark.feature("semgrep-strict-workers-concurrent")
def test_both_workers_read_the_protected_grader_rules_and_the_head_rules(repo: Path) -> None:
    code, output = _run(repo)
    assert code == 0, output
    grader = repo.parent / "runner" / "grader"
    [own] = _calls(repo, "own")
    [baseline] = _calls(repo, "baseline")
    assert own.endswith(f"--config {grader}/.semgrep --config .semgrep .")
    assert "scan --error --strict --timeout 30 --metrics off" in own
    assert f"--config p/ci --config .semgrep-incidents --config {grader}/.semgrep-incidents" in baseline
    assert f"--baseline-commit {_git(repo, 'rev-parse', 'HEAD')}" in baseline
    assert "scan --error --strict --verbose --timeout 30 --metrics off" in baseline


def _packs(repo: Path) -> tuple[Path, Path]:
    folder = rule_packs.beside(repo.parent / "node cache" / "agentihooks.git")
    folder.parent.mkdir()
    assert rule_packs.refresh(folder, lambda name: f"rules: [{name}]".encode(), 0) == []
    return folder, folder / f"{hashlib.sha256(b'rules: [ci]').hexdigest()}.yml"


@pytest.mark.feature("lab-rule-packs-in-node-cache")
def test_the_baseline_scan_reads_a_registry_pack_from_the_folder_the_lab_names(repo: Path) -> None:
    """Semgrep 1.177.0 puts the folder of a local rule file before each rule id, as convert_config_id_to_prefix in its
    rule_lang.py builds it, and leaves out only a rule whose whole id is named."""
    folder, pack = _packs(repo)
    code, output = _run(repo, "baseline", CI_LAB_RULE_PACKS=str(folder))
    assert code == 0, output
    assert f"Rule pack p/ci from the node cache: {pack.stem}" in output
    [baseline] = _calls(repo, "baseline")
    assert f"--config {pack} --config .semgrep-incidents " in baseline
    assert "p/ci" not in baseline
    rule = "yaml.github-actions.security.mutable-tag"
    prefix = re.sub("[^a-zA-Z0-9._-]", "", ".".join(pack.parts[:-1]).lstrip("./"))
    assert f"--exclude-rule {rule} --exclude-rule {prefix}.{rule} " in baseline


@pytest.mark.feature("lab-rule-packs-in-node-cache")
@pytest.mark.parametrize("fault", ["changed", "unnamed"])
def test_the_baseline_scan_refuses_a_pack_that_is_missing_or_has_another_sum(repo: Path, fault: str) -> None:
    folder, pack = _packs(repo)
    if fault == "changed":
        pack.write_text("rules: [other]\n")
    else:
        (folder / "ci").unlink()
    code, output = _run(repo, "baseline", CI_LAB_RULE_PACKS=str(folder))
    assert code == 1, output
    assert f"The node cache holds no whole Semgrep rule pack p/ci under {folder}" in output
    assert _calls(repo, "baseline") == []


@pytest.mark.feature("semgrep-own-scan-names-its-errors")
def test_a_failed_own_scan_names_the_file_and_message_of_each_error(repo: Path) -> None:
    unread = {
        "type": ["PartialParsing", []],
        "path": "scripts/a.py",
        "message": "Syntax error at line scripts/a.py:267: `[` was unexpected",
    }
    report = json.dumps({"results": [], "errors": [unread, {"type": "Timeout"}]})
    code, output = _run(repo, "own", FAKE_OWN_EXIT="3", FAKE_REPORT_1=report)
    assert code == 3, output
    assert "Semgrep error: PartialParsing in scripts/a.py: Syntax error at line scripts/a.py:267: `[`" in output
    assert "Semgrep error: Timeout in no file: no message" in output


@pytest.mark.feature("semgrep-own-scan-names-its-errors")
def test_a_failed_own_scan_without_a_readable_report_keeps_its_exit_code_and_says_so(repo: Path) -> None:
    code, output = _run(repo, "own", FAKE_OWN_EXIT="2", FAKE_REPORT_1="cut {")
    assert code == 2, output
    assert "Semgrep left no readable report in" in output


def _with_helper(repo: Path) -> str:
    (repo / ".github" / "workflows").mkdir(parents=True)
    (repo / ".github" / "workflows" / "ci.yml").write_text("run: python -m tests.shards\nrun: python -m tests.kept\n")
    (repo / "tests").mkdir()
    for name in ("shards.py", "kept.py", "test_shards.py"):
        (repo / "tests" / name).write_text("VALUE = 1\n")
    _git(repo, "add", "--all")
    _git(repo, "commit", "--quiet", "--message", "helpers")
    (repo / "tests" / "kept.py").write_text("VALUE = 2\n")
    _git(repo, "add", "--all")
    _git(repo, "commit", "--quiet", "--message", "kept")
    head = _git(repo, "rev-parse", "HEAD")
    (repo / "tests" / "shards.py").write_text("VALUE = 2\n")
    (repo / "tests" / "test_shards.py").write_text("VALUE = 2\n")
    _git(repo, "add", "--all")
    _git(repo, "commit", "--quiet", "--message", "change")
    return head


@pytest.mark.feature("mutation-and-semgrep-cover-ci-test-helpers")
def test_a_changed_ci_helper_gets_its_own_scan_past_the_ignore_file(repo: Path) -> None:
    base = _with_helper(repo)
    scanned = json.dumps({"results": [], "errors": [], "paths": {"scanned": ["tests/shards.py"]}})
    code, output = _run(repo, "baseline", BASE=base, FAKE_REPORT_2=scanned)
    assert code == 0, output
    tree, helpers = _calls(repo, "baseline")
    assert "--x-ignore-semgrepignore-files" not in tree
    assert "--x-ignore-semgrepignore-files" in helpers
    assert f"--baseline-commit {base}" in helpers
    assert helpers.endswith("semgrep-helpers.json tests/shards.py")
    assert "CI helpers listed under tests: 2: tests/kept.py tests/shards.py" in output
    assert "Scanning the changed CI helpers past .semgrepignore: tests/shards.py" in output


@pytest.mark.feature("mutation-and-semgrep-cover-ci-test-helpers")
def test_a_ci_helper_missing_from_the_scanned_paths_fails_the_baseline_scan(repo: Path) -> None:
    base = _with_helper(repo)
    unscanned = json.dumps({"results": [], "errors": [], "paths": {"scanned": ["tests/kept.py"]}})
    code, output = _run(repo, "baseline", BASE=base, FAKE_REPORT_2=unscanned)
    assert code != 0
    assert "Semgrep did not scan tests/shards.py" in output


@pytest.mark.feature("mutation-and-semgrep-cover-ci-test-helpers")
def test_unchanged_ci_helpers_add_no_second_scan(repo: Path) -> None:
    _with_helper(repo)
    code, output = _run(repo, "baseline")
    assert code == 0, output
    assert len(_calls(repo, "baseline")) == 1
    assert "Scanning the changed CI helpers" not in output


@pytest.mark.feature("semgrep-strict-worker-failure")
@pytest.mark.parametrize("failing", ["own", "baseline"])
@pytest.mark.parametrize("failing_first", [True, False])
def test_either_worker_failing_in_either_order_fails_the_coordinator(
    repo: Path, failing: str, failing_first: bool
) -> None:
    passing = "baseline" if failing == "own" else "own"
    slow = passing if failing_first else failing
    code, output = _run(
        repo, FAKE_BARRIER="1", **{f"FAKE_{failing.upper()}_EXIT": "1", f"FAKE_{slow.upper()}_SLEEP": "1"}
    )
    assert code != 0
    assert f"{failing} worker: failed with exit 1" in output
    assert f"{passing} worker: passed" in output
    assert _private_trees(repo) == []


@pytest.mark.feature("semgrep-strict-worker-failure")
def test_a_fixture_failure_fails_the_own_worker_before_its_scan(repo: Path) -> None:
    code, output = _run(repo, FAKE_FIXTURE_EXIT="1")
    assert code != 0
    assert "own worker: failed with exit 1" in output
    assert _calls(repo, "own") == []


@pytest.mark.feature("semgrep-strict-worker-failure")
def test_workers_that_cannot_start_their_scanner_fail_the_coordinator(repo: Path) -> None:
    (repo.parent / "bin" / "semgrep").unlink()
    code, output = _run(repo)
    assert code != 0
    assert "own worker: failed with exit 127" in output
    assert "baseline worker: failed with exit 127" in output


@pytest.mark.feature("semgrep-strict-worker-failure")
def test_a_coordinator_outside_a_git_checkout_fails_before_starting_a_worker(repo: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    code, output = _finish(_spawn(outside, _env(repo, {}), "parallel"))
    assert code != 0
    assert "own worker: not started" in output
    assert not (repo.parent / "fake" / "calls").exists()


@pytest.mark.feature("semgrep-strict-worker-failure")
@pytest.mark.parametrize("exit_code", ["0", "1"])
def test_a_malformed_baseline_report_fails_the_coordinator_without_a_second_scan(repo: Path, exit_code: str) -> None:
    code, output = _run(repo, FAKE_BASELINE_EXIT_1=exit_code, FAKE_REPORT_1="not json")
    assert code != 0
    assert "baseline worker: failed with exit 1" in output
    assert len(_calls(repo, "baseline")) == 1


@pytest.mark.wall_clock
@pytest.mark.feature("semgrep-strict-worker-deadline")
def test_one_worker_past_its_deadline_fails_beside_a_passing_sibling(repo: Path) -> None:
    started = time.monotonic()
    code, output = _run(repo, WORKER_SECONDS="2", FAKE_OWN_SLEEP="30")
    assert code != 0
    assert time.monotonic() - started < 20
    assert "own worker: timed out at its 2 s deadline" in output
    assert "baseline worker: passed" in output


@pytest.mark.feature("semgrep-strict-worker-deadline")
def test_the_baseline_retry_shares_its_worker_deadline(repo: Path) -> None:
    code, output = _run(
        repo,
        WORKER_SECONDS="3",
        FAKE_BASELINE_SLEEP="2",
        FAKE_BASELINE_EXIT_1="1",
        FAKE_REPORT_1=TIMEOUTS_ONLY,
    )
    assert code != 0
    assert len(_calls(repo, "baseline")) == 2
    assert "baseline worker: timed out at its 3 s deadline" in output


@pytest.mark.feature("semgrep-strict-worker-failure")
def test_the_second_scan_runs_every_rule_on_only_the_files_that_ran_out_of_time(repo: Path) -> None:
    code, output = _run(
        repo, "baseline", FAKE_BASELINE_EXIT_1="1", FAKE_REPORT_1=TIMEOUTS_ONLY, FAKE_REPORT_2=RESCANNED
    )
    assert code == 0, output
    first, second = (call.partition(" args=")[2] for call in _calls(repo, "baseline"))
    assert second == f"{first} a.py"


@pytest.mark.feature("semgrep-strict-worker-failure")
def test_a_second_scan_that_leaves_out_a_file_that_ran_out_of_time_fails(repo: Path) -> None:
    code, output = _run(repo, "baseline", FAKE_BASELINE_EXIT_1="1", FAKE_REPORT_1=TIMEOUTS_ONLY)
    assert code != 0
    assert "Semgrep did not scan a.py" in output


@pytest.mark.feature("semgrep-strict-worker-failure")
def test_a_timeout_that_names_no_file_scans_the_whole_tree_again(repo: Path) -> None:
    unnamed = json.dumps({"results": [], "errors": [{"type": "Timeout"}, {"type": "Timeout", "path": "a.py"}]})
    code, output = _run(repo, "baseline", FAKE_BASELINE_EXIT_1="1", FAKE_REPORT_1=unnamed)
    assert code == 0, output
    first, second = (call.partition(" args=")[2] for call in _calls(repo, "baseline"))
    assert second == first


@pytest.mark.feature("semgrep-strict-worker-cleanup")
def test_a_worker_deadline_reaps_every_worker_descendant(repo: Path) -> None:
    code, output = _run(repo, WORKER_SECONDS="2", FAKE_CHILD="1")
    pids = [int(pid) for pid in (repo.parent / "fake" / "pids").read_text().split()]
    assert code != 0, output
    assert len(pids) == 4
    assert [pid for pid in pids if _alive(pid)] == []
    assert _private_trees(repo) == []


@pytest.mark.wall_clock
@pytest.mark.feature("semgrep-strict-worker-cleanup")
@pytest.mark.parametrize("stop", [signal.SIGINT, signal.SIGTERM])
def test_cancelling_the_coordinator_reaps_both_workers_and_removes_the_private_tree(
    repo: Path, stop: signal.Signals
) -> None:
    process = _start(repo, FAKE_CHILD="1", WORKER_SECONDS="60")
    _wait_for(repo.parent / "fake" / "pids", 4)
    process.send_signal(stop)
    code, output = _finish(process)
    pids = [int(pid) for pid in (repo.parent / "fake" / "pids").read_text().split()]
    assert code == 128 + stop.value, output
    assert "own worker: cancelled" in output
    assert "baseline worker: cancelled" in output
    assert [pid for pid in pids if _alive(pid)] == []
    assert _private_trees(repo) == []
    assert [path.name for path in (repo.parent / "runner").glob("*/tree")] == []


@pytest.mark.wall_clock
@pytest.mark.feature("semgrep-strict-worker-cleanup")
def test_cancelling_the_coordinator_kills_descendants_that_ignore_the_terminate_signal(repo: Path) -> None:
    process = _start(repo, FAKE_CHILD="1", FAKE_IGNORE_TERM="1", WORKER_SECONDS="60")
    _wait_for(repo.parent / "fake" / "pids", 4)
    started = time.monotonic()
    process.send_signal(signal.SIGTERM)
    code, output = _finish(process)
    pids = [int(pid) for pid in (repo.parent / "fake" / "pids").read_text().split()]
    assert code == 128 + signal.SIGTERM.value, output
    assert time.monotonic() - started < 20
    assert [pid for pid in pids if _alive(pid)] == []
    assert _private_trees(repo) == []


@pytest.mark.feature("semgrep-strict-worker-cleanup")
@pytest.mark.parametrize("exit_code", ["0", "1"])
def test_the_private_tree_is_removed_after_a_pass_and_a_failure(repo: Path, exit_code: str) -> None:
    code, output = _run(repo, FAKE_BASELINE_EXIT=exit_code)
    assert (code == 0) is (exit_code == "0"), output
    assert _private_trees(repo) == []
    assert [path.name for path in (repo.parent / "runner").glob("*/tree")] == []


@pytest.mark.feature("semgrep-strict-workers-concurrent")
@pytest.mark.parametrize(("mode", "role"), [("own", "own"), ("baseline", "baseline")])
def test_each_mode_runs_alone_in_the_checkout_it_is_given(repo: Path, mode: str, role: str) -> None:
    code, output = _run(repo, mode)
    assert code == 0, output
    [call] = _calls(repo, role)
    assert f"pwd={repo} " in call
    assert _calls(repo, "own" if role == "baseline" else "baseline") == []
    assert "worker:" not in output


@pytest.mark.feature("semgrep-strict-worker-failure")
@pytest.mark.parametrize("mode", ["own", "baseline"])
def test_each_mode_alone_returns_its_scan_status(repo: Path, mode: str) -> None:
    code, _ = _run(repo, mode, **{f"FAKE_{mode.upper()}_EXIT": "1"})
    assert code == 1


@pytest.mark.feature("lab-worker-memory-admission")
def test_scanner_and_fixture_pools_fit_the_lease_slots(repo: Path) -> None:
    import sys

    scanner = repo.parent / "bin" / "semgrep"
    scanner.write_text(
        f"#!{sys.executable}\n"
        "import multiprocessing, os, sys\n"
        "os.cpu_count = lambda: 16\n"
        "if '--test' in sys.argv:\n"
        "    in_process = '--legacy' in sys.argv\n"
        "    print('fixture pool:', multiprocessing.cpu_count() if in_process else os.cpu_count())\n"
        "else:\n"
        "    print('scan arguments:', ' '.join(sys.argv[1:]))\n"
    )
    code, output = _run(repo, "own", CI_LAB_UNIT_SLOTS="2")
    assert code == 0, output
    assert "fixture pool: 2" in output
    assert "--jobs 2" in output
