import itertools
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from base64 import b64encode
from collections.abc import Callable, Iterable, Iterator, Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, PropertyMock, patch

import pytest

from hooks.context import enforcement, profile_chain
from scripts.events import legacy_inbox
from scripts.hive import master_google, master_services, nats_grant, nats_layout, nats_trust
from scripts.hub import master_grants
from scripts.profiles import sidecar
from scripts.swarm import (
    capacity,
    fresh_checks,
    fresh_proof,
    lab_start_check,
    master_critical,
    master_fallback,
    master_move,
    merge_queue,
    quota_refresh,
    seat_fence,
)
from scripts.swarm import store as stores
from scripts.swarm.store import PREFIX, RedisStore

pytestmark = pytest.mark.feature("swarm-fix-fresh-session-proof")


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("The swarm is open, at most 20 agents.", True),
        ("The swarm is paused.", False),
        ("The swarm is open. The swarm is paused.", False),
    ],
)
@pytest.mark.feature("swarm-fix-fresh-session-proof")
def test_the_how_we_work_check_reads_the_effective_loaded_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, message: str, expected: bool
) -> None:
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    path = bundle / "enforcements.json"
    path.write_text(json.dumps({"enforcements": [{"id": "bundle-how-we-work", "message": message}]}))
    monkeypatch.setattr(profile_chain, "read_state", lambda: {"bundle": {"path": str(bundle)}})
    assert fresh_proof.CHECKS["how-we-work-open"]() is expected
    with patch.object(
        enforcement, "_load_local_enforcements", return_value=[{"id": "bundle-how-we-work", "message": "Paused"}]
    ):
        assert not fresh_proof.CHECKS["how-we-work-open"]()
    path.write_text(json.dumps({"enforcements": []}))
    assert not fresh_proof.CHECKS["how-we-work-open"]()


@pytest.mark.feature("swarm-fix-fresh-session-proof")
def test_the_how_we_work_check_refuses_an_expired_instruction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    row = {"id": "bundle-how-we-work", "message": "The swarm is open.", "ends_at": "2000-01-01T00:00:00Z"}
    (tmp_path / "enforcements.json").write_text(json.dumps({"enforcements": [row]}))
    monkeypatch.setattr(profile_chain, "read_state", lambda: {"bundle": {"path": str(tmp_path)}})
    assert not fresh_proof.CHECKS["how-we-work-open"]()


@pytest.mark.feature("swarm-fix-fresh-session-proof")
def test_the_enforcement_ends_check_fails_on_a_late_end_without_his_words_or_the_old_agent_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = {"id": "bundle-how-we-work", "message": "The swarm is open, at least 30 agents.", "at": "2026-12-24"}
    late = {"message": "m", "at": "2026-12-18", "ends_at": "2027-12-18T00:00:00Z"}
    ordered = {"id": "anton-no-patches", **late, "forced": "enforcements 365 days"}
    brain = {"id": "brain-usage", **late, "store": str(tmp_path / "linked" / "enforcements.json")}
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    monkeypatch.setattr(profile_chain, "read_state", lambda: {"bundle": {"path": str(bundle)}})
    monkeypatch.setattr(enforcement, "_load_profile_enforcements", lambda: [brain])

    def answer(*rows: dict[str, str]) -> bool:
        (bundle / "enforcements.json").write_text(json.dumps({"enforcements": rows}))
        return fresh_proof.CHECKS["bundle-enforcement-ends"]()

    within = {**work, "ends_at": "2026-12-31T00:00:00Z"}
    assert answer(within, ordered)
    assert not answer({**work, "ends_at": "2026-12-31T00:00:01Z"}, ordered)
    assert not answer(within, {"id": "any-name", **late})
    assert not answer(within, {"id": "bundle-anti-slop", **late, "ends_at": "2026-12-31T00:00:00Z"})
    assert not answer(within, {**ordered, "forced": "keep it"})
    assert not answer({**within, "message": "The swarm is open, at most 20 agents."}, ordered)
    assert not answer(ordered)
    assert not answer()


RUNNER_CEILINGS = {"anton": 16, "anton-light": 8, "anton-batch": 4}


def runner_settings(changed: str = "", field: str = "", value: str = "") -> Callable[[str, Any], dict[str, str]]:
    """A GitHub contents read of the antoncore runner files, whose file ``changed`` names ``value`` in ``field``."""

    def read(path: str, _run: Any) -> dict[str, str]:
        name = path.partition("/k8s/charts/")[2]
        assert name.endswith("?ref=dev")
        spec: dict[str, Any] = {
            "tolerations": [{"key": "anton.io/remote", "value": "aws"}],
            "affinity": {"nodeAffinity": [{"key": "anton.io/node-pool", "values": ["antonrig"]}]},
        }
        if name == f"{changed}?ref=dev":
            spec[field] = [{"key": "anton.io/cloud", "values": [value]}]
        pod = {"template": {"spec": spec}}
        label = name.partition("/")[0].replace("arc-runners", "anton")
        pool = {**pod, "runnerScaleSetName": label, "maxRunners": RUNNER_CEILINGS[label]}
        body = {"spec": pod} if "/templates/" in name else {"gha-runner-scale-set": pool}
        return {"content": b64encode(json.dumps(body).encode()).decode()}

    return read


@pytest.mark.feature("swarm-fix-fresh-session-proof")
@pytest.mark.parametrize("field", ["tolerations", "affinity", "nodeSelector"])
@pytest.mark.parametrize(
    "changed",
    [
        "arc-runners/values.yaml",
        "arc-runners-light/values.yaml",
        "arc-runners-batch/values.yaml",
        "arc-runners/templates/canary-cache.yaml",
    ],
)
def test_the_private_pools_check_fails_once_a_pool_or_the_canary_cache_names_oracle(
    monkeypatch: pytest.MonkeyPatch, changed: str, field: str
) -> None:
    check = fresh_proof.CHECKS["private-pools-without-oracle"]
    monkeypatch.setattr(merge_queue, "rest", runner_settings(changed, field, "aws"))
    assert check()
    monkeypatch.setattr(merge_queue, "rest", runner_settings(changed, field, "oci"))
    assert not check()


RUNNER_TABLE = """### 8.3 Self-hosted runners

| Label | Capacity | Use for |
|---|---|---|
| `anton-light` | 8, no Docker | Lint |
| `anton` | 16, DinD | Docker jobs |
| `anton-batch` | 4, no Docker | Sweeps |
| lab workers | `CI_LAB_SLOTS`/worker pod | Units |

### 8.4 SonarQube

Spot checks.
"""


@pytest.mark.feature("swarm-fix-fresh-session-proof")
def test_the_manifesto_pools_check_fails_on_an_old_size_a_missing_pool_or_a_cloud_overflow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    check = fresh_proof.CHECKS["manifesto-runner-pools"]
    monkeypatch.setattr(merge_queue, "rest", runner_settings())
    monkeypatch.setattr(profile_chain, "read_state", lambda: {})
    assert not check()
    monkeypatch.setattr(profile_chain, "read_state", lambda: {"bundle": {"path": str(tmp_path)}})
    assert not check()
    manifesto = tmp_path / "manifestos" / "ANTON-PLATFORM-SETUP.md"
    manifesto.parent.mkdir()

    def answer(old: str = "", new: str = "") -> bool:
        assert old in RUNNER_TABLE
        manifesto.write_text(RUNNER_TABLE.replace(old, new) if old else RUNNER_TABLE)
        return check()

    assert answer()
    assert not answer("| 16, DinD", "| 120, DinD")
    assert not answer("| `anton-light` | 8, no Docker | Lint |\n")
    assert not answer("| 4, no Docker", "| 4, EC2 spot")
    assert not answer("| 4, no Docker", "| 4, cloud overflow")
    monkeypatch.setitem(RUNNER_CEILINGS, "anton-batch", 50)
    assert not answer()


COLLECTOR = """import json
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _state

DOC_PHASE = "p-probe"
owner_repo = read_doc = swarm_data = None


def main(argv):
    in_flight, tasks = [], swarm_data("probe")["tasks"]
    for row in [{"title": task["title"], "url": task["pr_url"]} for task in tasks if task["pr_url"]]:
        state = subprocess.run(["gh", "pr", "view", row["url"]]).stdout
        if state == "OPEN":
            in_flight.append(row)
        elif not state:
            in_flight.append({**row, "unread": True})
    blockers = [task for task in tasks if task["state"] == "blocked" and not task["out_of_scope"]]
    print(json.dumps({"in_flight": in_flight, "blockers": blockers}))


def parse_iso(value):
    return datetime.fromisoformat(value)


def merged_prs(repo, branch):
    raise SystemExit("gh")


def branch_commits(repo, branch, since):
    raise SystemExit("gh")


def linked_work(data, task_ids):
    return {_state.spelled(task["pr_url"]): task["id"] for task in data["tasks"]}


def doc_changes(repos, branch, work, history, now):
    landed = [(repo, row["sha"]) for repo in repos for row in merged_prs(repo, branch) + branch_commits(repo, branch, now)]
    found = [sha[:9] for repo, sha in landed if _state.spelled(f"https://github.com/{repo}/commit/{sha}") in work]
    return [{"shas": found}] if found else [], len(landed)


def swarm_paused(slug):
    for attempt in range(_state.READS):
        if attempt:
            time.sleep(5)
        try:
            done = subprocess.run(["agentihooks", "swarm", "list"], capture_output=True, text=True, timeout=60)
        except subprocess.TimeoutExpired:
            continue
        if done.returncode == 0:
            return slug in done.stdout
        if not _state.timed_out(done.stderr):
            break
    raise SystemExit("list")
"""


def progress_email_bundle(
    root: Path,
    spelled: str = "link.lower()",
    reads: int = 2,
    timed_out: str = "'did not answer' in text",
    collector: str = COLLECTOR,
) -> dict[str, Any]:
    """Write a bundle whose progress email collector compares links as spelled and reads a swarm list that timed_out at
    most reads times, and give the state that loads it."""
    folder = root / "profiles/master/.claude/skills/swarm-progress-notification-email/scripts"
    folder.mkdir(parents=True)
    (folder / "collect.py").write_text(collector)
    rules = f"def spelled(link):\n    return {spelled}\n\n\ndef timed_out(text):\n    return {timed_out}\n"
    names = f"READS = {reads}\nrepo_name_from_cwd = read_state = read_history = None\n"
    (folder / "_state.py").write_text(f"{names}\n\n{rules}")
    (folder.parent / "SKILL.md").write_text("Send the progress email.\n")
    return {"bundle": {"path": str(root)}}


@pytest.mark.feature("swarm-fix-fresh-session-proof")
@pytest.mark.parametrize(
    ("kept", "broken", "expected"),
    [
        ("", "", True),
        ('state == "OPEN"', "state", False),
        ('state == "OPEN"', "False", False),
        ("elif not state", "elif False", False),
        (', "unread": True', "", False),
        (' and not task["out_of_scope"]', "", False),
        ('task["state"] == "blocked"', "False", False),
    ],
)
def test_the_status_mail_check_fails_once_a_merged_pull_or_a_cut_task_is_listed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kept: str, broken: str, expected: bool
) -> None:
    check = fresh_proof.CHECKS["status-mail-open-pulls"]
    assert not check()
    assert kept in COLLECTOR
    state = progress_email_bundle(tmp_path / "bundle", collector=COLLECTOR.replace(kept, broken) if kept else COLLECTOR)
    monkeypatch.setattr(profile_chain, "read_state", lambda: state)
    assert check() is expected


@pytest.mark.feature("swarm-fix-fresh-session-proof")
@pytest.mark.parametrize(("spelled", "expected"), [("link.lower()", True), ("link", False), ("link[-40:]", False)])
def test_the_progress_email_check_fails_once_letter_case_counts_or_another_repository_matches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spelled: str, expected: bool
) -> None:
    check = fresh_proof.CHECKS["progress-email-letter-case"]
    assert not check()
    state = progress_email_bundle(tmp_path / "bundle", spelled)
    monkeypatch.setattr(profile_chain, "read_state", lambda: state)
    path = [*sys.path]
    assert check() is expected
    assert sys.path == path and "_state" not in sys.modules


@pytest.mark.feature("swarm-fix-fresh-session-proof")
@pytest.mark.parametrize(
    ("reads", "timed_out", "expected"),
    [
        (2, "'did not answer' in text", True),
        (1, "'did not answer' in text", False),
        (3, "'did not answer' in text", False),
        (2, "True", False),
        (2, "False", False),
    ],
)
def test_the_progress_email_list_check_needs_one_more_read_after_a_timeout_and_none_after_another_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reads: int, timed_out: str, expected: bool
) -> None:
    check = fresh_proof.CHECKS["progress-email-list-read-again"]
    assert not check()
    state = progress_email_bundle(tmp_path / "bundle", reads=reads, timed_out=timed_out)
    monkeypatch.setattr(profile_chain, "read_state", lambda: state)
    assert check() is expected


@pytest.mark.feature("swarm-fix-fresh-session-proof")
def test_the_quota_answer_check_fails_if_the_runner_does_not_store_its_answer() -> None:
    check = fresh_proof.CHECKS["quota-refresh-answer"]
    assert check()
    with patch.object(quota_refresh, "store_page", return_value=None):
        assert not check()
    with patch.object(quota_refresh, "store_page", side_effect=RuntimeError("write failed")):
        assert not check()


@pytest.mark.feature("swarm-fix-fresh-session-proof")
def test_the_quota_answer_check_fails_without_the_hive_reading_or_the_newer_table() -> None:
    def answer_first(published: dict[str, Any], probed: dict[str, Any]) -> dict[str, Any]:
        return probed

    def table_first(published: dict[str, Any], probed: dict[str, Any]) -> dict[str, Any]:
        return published

    check = fresh_proof.CHECKS["quota-refresh-answer"]
    with patch.object(capacity, "hive_accounts", return_value=lambda environ, now, refresh: []):
        assert not check()
    with patch.object(quota_refresh, "account_key", side_effect=str):
        assert not check()
    for broken in (answer_first, table_first):
        with patch.object(quota_refresh, "fresher", side_effect=broken):
            assert not check()


@pytest.mark.feature("swarm-fix-fresh-session-proof")
def test_the_member_accounts_check_fails_once_a_login_lands_in_the_swarm_account() -> None:
    sign = nats_trust.service_creds

    def in_the_swarm_account(swarm: Any, entry: dict[str, Any], accounts: Any) -> str:
        return sign(swarm, entry)

    check = fresh_proof.CHECKS["nats-member-accounts"]
    assert check()
    with patch.object(nats_grant.nats_layout, "members", return_value=None):
        assert not check()
    with patch.object(nats_trust, "service_creds", side_effect=in_the_swarm_account):
        assert not check()
    with patch.object(nats_layout, "parse", return_value=()):
        assert not check()


@pytest.mark.feature("master-google-grant")
def test_the_master_google_grant_check_fails_once_placement_is_ignored_or_the_token_is_not_sealed() -> None:
    check = fresh_proof.CHECKS["master-google-grant"]
    assert check()
    with patch.object(master_grants, "_placed", return_value=True):
        assert not check()
    with patch.object(master_grants, "_sealer", return_value=lambda token: {"sealed": token}):
        assert not check()


@pytest.mark.feature("master-google-launch")
def test_the_master_google_launch_check_fails_once_a_master_has_no_holder_or_a_worker_has_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(master_services.SERVICES_ENV, "gws")
    monkeypatch.setattr(shutil, "which", lambda name, **asked: "/usr/local/bin/gws")
    check = fresh_proof.CHECKS["master-google-launch"]
    assert check()
    with patch.object(master_services, "holder", return_value=[]):
        assert not check()
    with patch.object(master_services, "MASTER_LANE", "eng"):
        assert not check()
    always = [sys.executable, "-P", "-m", "scripts.hive.master_google", "session", "--"]
    with patch.object(master_services, "holder", return_value=always):
        assert not check()
    with patch.object(master_google, "_opened", return_value=""):
        assert not check()


@pytest.mark.feature("master-google-launch")
@pytest.mark.parametrize(("found", "passed"), [("/usr/local/bin/gws", True), ("/home/worker/.local/bin/gws", False)])
def test_the_master_google_launch_check_fails_where_a_kept_program_hides_the_wrapper(
    monkeypatch: pytest.MonkeyPatch, found: str, passed: bool
) -> None:
    monkeypatch.setenv(master_services.SERVICES_ENV, "openbao gws")
    with patch.object(shutil, "which", return_value=found):
        assert fresh_proof.CHECKS["master-google-launch"]() is passed


@pytest.mark.feature("master-google-launch")
def test_the_master_google_launch_check_cannot_tell_where_no_gws_is_declared(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(master_services.SERVICES_ENV, "openbao")
    with pytest.raises(lab_start_check.CannotTell, match="declares no gws"):
        fresh_proof.CHECKS["master-google-launch"]()
    with patch.object(master_services, "holder", return_value=[]):
        assert not fresh_proof.CHECKS["master-google-launch"]()


@pytest.mark.feature("hive-no-master-inputs")
def test_the_master_google_launch_check_fails_where_a_worker_of_a_hive_without_masters_holds_the_vault_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    check = fresh_proof.CHECKS["master-google-launch"]
    monkeypatch.setenv("AGENTIHOOKS_HIVE_CLUSTER_POD", "true")
    monkeypatch.delenv(master_services.SERVICES_ENV, raising=False)
    monkeypatch.setenv("OPENBAO_TOKEN", "probe-held")
    assert not check()
    monkeypatch.delenv("OPENBAO_TOKEN")
    assert check()
    monkeypatch.setenv("OPENBAO_TOKEN", "probe-held")
    monkeypatch.delenv("AGENTIHOOKS_HIVE_CLUSTER_POD")
    with pytest.raises(lab_start_check.CannotTell, match="declares no gws"):
        check()


@pytest.mark.feature("fresh-check-judged-by-service")
def test_the_service_check_fails_once_nobody_is_asked_or_every_name_is_taken() -> None:
    check = fresh_proof.CHECKS["fix-check-asks-service"]
    assert check()
    with patch.object(fresh_proof, "served", return_value=frozenset()):
        assert not check()
    with patch.object(fresh_proof, "served", return_value=frozenset(("probe-served", "probe-unknown"))):
        assert not check()


@pytest.mark.feature("new-swarm-inbox-over-shared-bucket")
def test_the_shared_inbox_check_fails_once_every_swarm_or_no_swarm_is_refused() -> None:
    check = fresh_proof.CHECKS["shared-inbox-new-swarm"]
    assert check()
    for owners in (None, frozenset[str]()):
        with patch.object(legacy_inbox, "owners", AsyncMock(return_value=owners)):
            assert not check()


@pytest.mark.feature("master-fallback-reboot-hardening")
def test_the_master_fallback_check_fails_once_a_slow_start_is_cut_or_its_output_is_dropped(
    capsys: pytest.CaptureFixture[str],
) -> None:
    check = fresh_proof.CHECKS["master-fallback-slow-start"]
    assert check()
    with patch.object(master_critical, "RUNNER_BOUND_S", 240):
        assert not check()
    with patch.object(master_fallback, "carried", return_value=""):
        assert not check()
    assert capsys.readouterr().out == ""


@pytest.mark.feature("master-fence-before-tick")
def test_the_tick_fence_check_fails_once_the_supersede_call_is_omitted() -> None:
    from scripts.feature_checks import master_fence_before_tick
    from scripts.swarm import master_move

    check = fresh_proof.CHECKS["master-fence-before-tick"]
    assert check()
    with patch.object(master_move, "supersede", return_value=[]):
        assert not master_fence_before_tick.check()


@pytest.mark.feature("master-fence-before-fallback")
def test_the_master_fence_check_fails_once_a_start_fences_nobody_or_a_door_or_the_beat_is_ignored(
    capsys: pytest.CaptureFixture[str],
) -> None:
    check = fresh_proof.CHECKS["master-fence-before-fallback"]
    assert check()
    with patch.object(master_move, "supersede", return_value=[]):
        assert not check()
    with patch.object(seat_fence, "refusal", return_value=""):
        assert not check()
    with patch.object(master_fallback, "max", lambda first, second: first, create=True):
        assert not check()
    printed = capsys.readouterr()
    assert (printed.out, printed.err) == ("", "")


@pytest.mark.feature("launch-check-store-error")
def test_launch_store_error_is_checked_in_a_fresh_session() -> None:
    assert fresh_proof.CHECKS["launch-check-store-error"]()


@pytest.mark.feature("launch-check-store-error")
@pytest.mark.parametrize("field", ["error", "message", "duration_ms"])
def test_launch_store_error_check_rejects_lost_details(field: str) -> None:
    from scripts.hive import join_checks

    check = fresh_proof.CHECKS["launch-check-store-error"]
    timed_failure = join_checks.timed_failure

    def lose_detail(probe: Callable[[], object]) -> dict[str, Any] | None:
        reason = timed_failure(probe)
        if reason:
            reason.pop(field, None)
        return reason

    with patch.object(join_checks, "timed_failure", side_effect=lose_detail):
        assert not check()


@pytest.mark.feature("join-check-small-read")
def test_the_join_check_read_check_fails_once_the_whole_status_is_read_or_a_failed_read_passes() -> None:
    from scripts.swarm import tick_activity

    def whole_status(store: Any, slug: str) -> int:
        return len(store.redis.get(store.key(slug, "published")))

    def unread(store: Any, slug: str) -> int:
        return 0

    check = fresh_proof.CHECKS["join-check-small-read"]
    assert check()
    for wrong in (whole_status, unread):
        with patch.object(tick_activity, "read", wrong):
            assert not check()


@pytest.mark.feature("login-session-quota-reading-account")
def test_the_login_quota_account_check_fails_once_a_login_launch_keeps_the_name_its_shell_carried() -> None:
    from scripts import master_claude_login
    from scripts.routing import envs

    def keep_the_name(environ: Mapping[str, str], slug: str) -> dict[str, str]:
        return {**interactive_child(environ, slug), "AGENTIHOOKS_ROUTE_ACCOUNT": environ["AGENTIHOOKS_ROUTE_ACCOUNT"]}

    check = fresh_proof.CHECKS["login-quota-account"]
    interactive_child = envs.claude_interactive_child
    dropped = tuple(name for name in master_claude_login.DROPPED if name != "AGENTIHOOKS_ROUTE_ACCOUNT")
    assert check()
    with patch.object(master_claude_login, "DROPPED", dropped):
        assert not check()
    with patch.object(envs, "claude_interactive_child", side_effect=keep_the_name):
        assert not check()


@pytest.mark.feature("master-login-current-slot")
def test_the_kept_slot_check_fails_once_the_slot_moves_early_or_never_moves() -> None:
    from scripts import master_claude_login

    check = fresh_proof.CHECKS["master-slot-kept"]
    assert check()
    with patch.object(master_claude_login, "drained", return_value=False):
        assert not check()
    with patch.object(master_claude_login, "drained", return_value=True):
        assert not check()
    with patch.object(master_claude_login, "in_order", side_effect=lambda named, now, held=None: sorted(named)):
        assert not check()


@pytest.mark.feature("quota-refreshed-notice")
def test_the_quota_refresh_check_fails_once_the_message_is_lost_or_a_repaint_counts() -> None:
    from hooks.context import quota_refresh, quota_usage

    def repainted(session: str, limits: dict[str, Any], environ: Mapping[str, str], api_ms: float) -> None:
        stored(session, limits, environ)

    check = fresh_proof.CHECKS["quota-refreshed-notice"]
    stored = quota_usage.record_rate_limits
    assert check()
    with patch.object(quota_refresh, "notice", return_value=None):
        assert not check()
    with patch.object(quota_usage, "record_rate_limits", side_effect=repainted):
        assert not check()


@pytest.mark.feature("hook-state-without-redis")
def test_the_hook_cache_check_fails_once_a_compaction_a_lifetime_or_the_files_are_gone() -> None:
    from hooks import state_file
    from hooks.context import file_read_cache
    from scripts.swarm import store

    kept = state_file.read

    def from_the_store(kind: str, session_id: str, ttl: float) -> dict[str, Any]:
        store.shared_client()
        return kept(kind, session_id, ttl)

    check = fresh_proof.CHECKS["hook-caches-without-redis"]
    assert check()
    with patch.object(file_read_cache, "clear_session_cache"):
        assert not check()
    with patch.object(state_file, "live", return_value=True):
        assert not check()
    with patch.object(state_file, "read", side_effect=from_the_store):
        assert not check()
    with patch.object(state_file, "update"):
        assert not check()


@pytest.mark.feature("hive-survives-store-outage")
def test_the_hive_store_outage_check_fails_once_an_outage_escapes_or_any_error_is_kept() -> None:
    from scripts.hive import daemon_failures
    from scripts.storage import errors as exceptions

    check = fresh_proof.CHECKS["hive-store-outage"]
    assert check()
    with patch.object(daemon_failures, "lost", return_value=(exceptions.StoreGone, exceptions.StoreSilent)):
        with pytest.raises(Exception, match="503"):
            check()
    with patch.object(daemon_failures, "lost", return_value=(Exception,)):
        assert not check()


@pytest.mark.feature("worker-no-typed-pane-waits")
def test_the_worker_question_check_fails_once_a_question_waits_repeats_or_a_routed_or_present_one_is_stopped() -> None:
    from hooks.context import master_question, operator_mode

    check = fresh_proof.CHECKS["worker-question-route"]
    assert check()
    with patch.object(master_question, "stop", return_value=""):
        assert not check()
    with patch.object(master_question, "stop", return_value="agentihooks msg send master@probe"):
        assert not check()
    with patch.object(master_question, "_pane_question", return_value=True):
        assert not check()
    with patch.object(operator_mode, "present", return_value=False):
        assert not check()


@pytest.mark.feature("swarm-focus-id-push")
@pytest.mark.parametrize("expired", [False, True])
def test_the_message_step_check_fails_once_an_expiry_is_held_or_a_timeout_with_time_left_is_dropped(
    expired: bool,
) -> None:
    from scripts.tick.deadline import Deadline

    check = fresh_proof.CHECKS["message-step-expiry"]
    assert check()
    with patch.object(Deadline, "expired", new_callable=PropertyMock, return_value=expired):
        assert not check()


@pytest.mark.feature("master-loop-confirms-pooled-item")
def test_the_master_loop_check_fails_once_an_item_at_another_master_is_refused() -> None:
    from scripts.swarm import master_loop

    def front_only(address: str) -> bool:
        return address in ("master@probe", "slave@probe")

    check = fresh_proof.CHECKS["master-loop-pooled-item"]
    assert check()
    with patch.object(master_loop, "is_seat", side_effect=front_only):
        assert not check()


@pytest.mark.feature("master-count-three-lanes")
@pytest.mark.parametrize(
    "counted",
    [("eng", "ci", "plan", "slave"), ("eng", "ci", "plan", "dispatch"), ("eng", "ci", "plan", "master"), ("eng", "ci")],
)
def test_the_master_count_check_fails_once_another_lane_counts_or_one_of_the_three_does_not(
    counted: tuple[str, ...],
) -> None:
    from scripts.swarm_v2 import master_scale

    check = fresh_proof.CHECKS["master-count-lanes"]
    assert check()
    with patch.object(master_scale, "SCALED_LANES", counted):
        assert not check()


@pytest.mark.feature("lab-tally-outside-writer-turn")
def test_the_lab_count_check_fails_once_a_count_waits_for_the_turn_or_an_attempt_counts_twice() -> None:
    from scripts.ci_lab import queue, queue_steps

    def in_the_turn(client: Any, body: Any, turn: Any = None, *rest: Any) -> queue_steps.Change:
        return queue_steps.Change(client, body, turn or queue.Lock(), *rest)

    check = fresh_proof.CHECKS["lab-count-outside-turn"]
    assert check()
    with patch.object(queue, "Change", side_effect=in_the_turn):
        assert not check()
    with patch.object(queue_steps, "tally", return_value=1):
        assert not check()


@pytest.mark.feature("lab-missing-inputs-named-refusal")
def test_the_missing_lab_inputs_check_fails_once_the_expander_reads_an_input_unchecked() -> None:
    from scripts.ci_lab import lab_inputs

    check = fresh_proof.CHECKS["lab-missing-inputs-named"]
    assert check()
    with patch.object(lab_inputs, "require"):
        assert not check()


@pytest.mark.feature("swarm-claim-four-holds")
def test_the_cut_holds_check_fails_once_a_hold_returns_or_the_ledger_groups_again() -> None:
    from scripts.swarm import claim_hold
    from scripts.swarm_ledger import ledger_groups, ledger_tasks

    check = fresh_proof.CHECKS["cut-holds-and-groups"]
    assert check()
    for module, name, planted in (
        (claim_hold, "scoped", "its text is thin"),
        (claim_hold, "waits", ""),
        (ledger_groups, "apply", True),
        (ledger_tasks, "apply", False),
    ):
        with patch.object(module, name, return_value=planted):
            assert not check()


@pytest.mark.feature("lab-reconciles-plant-heads-it-never-received")
def test_the_lost_plant_check_fails_once_plants_are_not_read_or_an_old_push_counts() -> None:
    from scripts.ci_lab import reconciliation

    check = fresh_proof.CHECKS["lab-plant-without-delivery"]
    assert check()
    with patch.object(reconciliation.PlantPushes, "run", return_value=([], [])):
        assert not check()
    with patch.object(reconciliation, "fresh", return_value=True):
        assert not check()


@pytest.mark.feature("mutation-gate-keeps-results")
def test_the_kept_results_check_fails_once_a_kept_file_is_planned_again() -> None:
    from scripts.ci_mutation import kept

    check = fresh_proof.CHECKS["mutation-kept-results"]
    assert check()
    taken = kept.take

    def again(root: Path, changes: dict[str, set[int]], shard: int, stats: Any) -> Any:
        (root / kept.PLAN).unlink(missing_ok=True)
        return taken(root, changes, shard, stats)

    with patch.object(kept, "take", again):
        assert not check()


@pytest.mark.feature("mutation-beside-release")
def test_the_beside_release_check_fails_once_a_mutation_job_counts_as_red_again() -> None:
    from scripts.swarm import dev_red

    check = fresh_proof.CHECKS["mutation-beside-release"]
    assert check()
    for listed in ((), (*dev_red.BESIDE, "unit")):
        with patch.object(dev_red, "BESIDE", listed):
            assert not check()


@pytest.mark.feature("lab-stale-test-names")
def test_the_stale_test_name_check_fails_once_a_changed_module_is_not_run_whole() -> None:
    from scripts.ci_lab import expand_tests

    check = fresh_proof.CHECKS["lab-stale-test-names"]
    assert check()
    with patch.object(expand_tests, "_whole_units", return_value=()):
        assert not check()


@pytest.mark.feature("lab-unbuilt-head-refused")
def test_the_unbuilt_head_check_fails_once_the_other_units_of_the_head_stay_open() -> None:
    from scripts.ci_lab import unbuilt

    check = fresh_proof.CHECKS["lab-unbuilt-head-refused"]
    assert check()
    with patch.object(unbuilt, "_close"):
        assert not check()


@pytest.mark.feature("lab-grade-ref-unexpanded-grade")
def test_the_unexpanded_grade_check_fails_once_a_refused_grade_ref_head_keeps_no_grade() -> None:
    from scripts.ci_lab import unexpanded

    check = fresh_proof.CHECKS["lab-unexpanded-grade"]
    assert check()
    with patch.object(unexpanded, "keep"):
        assert not check()


@pytest.mark.feature("handoff-transfer-write-retries")
def test_the_transfer_write_check_fails_once_the_first_conflict_refuses_the_write() -> None:
    from scripts.handoff import transfers

    check = fresh_proof.CHECKS["transfer-write-retries"]
    assert check()
    with patch.object(transfers, "TRIES", 1):
        assert not check()


@pytest.mark.feature("master-start-keeps-opened-session")
@pytest.mark.parametrize("answer", [True, False])
def test_the_master_start_check_fails_once_every_failed_start_is_kept_or_dropped(answer: bool) -> None:
    from scripts.swarm import seat_spawn

    check = fresh_proof.CHECKS["master-start-keeps-session"]
    assert check()
    with patch.object(seat_spawn, "may_live", return_value=answer):
        assert not check()


@pytest.mark.feature("tick-master-start-keeps-opened-session")
@pytest.mark.parametrize("answer", [True, False])
def test_the_automatic_master_start_check_fails_once_every_failed_start_is_kept_or_dropped(answer: bool) -> None:
    from scripts.swarm import seat_spawn

    check = fresh_proof.CHECKS["tick-master-start-keeps-session"]
    assert check()
    with patch.object(seat_spawn, "may_live", return_value=answer):
        assert not check()


@pytest.mark.feature("launch-slot-refusals")
def test_the_launch_slot_check_fails_once_a_small_ceiling_binds_or_a_slow_answer_ends_the_launch() -> None:
    from scripts import session_bands
    from scripts.hive import account_slots

    check = fresh_proof.CHECKS["launch-slot-refusals"]
    assert check()
    with patch.object(session_bands, "shared_cap", side_effect=lambda reported, environ: reported):
        assert not check()
    with patch.object(account_slots, "RETRY_MS", 10**15):
        assert not check()


@pytest.mark.feature("codex-planner-outbox")
def test_the_planner_outbox_check_fails_once_the_folder_is_not_granted_or_old_records_stay_behind() -> None:
    from scripts.inbox import outbox
    from scripts.swarm import runtime

    check = fresh_proof.CHECKS["planner-outbox-folder"]
    assert check()
    with patch.object(runtime, "_outbox_folder", side_effect=lambda environ: Path(environ["HOME"]) / "elsewhere"):
        assert not check()
    with patch.object(outbox, "_movable", return_value=False):
        assert not check()


@pytest.mark.feature("quick-room-notice-after-read")
def test_the_quick_room_check_fails_once_the_stamp_counts_lines_or_a_line_is_told_twice() -> None:
    from scripts.quick import room, tick

    def counted(folder: Path, seat: str) -> list[int]:
        return list(range(1, room.waiting(folder, seat) + 1))

    check = fresh_proof.CHECKS["quick-room-after-read"]
    assert check()
    with patch.object(room, "places", counted):
        assert not check()
    with patch.object(tick, "_number", return_value=0.0):
        assert not check()


@pytest.mark.feature("quick-room-notice-after-read")
@pytest.mark.parametrize("kept", ["room.cursor", "room.told"])
def test_the_short_limit_and_place_check_fails_once_a_half_time_is_lost_or_a_place_outlives_its_room(kept: str) -> None:
    from scripts.quick import paths, room
    from scripts.swarm import limits

    close = room.close

    def keeping(folder: Path) -> None:
        place = paths.seat_dir(folder, "master") / kept
        text = place.read_text()
        close(folder)
        place.write_text(text)

    check = fresh_proof.CHECKS["quick-short-limit-and-place"]
    assert check()
    with patch.object(room, "close", keeping):
        assert not check()
    with patch.object(limits, "notices", side_effect=[[], [limits.PASSED], []]):
        assert not check()


@pytest.mark.feature("inbox-outbox-nats-stall")
def test_the_kept_message_check_fails_once_a_timeout_is_not_kept_or_a_landed_send_is_refused() -> None:
    from nats.errors import TimeoutError as Unanswered

    from scripts.inbox import outbox

    check = fresh_proof.CHECKS["message-kept-nats-timeout"]
    assert check()
    with patch.object(outbox, "away", return_value=(ConnectionError,)), pytest.raises(Unanswered):
        check()
    with patch.object(outbox, "DuplicateItem", FileExistsError):
        assert not check()


@pytest.mark.feature("session-names-one-read")
def test_the_session_names_check_fails_once_each_name_is_read_alone_or_an_empty_one_is_asked_for() -> None:
    from scripts.swarm import naming

    at_once = naming.resolve_names

    def alone(registry: Any, names: list[str]) -> dict[str, str]:
        return {name: registry.resolve(name) for name in names}

    def with_an_empty_one(names: list[str]) -> dict[str, str]:
        return at_once([*names, ""])

    check = fresh_proof.CHECKS["local-session-names-one-read"]
    assert check()
    with patch.object(naming.NameRegistry, "resolve_many", alone):
        assert not check()
    with patch.object(naming, "resolve_names", with_an_empty_one):
        assert not check()


@pytest.mark.feature("prepush-untested-module")
def test_the_untested_module_check_fails_once_the_step_is_gone_or_refuses_none_or_every_module() -> None:
    from scripts import ci_prepush
    from scripts.ci_mutation import scope

    check = fresh_proof.CHECKS["prepush-untested-module"]
    assert check()
    with patch.object(ci_prepush, "_untested_step", return_value=[]):
        assert not check()
    with patch.object(scope, "untested", return_value=""):
        assert not check()
    with patch.object(scope, "select_tests", return_value=[]):
        assert not check()


@pytest.mark.feature("prepush-changed-map-entries")
def test_the_map_entries_check_fails_once_the_step_is_gone_or_refuses_none_or_every_entry() -> None:
    from scripts import ci_prepush, feature_map

    check = fresh_proof.CHECKS["prepush-map-entries"]
    assert check()
    with patch.object(ci_prepush, "_released_map_step", return_value=[]):
        assert not check()
    with patch.object(feature_map, "_provenance"):
        assert not check()
    with patch.object(feature_map, "_marked_in", return_value={}):
        assert not check()


@pytest.mark.feature("prepush-type-proof-notice")
def test_the_type_proof_check_fails_once_the_notice_is_gone_or_a_green_proof_is_told() -> None:
    from scripts import ci_prepush

    check = fresh_proof.CHECKS["prepush-type-proof"]
    from scripts.ci_prepush import type_proof

    assert check()
    with patch.object(ci_prepush, "_type_proof", return_value=None):
        assert not check()
    for state in (type_proof.GREEN, "no"):
        with patch.object(type_proof, "newest", return_value=(state, "")):
            assert not check()


@pytest.mark.feature("swarm-status-batched-agent-reads")
def test_the_status_reads_check_fails_once_the_mail_or_the_join_report_of_each_agent_is_read_alone() -> None:
    from scripts.hive import join_report
    from scripts.inbox.store import InboxStore

    def mail_alone(inbox: InboxStore, reached: dict[str, list[str]]) -> dict[str, list[Any]]:
        return {name: [] for name in reached if inbox.redis.zcard(name)}

    def reports_alone(redis: Any, agents: list[Any]) -> dict[str, dict[str, Any]]:
        return {agent.name: {} for agent in agents if redis.hget("reports", agent.name)}

    check = fresh_proof.CHECKS["status-batched-reads"]
    assert check()
    with patch.object(InboxStore, "pending_mail_of", mail_alone):
        assert not check()
    with patch.object(join_report, "read_each", reports_alone):
        assert not check()


@pytest.mark.feature("swarm-tick-agents-reap")
def test_the_reap_reads_check_fails_once_the_starts_or_the_session_values_of_each_agent_are_read_alone() -> None:
    from scripts.hub import reconciler
    from scripts.swarm import agent_reads

    def starts_alone(states: Any, keys: list[str]) -> list[Any]:
        return [states.get(key) for key in keys]

    def load_nothing(store: Any, slug: str) -> None:
        return None

    check = fresh_proof.CHECKS["reap-batched-reads"]
    assert check()
    with patch.object(reconciler.name_state, "read_many", starts_alone):
        assert not check()
    with patch.object(agent_reads, "load", load_nothing):
        assert not check()


@pytest.mark.feature("exits-sweep-batch-home")
def test_the_exits_reads_check_fails_once_the_seat_or_the_inbox_home_of_each_agent_is_read_alone() -> None:
    from scripts.inbox.seats import SeatRegistry
    from scripts.inbox.store import InboxStore

    occupants, homes = SeatRegistry.occupants, InboxStore.homes

    def occupants_alone(seats: SeatRegistry, addresses: Iterable[str]) -> dict[str, Any]:
        return {key: held for address in addresses for key, held in occupants(seats, [address]).items()}

    def homes_alone(inbox: InboxStore, addresses: list[str]) -> dict[str, str]:
        return {key: home for address in addresses for key, home in homes(inbox, [address]).items()}

    check = fresh_proof.CHECKS["exits-batched-reads"]
    assert check()
    with patch.object(SeatRegistry, "occupants", occupants_alone):
        assert not check()
    with patch.object(InboxStore, "homes", homes_alone):
        assert not check()


@pytest.mark.feature("codex-ended-rows-removed")
def test_the_ended_rows_check_fails_once_ended_rows_stay_or_a_running_one_goes() -> None:
    from scripts.codex_session import binding

    check = fresh_proof.CHECKS["codex-ended-rows"]
    assert check()
    with patch.object(binding.BindingStore, "sweep_ended", return_value=0):
        assert not check()
    with patch.object(binding, "_finished_with", return_value=True):
        assert not check()


@pytest.mark.feature("storage-own-errors")
@pytest.mark.parametrize("name", ["StoreGone", "BadValue"])
def test_the_storage_errors_check_fails_once_either_store_raises_another_class(name: str) -> None:
    from scripts.storage import errors

    check = fresh_proof.CHECKS["storage-own-errors"]
    assert check()
    with patch.object(errors, name, KeyError):
        assert not check()


@pytest.mark.feature("automated-cleanup-batched-reads")
def test_the_cleanup_reads_check_fails_once_the_heartbeat_or_the_question_of_each_agent_is_read_alone() -> None:
    from scripts.swarm import automated_gc, idle

    batched = automated_gc._held

    def heartbeats_alone(redis: Any, slug: str, names: list[str]) -> dict[str, None]:
        return {name: None for name in names if redis.get(name)}

    def questions_alone(inbox: Any, worlds: list[Any], item_ids: list[str]) -> dict[str, Any]:
        return {key: held for item_id in item_ids for key, held in batched(inbox, worlds, [item_id]).items()}

    check = fresh_proof.CHECKS["cleanup-batched-reads"]
    assert check()
    with patch.object(idle, "heartbeats", heartbeats_alone):
        assert not check()
    with patch.object(automated_gc, "_held", questions_alone):
        assert not check()


@pytest.mark.feature("events-launch-check-hung-spawn")
def test_the_unstarted_session_check_fails_once_such_a_session_is_skipped_or_a_listed_one_is_freed() -> None:
    from scripts.hub import launch_checks

    def never(*_: object) -> bool:
        return False

    check = fresh_proof.CHECKS["unstarted-session-freed"]
    assert check()
    with patch.object(launch_checks.LaunchChecks, "_unchecked", never):
        assert not check()
    with patch.object(launch_checks, "live", never):
        assert not check()


@pytest.mark.feature("swarm-unmarked-fresh-session-proof")
@pytest.mark.parametrize("judged", ["visible", "_own_landing"])
@pytest.mark.parametrize("answer", [True, False])
def test_the_unmarked_landing_check_fails_once_every_file_or_no_file_counts(answer: bool, judged: str) -> None:
    from scripts.swarm import done_gate

    def always(*_: object) -> bool:
        return answer

    check = fresh_proof.CHECKS["unmarked-landing-judged"]
    assert check()
    with patch.object(done_gate, judged, always):
        assert not check()


@pytest.mark.feature("agent-record-launch-survives-old-copy")
def test_the_recorded_launch_check_fails_once_an_old_copy_wins_or_its_finished_state_is_dropped() -> None:
    from scripts.swarm import execution
    from scripts.swarm.store import AgentRecord

    def never(*_: object) -> bool:
        return False

    def unmoved(
        current: AgentRecord, _agent: AgentRecord, *, revive: bool = False, taken_back: bool = False
    ) -> tuple[AgentRecord, bool]:
        return current, not revive

    check = fresh_proof.CHECKS["recorded-launch-kept"]
    assert check()
    with patch.object(execution, "_read_before_launch", never):
        assert not check()
    with patch.object(execution, "_resolve", unmoved):
        assert not check()
    with patch.object(execution, "UNLAUNCHED_STATES", ("starting",)):
        assert not check()


@pytest.mark.feature("agent-record-older-copy-never-wins")
def test_the_recorded_launch_check_fails_once_a_copy_of_an_earlier_launch_wins() -> None:
    from scripts.swarm import execution, recorded_launch_check
    from scripts.swarm.store import AgentRecord

    def only_unlaunched(current: AgentRecord, agent: AgentRecord) -> bool:
        return bool(current.launched_at) and not agent.launched_at

    check = fresh_proof.CHECKS["recorded-launch-kept"]
    assert check is recorded_launch_check.recorded_launch_kept
    assert check()
    with patch.object(execution, "_read_before_launch", only_unlaunched):
        assert not check()


@pytest.mark.feature("agent-record-member-read-only")
def test_the_agent_member_check_fails_once_an_empty_member_is_written_or_a_named_one_is_lost() -> None:
    from dataclasses import asdict

    from scripts.swarm.store import AgentRecord

    def nameless(agent: AgentRecord) -> dict[str, Any]:
        return {key: value for key, value in asdict(agent).items() if key != "member"}

    check = fresh_proof.CHECKS["agent-member-unwritten"]
    assert check()
    with patch.object(AgentRecord, "row", asdict):
        assert not check()
    with patch.object(AgentRecord, "row", nameless):
        assert not check()


@pytest.mark.feature("quick-master-operator-grace")
@pytest.mark.parametrize("answer", [True, False])
def test_the_quick_master_grace_check_fails_once_the_hold_never_ends_or_never_starts(answer: bool) -> None:
    from scripts.quick import grace

    def always(folder: Path) -> bool:
        return answer

    check = fresh_proof.CHECKS["quick-master-grace"]
    assert check()
    with patch.object(grace, "held", always):
        assert not check()


@pytest.mark.feature("quick-master-operator-grace")
def test_the_quick_master_grace_check_catches_a_stale_answer_hold() -> None:
    from scripts.quick import grace

    check = fresh_proof.CHECKS["quick-master-grace"]
    original = grace.held

    def requires_answer(folder: Path) -> bool:
        typed = grace._at(folder, grace.TYPED) or 0
        return (grace._at(folder, grace.ANSWERED) or 0) < typed or original(folder)

    assert check()
    with patch.object(grace, "held", requires_answer):
        assert not check()


@pytest.mark.feature("push-stop-dates-each-repository")
@pytest.mark.parametrize("pushed_at", [None, 0])
def test_the_late_push_mark_check_fails_once_a_push_has_no_time_or_always_an_old_one(pushed_at: int | None) -> None:
    from scripts.gates import push_stop

    check = fresh_proof.CHECKS["push-stop-late-push-mark"]
    assert check()
    with patch.object(push_stop, "pushed_at", return_value=pushed_at):
        assert not check()


@pytest.mark.feature("push-stop-unmarked-push")
def test_the_late_push_mark_check_fails_once_a_push_with_no_mark_asks_for_no_line() -> None:
    from scripts.gates import progress, push_stop

    real = push_stop.PushStop.unrecorded

    def marked_only(gate: Any, store: Any, doc: Any, who: Any, tree: Any, task: Any) -> bool:
        mark = progress.Progress(store.redis, who.swarm).read(who.name)
        return mark.outcome == push_stop.PUSHED and real(gate, store, doc, who, tree, task)

    check = fresh_proof.CHECKS["push-stop-late-push-mark"]
    assert check()
    with patch.object(push_stop.PushStop, "unrecorded", marked_only):
        assert not check()


@pytest.mark.feature("intent-check-task-without-phase")
@pytest.mark.parametrize("found", [{}, {"title": "Own title", "description": "Own text"}])
def test_the_intent_own_text_check_fails_once_a_phase_text_is_empty_or_ignored(found: dict[str, str]) -> None:
    from scripts.gates import intent

    def parent(doc: dict[str, Any], task: dict[str, Any]) -> dict[str, Any]:
        return {"phase": found.get("title", ""), "phase_intent": found.get("description", "")}

    check = fresh_proof.CHECKS["intent-own-text"]
    assert check()
    with patch.object(intent, "_parent", parent):
        assert not check()


@pytest.mark.feature("metrics-live-agent-samples")
@pytest.mark.parametrize("live", [None, 0, 3])
def test_the_live_agent_sample_check_fails_once_the_sample_leaves_the_registry(live: int | None) -> None:
    from scripts.swarm import metrics_swarm

    real = metrics_swarm.live_rows

    def wrong(slug: str, now_ms: int, agents: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [] if live is None else [{**row, "live": live} for row in real(slug, now_ms, agents)]

    check = fresh_proof.CHECKS["live-agents-sampled"]
    assert check()
    with patch.object(metrics_swarm, "live_rows", wrong):
        assert not check()


@pytest.mark.feature("promotion-red-test-quoting-outage")
@pytest.mark.parametrize(
    "undone", ["quoted sign decides", "quoted test id counts", "lost runner is a code red", "per test ownership"]
)
def test_the_quoted_outage_check_fails_once_a_quote_decides_or_a_lost_runner_is_no_outage(undone: str) -> None:
    from scripts.swarm import promotion_watch

    outages = promotion_watch.outages

    def unread(causes: list[tuple[str, str]], named: dict[str, dict[str, Any]], read: Any) -> list[tuple[str, str]]:
        return outages(causes, named, {})

    name, wrong = {
        "quoted sign decides": ("outages", unread),
        "quoted test id counts": ("FAILED_TEST", re.compile(r"\b(?:FAILED|ERROR) (tests/.+?)(?: - |\s*$)", re.M)),
        "lost runner is a code red": ("runner_lost", lambda job, why: False),
        "per test ownership": ("fixer_causes", promotion_watch.test_causes),
    }[undone]
    check = fresh_proof.CHECKS["promotion-red-quoting-outage"]
    assert check()
    with patch.object(promotion_watch, name, wrong):
        assert not check()


@pytest.mark.feature("dev-push-red-round-tells-its-landers")
def test_the_red_round_check_fails_once_the_watch_reads_no_type_error() -> None:
    from scripts.swarm import dev_push_watch

    check = fresh_proof.CHECKS["dev-push-red-told"]
    assert check()
    with patch.object(dev_push_watch, "TYPE_ERRORS", dev_push_watch.TASK):
        assert not check()


@pytest.mark.feature("antoncore-scheduled-run-failure-told")
def test_the_scheduled_run_check_fails_once_the_watch_skips_dispatched_runs() -> None:
    from scripts.swarm import dev_push_watch

    check = fresh_proof.CHECKS["scheduled-run-failure-told"]
    assert check()
    with patch.object(dev_push_watch, "SCHEDULE_BOT", "nobody"):
        assert not check()


@pytest.mark.feature("promotion-unread-log-files-fixer")
@pytest.mark.parametrize("passes", [1, 2, 4, 99])
def test_the_unread_unit_log_check_fails_once_the_watch_files_before_or_after_the_third_pass(passes: int) -> None:
    from scripts.swarm import promotion_watch

    check = fresh_proof.CHECKS["promotion-unread-unit-log"]
    assert check()
    with patch.object(promotion_watch, "UNREAD_PASSES", passes):
        assert not check()


@pytest.mark.feature("swarm-record-sweep")
def test_the_record_sweep_check_fails_once_the_sweep_lists_every_part_or_loses_its_place() -> None:
    from scripts.inbox import record_sweep

    def listing(self: Any) -> Iterator[list[Any]]:
        self.records.names(record_sweep.PARTS)
        yield from pages(self)

    def restarting(self: Any) -> Iterator[list[Any]]:
        self._from = 0
        yield from pages(self)

    check, pages = fresh_proof.CHECKS["record-sweep-pages"], record_sweep.Sweeper._pages
    assert check()
    for broken in (listing, restarting):
        with patch.object(record_sweep.Sweeper, "_pages", broken):
            assert not check()


@pytest.mark.feature("bus-state-batch")
def test_the_batch_read_check_fails_once_a_server_behind_is_believed_or_few_keys_come_from_one() -> None:
    from scripts.events import nats_batch

    async def believed(js: Any, stream: str) -> tuple[int, str]:
        return 0, "behind"

    def named(cluster: dict[str, Any]) -> bool:
        return bool(cluster.get("leader"))

    def another_named(cluster: dict[str, Any]) -> bool:
        return all(one.get("active", 0) < nats_batch.FOLLOWED_NS for one in cluster["replicas"])

    check = fresh_proof.CHECKS["batch-read-current"]
    assert check()
    broken_ones = {"newest": [believed], "READERS": [0], "_followed": [named, another_named], "FOLLOWED_NS": [10**10]}
    for name, broken in ((name, broken) for name, some in broken_ones.items() for broken in some):
        with patch.object(nats_batch, name, broken):
            assert not check()


@pytest.mark.feature("swarm-record-store")
def test_the_lost_answer_check_fails_once_a_claim_is_not_asked_for_again_or_by_its_first_record_alone() -> None:
    from scripts.feature_checks import lost_answer
    from scripts.inbox.records import STEP, Records, Step

    def first_alone(records: Any, step: Step, name: str) -> bool:
        [last] = records._run(records._last_all([next(iter(step.writes))]))[0]
        return last is not None and last.headers.get(STEP) == name

    def never(records: Any, step: Step, name: str) -> bool:
        return False

    def always(records: Any, step: Step, name: str) -> bool:
        return True

    check = lost_answer.told_as_it_ends
    assert fresh_proof.CHECKS["lost-answer-settled"] is check and check()
    for name, broken in (("_holds", first_alone), ("_holds_after_all", never), ("_holds_after_all", always)):
        with patch.object(Records, name, broken):
            assert not check()


@pytest.mark.feature("swarm-record-store")
def test_the_shared_record_check_fails_once_a_record_names_one_writer_or_a_lost_claim_is_told_as_stored() -> None:
    from scripts.inbox import records

    def always(self: Any, step: records.Step, name: str) -> bool:
        return True

    check = fresh_proof.CHECKS["lost-answer-shared-record"]
    assert check()
    for owner, name, broken in ((records, "STEPS_KEPT", 1), (records.Records, "_holds_after_all", always)):
        with patch.object(owner, name, broken):
            assert not check()


@pytest.mark.feature("record-batch-waits-once")
def test_the_batch_check_fails_once_a_batch_waits_for_its_first_answer_or_an_incomplete_one_is_given_up() -> None:
    from scripts.inbox import records

    batch = records.Records._batch

    async def awaited(self: Any, messages: Any, name: str, started: bool = False) -> dict[str, Any]:
        return await batch(self, messages, name, started=True)

    check = fresh_proof.CHECKS["record-batch-waits-once"]
    assert check()
    for owner, name, broken in ((records.Records, "_batch", awaited), (records, "INCOMPLETE", 0)):
        with patch.object(owner, name, broken):
            assert not check()


@pytest.mark.feature("plan-shared-slice-own-document")
def test_the_own_plan_check_fails_once_a_slice_is_told_by_its_phase_alone_or_by_the_raw_link() -> None:
    from scripts.swarm_ledger import plan_read

    def phase_alone(doc: dict[str, Any], task: dict[str, Any]) -> str:
        return ""

    def raw_link(doc: dict[str, Any], task: dict[str, Any]) -> str:
        return str(task["plan_url"])

    check = fresh_proof.CHECKS["plan-own-document"]
    assert check()
    for broken in (phase_alone, raw_link):
        with patch.object(plan_read, "_document", broken):
            assert not check()


@pytest.mark.feature("plan-shared-slice-own-document")
def test_the_slice_record_check_fails_once_every_link_or_only_no_link_gets_the_phase_plan_record() -> None:
    from scripts.swarm_ledger import ledger_plans

    check = fresh_proof.CHECKS["plan-own-slice-record"]
    assert check()
    for own in (lambda doc, plan, link: False, lambda doc, plan, link: bool(link)):
        with patch.object(ledger_plans, "names_other_plan", own):
            assert not check()


@pytest.mark.feature("plan-shared-slice-own-document")
def test_the_relink_check_fails_once_a_relink_keeps_its_old_lines_or_gets_no_slice_record_back() -> None:
    from scripts.swarm_ledger import ledger_plans, plan_read

    check = fresh_proof.CHECKS["plan-relinked-slice"]
    assert check()
    with patch.object(plan_read, "moves_plan", return_value=False):
        assert not check()
    with patch.object(ledger_plans, "with_slice", lambda doc, fields: fields):
        assert not check()


@pytest.mark.feature("plan-shared-slice-own-document")
def test_the_named_relink_check_fails_once_a_named_slice_gets_no_record_or_no_shared_slice_check() -> None:
    from scripts.swarm_ledger import ledger_plans, ledger_tasks

    check = fresh_proof.CHECKS["plan-relinked-named-slice"]
    assert check()
    with patch.object(ledger_plans, "with_slice", lambda doc, fields: fields):
        assert not check()
    with patch.object(ledger_tasks, "shared_refusal", return_value=""):
        assert not check()


@pytest.mark.feature("documentation-evidence-from-own-source")
def test_the_documentation_check_fails_once_a_commit_is_passed_over_or_given_to_every_source() -> None:
    from hooks.context import documentation_evidence

    check = fresh_proof.CHECKS["documentation-own-evidence"]
    assert check()
    for commits in ([], ["https://github.com/probe/probe/commit/" + "a" * 40]):
        with patch.object(documentation_evidence, "delivered_commits", return_value=commits):
            assert not check()


@pytest.mark.feature("prepush-gate-lint")
def test_the_line_limit_check_fails_once_prepush_lets_every_length_through_or_refuses_every_length() -> None:
    from scripts.ci_prepush import gate_lint

    check = fresh_proof.CHECKS["prepush-line-limit"]
    assert check()
    for errors in ([], ["too long"]):
        with patch.dict(gate_lint.CHECKS, {"line limits": lambda base, head, names, errors=errors: errors}):
            assert not check()


@pytest.mark.feature("ops-landing-closes-its-task")
@pytest.mark.parametrize("name", ["ops-commit-close", "tune-commit-close"])
def test_the_operations_close_check_fails_once_the_commit_or_the_pull_request_is_judged_as_before(name: str) -> None:
    from scripts.swarm import done_gate

    def recorded_as_pull(
        task: dict[str, Any], proven: dict[str, Any], pull: str | None, commit: str | None
    ) -> tuple[str, str]:
        return ("", commit) if commit else (pull or task["pr_url"], "")

    check = fresh_proof.CHECKS[name]
    assert check()
    with patch.object(done_gate, "landing", recorded_as_pull):
        assert not check()
    with patch.object(done_gate, "DIRECT", done_gate.GATED):
        assert not check()
    with patch.object(done_gate, "off_dev", return_value=""):
        assert not check()


@pytest.mark.feature("troubleshoot-landing-closes-its-task")
def test_the_troubleshoot_close_check_fails_once_its_commit_is_refused_or_lost() -> None:
    from scripts.swarm import done_gate

    def link_lost(
        task: dict[str, Any], proven: dict[str, Any], pull: str | None, commit: str | None
    ) -> tuple[str, str]:
        return "", commit or ""

    def evidence_lost(proven: dict[str, Any], proof: dict[str, str], commit: str) -> dict[str, str]:
        return {**proof, "evidence": commit}

    check = fresh_proof.CHECKS["troubleshoot-commit-close"]
    assert check()
    with patch.object(done_gate, "DIRECT", done_gate.COMMITTED):
        assert not check()
    with patch.object(done_gate, "landing", link_lost):
        assert not check()
    with patch.object(done_gate, "evidenced", evidence_lost):
        assert not check()
    with patch.object(done_gate, "off_dev", return_value=""):
        assert not check()


@pytest.mark.feature("commit-close-counts-as-outcome")
def test_the_commit_outcome_check_fails_once_the_commit_is_ignored_or_any_close_counts() -> None:
    from scripts.swarm_ledger import ledger_kinds

    check = fresh_proof.CHECKS["commit-close-outcome"]
    assert check()
    for found in ("", f"https://github.com/o/r/commit/{'a' * 40}"):
        with patch.object(ledger_kinds, "landed_commit", return_value=found):
            assert not check()


@pytest.mark.feature("done-recheck-accepts-dev-commit")
def test_the_done_recheck_check_fails_once_the_proof_is_ignored_or_any_proof_is_accepted() -> None:
    from scripts.swarm import done_gate

    check = fresh_proof.CHECKS["done-recheck-dev-commit"]
    assert check()
    for accepted in (False, True):
        with patch.object(done_gate, "_landed", return_value=accepted):
            assert not check()


@pytest.mark.feature("ledger-host-copy-in-pieces")
def test_the_host_copy_check_fails_once_a_save_builds_the_whole_text_or_loses_a_part() -> None:
    from scripts.swarm_ledger.repository.entry import Entry

    def whole(self: Entry) -> list[str]:
        return [self.text]

    def lost(self: Entry) -> list[str]:
        return ['{"tasks":[]}']

    check = fresh_proof.CHECKS["host-copy-in-pieces"]
    assert check()
    for broken in (whole, lost):
        with patch.object(Entry, "pieces", property(broken)):
            assert not check()


@pytest.mark.feature("intent-check-scope-ruling")
def test_the_scope_ruling_check_fails_once_a_ruling_clears_nothing_or_too_much() -> None:
    from scripts.gates import intent
    from scripts.swarm import trace_plan

    def master_alone(comment: dict[str, Any]) -> bool:
        return comment["by"].startswith("master@")

    check = fresh_proof.CHECKS["scope-ruling-verdict"]
    assert check()
    with patch.object(intent, "_stands", return_value=True):
        assert not check()
    with patch.object(intent, "_findings", return_value={"added_scope": True}):
        assert not check()
    for authorizes in (master_alone, lambda comment: True):
        with patch.object(trace_plan, "_authorizes", authorizes):
            assert not check()


@pytest.mark.feature("intent-check-coverage-ruling")
def test_the_coverage_ruling_check_fails_once_a_ruling_clears_nothing_or_too_much() -> None:
    from scripts.gates import intent
    from scripts.swarm import coverage_ruling_check, trace_plan

    check = fresh_proof.CHECKS["coverage-ruling-verdict"]
    assert check is coverage_ruling_check.coverage_ruling_verdict
    assert check()
    with patch.object(trace_plan, "coverage_rulings", return_value=[]):
        assert not check()
    with patch.object(trace_plan, "rules", return_value=True):
        assert not check()
    with patch.object(intent, "_stands", return_value=True):
        assert not check()


@pytest.mark.feature("intent-check-coverage-ruling")
def test_the_weaken_ruling_check_fails_once_a_ruling_lifts_nothing_or_too_much() -> None:
    from scripts.gates import intent
    from scripts.swarm import coverage_ruling_check, trace_plan

    check = fresh_proof.CHECKS["weaken-ruling-verdict"]
    assert check is coverage_ruling_check.weaken_ruling_verdict
    assert check()
    with patch.object(trace_plan, "coverage_rulings", return_value=[]):
        assert not check()
    with patch.object(trace_plan, "rules", return_value=True):
        assert not check()
    with patch.object(intent, "_stands", return_value=True):
        assert not check()
    with patch.object(intent, "GATE_AREAS", ()):
        assert not check()


@pytest.mark.feature("herdr-native-resume")
def test_the_herdr_resume_check_fails_once_the_session_id_is_lost_or_a_swarm_pane_leaves_one() -> None:
    from hooks.lifecycle import herdr_resume
    from scripts.swarm import herdr_resume_check

    check, report = fresh_proof.CHECKS["herdr-resume-reported"], herdr_resume.report
    assert check is herdr_resume_check.herdr_resume_reported

    def swarm_forgotten(payload: Mapping[str, object], environ: Mapping[str, str], run: Callable[..., Any]) -> bool:
        return report(payload, {name: value for name, value in environ.items() if name != "AGENTIHOOKS_SWARM"}, run)

    assert check()
    with patch.object(herdr_resume, "NO_COMMAND", "another refusal"):
        assert not check()
    with patch.object(herdr_resume, "session_command", herdr_resume.report_command):
        assert not check()
    with patch.object(herdr_resume, "report", swarm_forgotten):
        assert not check()
    with patch.object(herdr_resume, "kick", return_value=False):
        assert not check()


@pytest.mark.feature("stack-starts-on-records")
def test_the_records_default_check_fails_once_redis_is_the_default_or_back_in_the_stack(tmp_path: Path) -> None:
    from scripts.events import config
    from scripts.swarm import records_default_check, stack_init

    check = fresh_proof.CHECKS["records-by-default"]
    assert check is records_default_check.records_by_default
    assert check()
    with patch.object(config, "on_records", lambda environ: environ.get("AGENTIHOOKS_SWARM_STORE") == "records"):
        assert not check()
    with patch.object(config, "on_records", return_value=True):
        assert not check()
    with patch.object(config, "creates_store", return_value=True):
        assert not check()
    packaged = (stack_init.BUNDLED / "compose.yaml").read_text()
    (tmp_path / "compose.yaml").write_text(packaged.replace("services:\n", "services:\n  redis:\n    image: redis:7\n"))
    with patch.object(stack_init, "BUNDLED", tmp_path):
        assert not check()


@pytest.mark.feature("herdr-native-resume")
def test_the_own_account_check_fails_once_a_pane_loses_its_account_profile_retry_or_release() -> None:
    from hooks.lifecycle import herdr_resume
    from scripts import herdr_policy

    check = fresh_proof.CHECKS["herdr-pane-own-account"]
    assert check()
    with patch.object(herdr_resume, "own_route", return_value=[]):
        assert not check()
    with patch.object(herdr_resume, "HOMES", {"claude": "OTHER_HOME", "codex": "OTHER_HOME"}):
        assert not check()
    with patch.object(herdr_resume, "TRIES", 1):
        assert not check()
    with patch.object(herdr_policy, "load", return_value={"artifact": {"version": "0.9.1"}}):
        assert not check()


@pytest.mark.feature("herdr-native-resume")
def test_the_own_login_check_fails_once_a_pane_names_a_pool_account_or_a_master_login_opens_an_agent() -> None:
    from hooks.lifecycle import herdr_resume

    check = fresh_proof.CHECKS["herdr-pane-own-login"]
    assert check()
    with patch.object(herdr_resume, "login_route", return_value=""):
        assert not check()
    with patch.object(herdr_resume, "own_route", return_value=[]):
        assert not check()
    with patch.object(herdr_resume, "outside_login", dict):
        assert not check()


@pytest.mark.feature("block-behind-a-task-reopens-when-it-is-done")
def test_the_blocked_task_check_fails_once_a_named_block_stays_or_an_open_one_reopens() -> None:
    from scripts.swarm import prerequisite_wait

    check = fresh_proof.CHECKS["blocked-task-reopens"]
    assert check()
    for name, answer in (("_names", False), ("_names", True), ("_finished", True)):
        with patch.object(prerequisite_wait, name, return_value=answer):
            assert not check()


@pytest.mark.feature("hand-started-master-record-completed")
def test_the_hand_started_master_check_fails_once_a_bare_record_stays_or_a_guard_is_gone() -> None:
    from scripts.swarm import master_start
    from scripts.swarm_v2 import slave_seats

    def unlocked(store: Any, slug: str, agents: list[Any], runtime: Any, hive: str) -> bool:
        return master_start._bind(store, slug, agents[0], runtime, hive)

    check = fresh_proof.CHECKS["hand-started-master-record"]
    assert check()
    for name, answer in (("unfinished", False), ("hooked", False), ("hooked", True)):
        with patch.object(master_start, name, return_value=answer):
            assert not check()
    with patch.object(master_start, "complete", unlocked):
        assert not check()
    with patch.object(slave_seats, "_paired", return_value={}):
        assert not check()


@pytest.mark.feature("hub-admission-expert-room-reserve")
def test_the_expert_room_check_fails_once_waiting_priority_opens_or_never_releases() -> None:
    from scripts.hub.admission import Admission
    from scripts.swarm import expert_lineage

    check = fresh_proof.CHECKS["expert-room-hold"]
    assert check()
    original = Admission._expert_hold

    def spare(admission: Admission, hive: str, waiting: list[tuple[str, str]], free: int | None, capped: str) -> str:
        if waiting and admission._expert_room(hive) == 26:
            return ""
        return original(admission, hive, waiting, free, capped)

    def expired(admission: Admission, hive: str, waiting: list[tuple[str, str]], free: int | None, capped: str) -> str:
        if admission.clock() >= expert_lineage.HOLD_MS:
            return ""
        return original(admission, hive, waiting, free, capped)

    with patch.object(Admission, "_expert_hold", return_value=""):
        assert not check()
    with patch.object(Admission, "_expert_hold", spare):
        assert not check()
    with patch.object(Admission, "_expert_hold", expired):
        assert not check()
    with patch.object(expert_lineage, "waiting", return_value=[SimpleNamespace(id="expert-1")]):
        assert not check()
    with patch.object(Admission, "_expert_hold", return_value="room for 1 more on the hive with 1 kept"):
        assert not check()


@pytest.mark.feature("one-landing-step")
def test_the_landing_check_fails_once_a_landing_gives_up_at_once_or_never_or_skips_a_check() -> None:
    from scripts.swarm import landing

    check, onto_dev = fresh_proof.CHECKS["landing-tries-again"], landing.onto_dev

    def attempts(count: int) -> Callable[..., dict[str, Any]]:
        return lambda root, python, slug, guard: onto_dev(root, python, slug, count, guard)

    def unchecked(*args: Any, **options: Any) -> dict[str, Any]:
        with patch.object(landing, "_check"):
            return onto_dev(*args, **options)

    assert check()
    for wrong in (attempts(1), attempts(landing.ATTEMPTS + 1), unchecked):
        with patch.object(landing, "onto_dev", wrong):
            assert not check()


@pytest.mark.feature("one-landing-step")
def test_the_expert_landing_check_fails_once_the_seat_is_ignored_or_a_note_is_always_or_never_asked_for() -> None:
    from scripts.swarm import landing, publish

    check, land = fresh_proof.CHECKS["expert-landing-and-note"], landing.land

    def unseated(slug: str, agent: Any, repo: str, ledger: Any, seated: Callable[[], None]) -> dict[str, Any]:
        return land(slug, agent, repo, ledger, lambda: None)

    assert check()
    with patch.object(landing, "land", unseated):
        assert not check()
    for held in (True, False):
        with patch.object(publish, "noted", return_value=held):
            assert not check()


@pytest.mark.feature("master-graphql-protection-refused")
@pytest.mark.parametrize("pattern", ["(?!)", "", "(?i:BranchProtectionRule)"])
def test_the_graphql_protection_check_fails_once_a_mutation_passes_or_a_read_is_refused(pattern: str) -> None:
    from hooks.context import master_coding

    check = fresh_proof.CHECKS["graphql-protection-refused"]
    assert check()
    with patch.object(master_coding, "PROTECTION_MUTATION", re.compile(pattern)):
        assert not check()


@pytest.mark.feature("master-curl-protection-refused")
@pytest.mark.parametrize(
    ("name", "pattern"),
    [("PROTECTION_PATH", "(?!)"), ("REPOSITORY_PATH", "(?!)"), ("GITHUB_ADDRESS", "(?!)()"), ("BODY", "")],
)
def test_the_graphql_protection_check_fails_once_a_curl_change_passes_or_a_curl_read_is_refused(
    name: str, pattern: str
) -> None:
    from hooks.context import master_coding

    check = fresh_proof.CHECKS["graphql-protection-refused"]
    assert check()
    with patch.object(master_coding, name, re.compile(pattern)):
        assert not check()


@pytest.mark.feature("openbao-header-refusal")
def test_the_openbao_header_check_fails_once_a_refused_token_shows_its_content() -> None:
    from scripts import openbao_kv

    def shown(token: str) -> str:
        raise openbao_kv.OpenBaoError(0, f"{openbao_kv.TOKEN_ENV} {token}")

    def unchecked(token: str) -> str:
        return token

    check = fresh_proof.CHECKS["refused-token-unshown"]
    assert check()
    for wrong in (shown, unchecked):
        with patch.object(openbao_kv, "header_token", wrong):
            assert not check()


def starvation_store(
    calls: list[int | None], ago_s: int = 0, lead_ms: int = 5000, newer: int = 0, refused: int = 0, late: int = 0
) -> RedisStore:
    """A store whose one swarm ran a pass a minute, the last ``ago_s`` ago, each with a step starvation round of the
    given calls, or none, ``lead_ms`` before the pass ended, ``newer`` rows of another step after it and ``refused``
    passes that ran no step behind it. Each stream read gets no answer in time ``late`` times before its answer."""
    from scripts.storage.errors import StoreSilent as Late
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.redis.sadd(f"{PREFIX}:index", "probe")
    now = int(time.time() * 1000) - ago_s * 1000
    for left, count in zip(reversed(range(len(calls))), calls):
        end, of_pass = now - left * 60_000, {"pass_id": str(left), "outcome": "success"}
        rows = [] if count is None else [of_pass | {"step": "step starvation", "store_calls": count}]
        rows += [of_pass | {"step": "last tick"}] * newer
        for number, row in enumerate(rows, 1):
            entry = f"{end - lead_ms}-{number}"
            store.redis.xadd(store.key("probe", "tick:steps"), {"record": json.dumps(row)}, id=entry)
        ended = of_pass | {"start_ms": end - 50_000, "end_ms": end}
        passes = [ended | {"critical_end_s": 40.0}]
        passes += [ended | {"pass_id": f"{left} refused {number}", "start_ms": end} for number in range(refused)]
        for number, row in enumerate(passes):
            store.redis.xadd(store.key("probe", "tick:passes"), {"record": json.dumps(row)}, id=f"{end}-{number}")
    read, turns = store.redis.xrevrange, itertools.count(1)

    def answered(*args: Any, **bounds: Any) -> Any:
        if next(turns) % (late + 1):
            raise Late
        return read(*args, **bounds)

    store.redis.xrevrange = answered
    return store


@pytest.mark.feature("tick-step-starvation")
@pytest.mark.parametrize(
    ("calls", "layout", "expected"),
    [
        ([900, 201, 23, 200, 23], {}, True),
        ([23, 23, 23, 23, 23], {"newer": 400}, True),
        ([23, 23, 201, 23, 23], {}, False),
        ([23, 23, 23, 23, 201], {}, False),
        ([23, 23, 23, None, 23], {}, False),
        ([23, 23, 23, 23], {}, False),
        ([23, 23, 23, 23, 23], {"lead_ms": 31_000}, True),
        ([23, 23, 23, 23, 23], {"refused": 3}, True),
        ([201, 201, 201, 23, 23, 23, 23, 23, 23], {}, True),
        ([23, 23, 23, None, 23], {"refused": 3}, False),
        ([23, 23, 23, 23, 23], {"late": 3}, True),
        ([23, 23, 23, 23, 201], {"late": 3}, False),
        ([23, 23, 23, 23, 23], {"late": 4}, False),
        ([23, 23, 23, 23, 23], {"ago_s": 3700}, False),
        ([], {}, False),
    ],
)
def test_the_step_starvation_check_refuses_a_costly_round_after_the_first_two_and_too_few_or_old_rounds(
    calls: list[int | None], layout: dict[str, int], expected: bool
) -> None:
    with patch.object(stores, "connect", return_value=starvation_store(calls, **layout)):
        assert fresh_proof._observe("step-starvation-rounds") is expected


def join_report_store(ages_ms: list[int | None]) -> RedisStore:
    """A store whose own hive's join report table holds one row per age, ended that long ago, or open for None."""
    from scripts.hive import join_report
    from scripts.swarm.commands import hive_id
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    now = int(time.time() * 1000)
    for number, age in enumerate(ages_ms):
        row = {"execution_id": f"e{number}"} | ({} if age is None else {"ended_at": now - age})
        store.redis.hset(join_report.key(hive_id()), f"e{number}", json.dumps(row))
    return store


@pytest.mark.feature("hive-beat-reads-open-join-reports")
@pytest.mark.parametrize(
    ("ages_ms", "expected"),
    [
        ([None, None], True),
        ([None, 5_000], True),
        ([None, 90_000], False),
        ([], False),
    ],
)
def test_the_open_join_reports_check_refuses_an_old_ended_row_and_an_empty_table(
    ages_ms: list[int | None], expected: bool
) -> None:
    with patch.object(stores, "connect", return_value=join_report_store(ages_ms)):
        assert fresh_proof.CHECKS["join-reports-open-only"]() is expected


@pytest.mark.feature("fix-class-flags-in-task-specs")
def test_the_fix_check_names_check_fails_once_the_command_loses_a_name_or_a_skill_copies_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm_ledger import ledger

    check = fresh_proof.CHECKS["fix-check-names-command"]
    assert check()
    with patch.object(ledger, "fresh_checks_command", lambda args: print("fast-to-dev-rule")):
        assert not check()
    named = "`agentihooks api --slug <slug> --as <name> fresh-checks`"
    roles = tmp_path / "profiles/package/roles"
    skills = [roles / role / f".claude/skills/swarm-{role}/SKILL.md" for role in ("master", "planner")]
    for skill in skills:
        skill.parent.mkdir(parents=True)
        skill.write_text(named)
    monkeypatch.setattr(fresh_proof, "SOURCE", tmp_path)
    assert check()
    for skill in skills:
        for wrong in ("no command", f"{named} `fast-to-dev-rule`"):
            skill.write_text(wrong)
            assert not check()
        skill.write_text(named)


@pytest.mark.feature("swarm-fix-fresh-session-proof")
@pytest.mark.parametrize("answer", [True, False])
def test_the_unloaded_repository_check_fails_once_every_fix_waits_or_none_does(
    monkeypatch: pytest.MonkeyPatch, answer: bool
) -> None:
    check = fresh_proof.CHECKS["unloaded-repo-fix-closes"]
    assert check()

    def unloaded(redis: Any, url: str) -> bool:
        return answer

    monkeypatch.setattr(fresh_proof, "_unloaded", unloaded)
    assert not check()


@pytest.mark.feature("login-folder-current")
def test_the_login_folder_check_fails_once_the_session_reads_a_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks import config

    check = fresh_proof.CHECKS["login-folder-current"]
    assert check()
    home = tmp_path / "claude-ai" / "s_1" / "claude"
    home.mkdir(parents=True)
    (home / "CLAUDE.md").write_text("old text")
    monkeypatch.setattr(config, "AGENTIHOOKS_HOME", tmp_path)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "s-1")
    assert not check()


@pytest.mark.feature("monitor-answers-stored-reading")
def test_the_monitor_check_fails_once_the_route_waits_for_the_read_or_drops_the_age() -> None:
    from scripts.swarm_ledger.api import monitor

    answer = monitor.Readings.answer

    def waits(readings: monitor.Readings, read: Callable[[], dict[str, Any]]) -> tuple[dict[str, Any], int]:
        age_ms = answer(readings, read)[1]
        return read(), age_ms

    def ageless(readings: monitor.Readings, read: Callable[[], dict[str, Any]]) -> tuple[dict[str, Any], int]:
        return answer(readings, read)[0], 0

    def rereads(readings: monitor.Readings, read: Callable[[], dict[str, Any]]) -> tuple[dict[str, Any], int]:
        data, age_ms = answer(readings, read)
        if age_ms > monitor.EVERY_S * 1000:
            monitor.Thread(target=read, daemon=True).start()
        return data, age_ms

    check = fresh_proof.CHECKS["monitor-stored-reading"]
    assert check()
    for wrong in (waits, ageless, rereads):
        with patch.object(monitor.Readings, "answer", wrong):
            assert not check()


@pytest.mark.feature("delivery-queue-admission")
def test_the_size_cap_check_fails_once_the_reported_count_judges_or_no_count_refuses() -> None:
    from scripts.swarm import merge_queue

    check = fresh_proof.CHECKS["size-cap-current-dev"]
    assert check()
    with patch.object(merge_queue, "current_files", lambda raw, run: raw["changedFiles"]):
        assert not check()
    with patch.object(merge_queue, "current_files", lambda raw, run: 3):
        assert not check()


@pytest.mark.feature("hives-follow-one-dev-chart")
def test_the_lost_hive_check_fails_once_a_failed_sync_frees_the_lease_of_a_hive_that_is_down() -> None:
    from scripts.hive import rollout

    def frees(api: Any, namespace: str, name: str, owner: str, *_: object) -> None:
        lease = api.request("GET", rollout.lease_path(namespace, name))
        lease["spec"]["holderIdentity"] = ""
        api.request("PUT", rollout.lease_path(namespace, name), lease)

    check = fresh_proof.CHECKS["lost-hive-keeps-lease"]
    assert check()
    for wrong in (frees, lambda *_: None):
        with patch.object(rollout, "abandon", wrong):
            assert not check()


@pytest.mark.feature("profile-missing-skill-live-render")
@pytest.mark.parametrize("fault", ["", "refused", "silent", "no instruction file", "still named"])
def test_the_missing_skill_check_fails_once_the_home_is_refused_unfinished_or_unreported(fault: str) -> None:
    real = subprocess.run

    def run(command: list[str], env: dict[str, str], **options: Any) -> subprocess.CompletedProcess[str]:
        done = real(command, env=env, **options)
        persona = Path(env["AGENTIHOOKS_HOME"]) / "profiles" / "master" / "claude" / "CLAUDE.md"
        if fault == "refused":
            done.returncode = 1
        elif fault == "silent":
            done.stderr = ""
        elif fault == "no instruction file":
            persona.unlink()
        elif fault == "still named":
            persona.write_text(f"{persona.read_text()}\n/skill-nobody-ships\n")
        return done

    with patch.object(fresh_checks.subprocess, "run", run):
        assert fresh_proof.CHECKS["missing-skill-home"]() is not bool(fault)


@pytest.mark.feature("package-fastmcp-doctrine")
@pytest.mark.parametrize(
    "lost",
    [
        "",
        "doctrine.yaml",
        "manifestos/FASTMCP-MANIFESTO.md",
        "skills/fastmcp-build/SKILL.md",
        "skills/fastmcp-build/templates/server.py",
        "templates/handoff.md",
    ],
)
def test_the_fastmcp_content_check_fails_once_the_package_lost_a_file(tmp_path: Path, lost: str) -> None:
    package = tmp_path / "package"
    shutil.copytree(sidecar.PACKAGE, package, ignore=shutil.ignore_patterns("__pycache__"))
    if lost:
        (package / lost).unlink()

    assert fresh_checks.package_fastmcp_doctrine(package) is not bool(lost)


@pytest.mark.feature("package-fastmcp-doctrine")
def test_the_fastmcp_content_check_reads_the_package_with_no_store_and_no_login(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in [name for name in os.environ if name.startswith(("AGENTIHOOKS_", "AH_", "CLAUDE_"))]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("HOME", str(tmp_path))
    with patch.object(stores, "redis_client", side_effect=AssertionError("the check opened the store")):
        assert fresh_proof.CHECKS["package-fastmcp-doctrine"]()


@pytest.mark.feature("refresh-job-ends-itself")
@pytest.mark.parametrize("fault", ["", "never ends", "ends well", "no step", "no stack", "slow line"])
def test_the_refresh_job_check_fails_once_the_job_hangs_or_logs_too_little_or_blanks_are_slow(fault: str) -> None:
    from scripts.doctor import ci_read

    real = subprocess.run
    unbounded = re.compile(ci_read.TEST.pattern.replace(r"(?<!\s)", ""))

    def run(command: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        if fault == "never ends":
            raise subprocess.TimeoutExpired(command, 60)
        done = real(command, **options)
        if fault == "ends well":
            done.returncode = 0
        elif fault == "no step":
            done.stderr = done.stderr.replace("probe: step hung started\n", "")
        elif fault == "no stack":
            done.stderr = done.stderr.replace("in never_returns\n", "")
        return done

    with (
        patch.object(fresh_checks.subprocess, "run", run),
        patch.object(ci_read, "TEST", unbounded if fault == "slow line" else ci_read.TEST),
    ):
        assert fresh_proof.CHECKS["refresh-job-ends-itself"]() is not bool(fault)


@pytest.mark.feature("refresh-job-no-checkout")
@pytest.mark.parametrize("fault", ["", "settings unread", "gh in a folder", "port in a folder"])
def test_the_no_checkout_check_fails_once_a_step_reads_through_a_folder(fault: str) -> None:
    from scripts.swarm import github_reads, release_wait, stack

    def unread(config: object) -> str:
        return ""

    def folder(repo: str) -> dict[str, str]:
        return {"cwd": repo}

    def checkout(repo: str) -> Any:
        return SimpleNamespace(repository=repo, root=Path("/gone"))

    with (
        patch.object(release_wait, "repository", unread if fault == "settings unread" else release_wait.repository),
        patch.object(github_reads, "location", folder if fault == "gh in a folder" else github_reads.location),
        patch.object(
            stack, "located_source_control", checkout if fault == "port in a folder" else stack.located_source_control
        ),
    ):
        assert fresh_proof.CHECKS["refresh-job-no-checkout"]() is not bool(fault)


@pytest.mark.feature("drill-work-ledger")
@pytest.mark.parametrize("fault", ["", "one page", "no total", "no entry"])
def test_the_work_sources_check_fails_once_a_page_or_an_entry_is_lost_or_a_missing_total_passes(fault: str) -> None:
    from scripts.drills import work_sources

    real, items = work_sources.listed, work_sources.inbox_items

    async def listed(js: Any, stream: str, wanted: str) -> tuple[dict[str, int], int]:
        try:
            found, last = await real(js, stream, wanted)
        except KeyError:
            if fault == "no total":
                return {"one": 1}, 3
            raise
        return ({"one": 1} if fault == "one page" else found), last

    def inbox_items(redis: Any, hives: set[str]) -> list[dict[str, str]]:
        return [] if fault == "no entry" else items(redis, hives)

    with patch.object(work_sources, "listed", listed), patch.object(work_sources, "inbox_items", inbox_items):
        assert fresh_proof.CHECKS["work-sources-read"]() is not bool(fault)


@pytest.mark.feature("hive-image-one-version-record")
@pytest.mark.parametrize(
    ("versions", "quiet", "shown"),
    [
        (("2.17.1582", "2.17.1581", "2.17.1.dev9766+g377961d70"), "", True),
        (("2.17.1582.dev808", "2.17.1581"), "", True),
        (("2.17.1582.dev807", "2.17.1582.dev757"), "", False),
        (("2.17.1581",), "", False),
        (("2.17.1582", "0.0.0"), "", False),
        (("2.17.1582", "2.17.1581"), "2.17.1582", False),
        (("unknown", ""), "", False),
        ((), "", False),
    ],
)
def test_the_hive_release_check_needs_a_live_hive_past_the_last_image_with_two_records(
    versions: tuple[str, ...], quiet: str, shown: bool
) -> None:
    from scripts.hive import registry
    from scripts.swarm import store

    now_ms = int(time.time() * 1000)
    records = [{"version": version, "heartbeat_at": 1 if version == quiet else now_ms} for version in versions]
    with patch.object(store, "redis_client"), patch.object(registry, "hives", return_value=records):
        assert fresh_proof.CHECKS["hive-image-release"]() is shown


@pytest.mark.feature("swarm-fix-fresh-session-proof")
@pytest.mark.parametrize("asks", [False, True])
def test_the_thread_patch_scan_check_fails_once_a_scan_asks_for_the_version(asks: bool) -> None:
    from scripts import ci_thread_patches

    given = [part for part in ci_thread_patches.command("rule") if not asks or part != "--disable-version-check"]
    with patch.object(ci_thread_patches, "command", return_value=given):
        assert fresh_proof.CHECKS["thread-patch-scan-offline"]() is not asks


@pytest.mark.feature("ledger-writer-loaded-before-it-answers")
@pytest.mark.parametrize("fault", ["", "socket first", "ends on an empty store", "never answers"])
def test_the_warm_writer_check_needs_a_writer_that_loads_before_it_answers(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from scripts.swarm_ledger import warm_writer

    serve = warm_writer.serve

    def socket_first(where: Path, stopped: threading.Event) -> int:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            listener.bind(str(where))
            listener.listen(4)
            closing, ready = os.pipe()
            os.close(closing)
            return serve(where, stopped, ready=ready)

    if fault == "socket first":
        monkeypatch.setattr(warm_writer, "serve", socket_first)
    elif fault == "ends on an empty store":
        monkeypatch.setattr(warm_writer, "load_saved", lambda repository: repository.missing)
    elif fault == "never answers":
        monkeypatch.setattr(warm_writer, "bound", lambda where, taking: None)
    assert fresh_proof._observe("warm-writer-loads-first") is not bool(fault)


@pytest.mark.feature("seat-launch-lines-kept")
@pytest.mark.parametrize("fault", ["", "removed before the work", "removed before the pass took it", "never removed"])
def test_the_launch_lines_check_needs_a_line_kept_until_its_step_returned_and_reported_once(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from scripts.swarm import launch_lines

    def faulty(store: Any, slug: str, lane: str, work: Callable[[], list[str]]) -> list[str]:
        queue = launch_lines.results_key(store, slug, lane)
        entries = store.redis.lrange(queue, 0, -1)
        if fault == "removed before the work":
            store.redis.ltrim(queue, len(entries), -1)
        actions = [*(line for entry in entries for line in json.loads(entry)), *work()]
        if fault == "removed before the pass took it":
            store.redis.ltrim(queue, len(entries), -1)
        return actions

    if fault:
        monkeypatch.setattr(launch_lines, "reporting", faulty)
    assert fresh_proof._observe("seat-launch-lines-kept") is not bool(fault)


@pytest.mark.feature("memory-packs-and-lessons-read-by-owner")
@pytest.mark.parametrize("kept", [None, '["probe/a"]', '["probe/c"]'])
def test_the_memory_packs_check_fails_once_an_owner_is_forgotten_or_nobody_can_read(
    monkeypatch: pytest.MonkeyPatch, kept: str | None
) -> None:
    from hooks.memory import revocation

    if kept is not None:
        monkeypatch.setattr(revocation, "_owners", lambda sessions: kept)
    assert fresh_proof.CHECKS["memory-packs-by-owner"]() is (kept is None)


@pytest.mark.feature("changed-tests-run-without-reruns")
@pytest.mark.parametrize("fault", ["", "one file at a time", "a test left out"])
def test_the_changed_tests_check_needs_the_whole_list_from_one_fetch(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from scripts.ci_mutation import scope

    listed = scope.branch_tests

    def alone(root: Path, base: str, head: str) -> tuple[str, ...]:
        for number in range(3):
            scope.blob(root, base, f"tests/test_{number}.py")
        return listed(root, base, head)

    if fault == "one file at a time":
        monkeypatch.setattr(scope, "branch_tests", alone)
    elif fault == "a test left out":
        monkeypatch.setattr(scope, "branch_tests", lambda *args: listed(*args)[1:])
    assert fresh_proof._observe("changed-tests-one-fetch") is not bool(fault)


@pytest.mark.feature("doctor-dev-workflow-no-checkout")
@pytest.mark.parametrize("fault", ["", "settings unread", "gh in a folder", "failed read passes"])
def test_the_doctor_workflow_check_fails_once_the_read_needs_a_folder_or_a_failed_read_passes(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from scripts.doctor import ci_read
    from scripts.swarm import github_reads, release_wait

    rows = ci_read._repo_rows

    def unread(config: object) -> str:
        return ""

    def folder(repo: str) -> dict[str, str]:
        return {"cwd": repo}

    def swallowed(*args: Any) -> list[dict[str, Any]]:
        try:
            return rows(*args)
        except subprocess.CalledProcessError:
            return []

    if fault == "settings unread":
        monkeypatch.setattr(release_wait, "repository", unread)
    elif fault == "gh in a folder":
        monkeypatch.setattr(github_reads, "location", folder)
    elif fault == "failed read passes":
        monkeypatch.setattr(ci_read, "_repo_rows", swallowed)
    assert fresh_proof.CHECKS["doctor-dev-workflow-no-checkout"]() is not bool(fault)


@pytest.mark.feature("swarm-fix-fresh-session-proof")
@pytest.mark.parametrize("fault", ["", "start not kept", "never tried again"])
def test_the_late_receipt_check_needs_a_kept_start_and_a_later_try(monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    from hooks.context import fresh_receipt

    if fault == "start not kept":
        monkeypatch.setattr(fresh_receipt, "_keep", lambda session, started_ms: None)
    elif fault == "never tried again":
        monkeypatch.setattr(fresh_receipt, "retry", lambda payload: None)
    assert fresh_proof._observe("late-store-receipt") is not bool(fault)


@pytest.mark.feature("hive-refresh-names-its-pod")
@pytest.mark.parametrize("sent", [None, {}, {"member": "always"}])
def test_the_hive_request_check_fails_once_a_pod_is_never_or_always_named(
    monkeypatch: pytest.MonkeyPatch, sent: dict[str, str] | None
) -> None:
    from scripts.hive import pod_identity

    if sent is not None:
        monkeypatch.setattr(pod_identity, "own", lambda environ: sent)
    assert fresh_proof._observe("hive-request-names-pod") is (sent is None)


@pytest.mark.feature("hive-two-pods-remove-and-rename")
@pytest.mark.parametrize("fault", ["", "exact name only", "own name ignored"])
def test_the_pod_terminal_check_fails_once_a_pod_is_missed_or_another_hive_is_reached(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from scripts.feature_checks import hive_pod_terminals
    from scripts.hive import machine

    if fault == "exact name only":
        monkeypatch.setattr(machine, "terminal_hive", lambda label, own: label)
    elif fault == "own name ignored":
        monkeypatch.setattr(machine, "terminal_hive", lambda label, own: machine.pod_hive(label) or label)
    assert hive_pod_terminals.probe() is not bool(fault)
    assert fresh_proof._observe("hive-pod-terminals")


@pytest.mark.feature("hive-compare-required-refusal")
@pytest.mark.parametrize("fault", ["", "message lost", "error escapes"])
def test_the_compare_refusal_check_fails_once_the_one_line_is_lost(monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    from scripts.feature_checks import hive_compare_refusal
    from scripts.hive import cli, scope

    if fault == "message lost":
        monkeypatch.setattr(cli, "_compare", lambda base, required, sections: 1)
    elif fault == "error escapes":
        monkeypatch.setattr(cli, "_compare", lambda base, required, sections: len(scope.members(cli.redis_client())))
    assert hive_compare_refusal.probe() is not bool(fault)
    assert fresh_proof._observe("hive-compare-refusal")


@pytest.mark.feature("bundle-skill-round-words")
@pytest.mark.parametrize(
    ("path", "text", "expected"),
    [
        (".claude/skills/trim/reference/levers.md", "What stayed after three passes.", True),
        (".claude/skills/trim/reference/levers.md", "What stayed after three rounds.", False),
        (".codex/skills/trim/agents/openai.yaml", "prompt: Merge after\n  two rounds.", False),
        ("profiles/master/.claude/skills/trim/evals/evals.json", '["After Three Rounds"]', False),
        ("profiles/master/.codex/skills/trim/SKILL.md", "Merge after two rounds.", False),
        ("docs/history.md", "Merged after two rounds.", True),
    ],
)
def test_the_skill_words_check_fails_once_a_bundle_skill_tells_of_review_rounds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str, text: str, expected: bool
) -> None:
    clean, told = tmp_path / ".claude/skills/clean/SKILL.md", tmp_path / path
    for file, words in ((clean, "Land on dev at once."), (told, text)):
        file.parent.mkdir(parents=True)
        file.write_text(words)
    monkeypatch.setattr(profile_chain, "read_state", lambda: {"bundle": {"path": str(tmp_path)}})
    assert fresh_proof.CHECKS["bundle-skill-round-words"]() is expected


@pytest.mark.feature("bundle-skill-round-words")
def test_the_skill_words_check_fails_without_a_bundle_or_a_skill_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.feature_checks import bundle_skill_words

    state: dict[str, Any] = {}
    monkeypatch.delenv("AGENTIHOOKS_BUNDLE_PATH", raising=False)
    monkeypatch.setattr(profile_chain, "read_state", lambda: state)
    check = bundle_skill_words.free_of_rounds
    assert check() is False
    state["bundle"] = {"path": str(tmp_path)}
    assert check() is False
    monkeypatch.setenv("AGENTIHOOKS_BUNDLE_PATH", str(tmp_path))
    state.clear()
    (tmp_path / ".claude/skills/clean").mkdir(parents=True)
    (tmp_path / ".claude/skills/clean/SKILL.md").write_text("Land on dev at once.")
    assert check() is True


def review_keyword_guard(bundle: Path, rule: str = "keyword") -> Path:
    """Give the bundle a review keyword guard that refuses a command when rule holds for it."""
    guard = bundle / ".claude/conditions/pre-bash.gh-review_keyword_guard.py"
    guard.parent.mkdir(parents=True, exist_ok=True)
    guard.write_text(
        "import json, sys\n"
        "from pathlib import Path\n"
        "payload = json.load(sys.stdin)\n"
        "command = payload['tool_input']['command']\n"
        "files = [path.read_text() for path in Path(payload['cwd']).glob('*.graphql') if path.name in command]\n"
        "keyword = '[READY-FOR-REWORK]' in command + ''.join(files)\n"
        f"sys.exit(2 if {rule} else 0)\n"
    )
    return guard


@pytest.mark.feature("review-keyword-refused")
@pytest.mark.parametrize(
    ("rule", "expected"),
    [
        ("keyword", True),
        ("keyword and 'graphql' in command", False),
        ("keyword and 'graphql' not in command", False),
        ("keyword and chr(92) not in command", False),
        ("keyword and not files", False),
        ("keyword and 'Q=' not in command", False),
        ("True", False),
        ("missing", False),
    ],
)
def test_the_review_keyword_check_fails_once_the_guard_misses_a_form_or_refuses_a_plain_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rule: str, expected: bool
) -> None:
    from scripts.feature_checks import review_keyword_refused

    guard = review_keyword_guard(tmp_path, rule)
    state: dict[str, Any] = {"bundle": {"path": str(tmp_path)}}
    monkeypatch.delenv("AGENTIHOOKS_BUNDLE_PATH", raising=False)
    monkeypatch.setattr(profile_chain, "read_state", lambda: state)
    check = review_keyword_refused.refused
    assert fresh_proof.CHECKS["review-keyword-refused"] is check
    assert check() is expected
    guard.unlink()
    assert check() is False
    state.clear()
    assert check() is False


@pytest.mark.feature("codex-pump-bound-thread")
def test_the_bound_thread_check_passes_for_the_installed_pump() -> None:
    from scripts.feature_checks.registered import codex_pump_bound_thread
    from scripts.swarm import fresh_checks

    assert fresh_proof.CHECKS["codex-pump-bound-thread"] is codex_pump_bound_thread.check
    assert fresh_checks.codex_pump_bound_thread()


@pytest.mark.feature("codex-pump-bound-thread")
def test_the_bound_thread_check_fails_when_the_listener_filter_is_removed() -> None:
    from scripts.inbox.codex import Pump

    start = Pump.start

    def unfiltered(pump: Pump) -> None:
        start(pump)
        pump.binding.connection.listener = pump.state.observe

    with patch.object(Pump, "start", unfiltered):
        assert not fresh_proof.CHECKS["codex-pump-bound-thread"]()


@pytest.mark.feature("shared-units-untouched-from-worktree")
def test_the_hive_install_check_fails_once_a_worktree_writes_the_services_or_a_main_checkout_does_not() -> None:
    from scripts.feature_checks import hive_install_worktree
    from scripts.swarm import timer

    check = hive_install_worktree.left_alone
    assert fresh_proof.CHECKS["hive-install-from-worktree"] is check
    assert check()
    for refusal in ("", "refused"):
        with patch.object(timer, "worktree_run", return_value=refusal):
            assert not check()


@pytest.mark.feature("kept-placing-steps-first-on-the-placement-worker")
@pytest.mark.parametrize(("flag", "value"), [("kept", False), ("placing", False)])
def test_the_placing_steps_check_fails_once_expert_seats_is_not_kept_or_not_placing(flag: str, value: bool) -> None:
    from scripts.feature_checks.registered import placing_steps_kept
    from scripts.tick import registry

    expert = next(step for step in registry.steps() if step.name == "expert seats")
    check = placing_steps_kept.check
    assert fresh_proof.CHECKS["placing-steps-kept"] is check
    assert check()
    with patch.object(expert, flag, value):
        assert not check()
