import errno
import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.swarm.client_class import client_class


def test_redis_probes_use_disposable_claim_and_verdict_fields():
    from scripts.hive import join_checks
    from scripts.swarm.store import RedisStore
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    store = RedisStore(redis)
    redis.set(store.key("sw", "claim", "real"), "owner")
    redis.hset(store.key("sw", "findings"), "real", "verdict")
    assert join_checks.redis_checks(redis, "sw", "execution") == {
        "redis_claim": True,
        "redis_release": True,
        "redis_status": True,
        "redis_verdict": True,
    }
    assert redis.get(store.key("sw", "claim", "real")) == "owner"
    assert redis.hgetall(store.key("sw", "findings")) == {"real": "verdict"}
    assert list(redis.scan_iter(match=store.key("sw", "claim", "join-check-execution*"))) == []


def test_cheap_checks_require_rendered_profile_settings_transcript_and_pane(tmp_path, monkeypatch):
    from scripts.hive import join_checks
    from scripts.swarm import runtime
    from tests.store_double import StoreDouble

    home = tmp_path / "home"
    home.mkdir()
    (home / ".agentihooks-render.json").write_text(json.dumps({"chain": ["engineer"], "overlays": []}))
    monkeypatch.setattr(runtime, "herdr_call", lambda args: {"panes": [{"pane_id": "pane"}]})
    monkeypatch.setattr(join_checks, "settings_ready", lambda context: True)
    context = {
        "home": str(home),
        "harness": "claude",
        "profile": "engineer",
        "pane": "pane",
        "transcript_dir": str(tmp_path),
    }
    before = sorted(p.name for p in tmp_path.iterdir())
    report = {"context": context, "slug": "sw", "execution_id": "execution", "started_at": 1000}
    checks = join_checks.cheap(StoreDouble(), report)
    assert checks["profile"] is True
    assert checks["settings"] is True
    assert checks["transcript"] is True
    assert checks["pane"] is True
    assert checks["started_at"] is True
    assert checks["brain"] is False
    assert sorted(p.name for p in tmp_path.iterdir()) == before


def test_command_checks_suppress_output_and_fail_on_refusal(monkeypatch):
    from scripts.hive import join_checks

    monkeypatch.setenv("HIVE_GITHUB_AUTH_MODE", "token")
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return SimpleNamespace(returncode=1)

    monkeypatch.setattr(join_checks.subprocess, "run", run)
    assert join_checks.github_ready() is False
    assert calls[0][0] == ["gh", "api", "user", "--silent"]
    assert calls[0][1]["stdout"] == join_checks.subprocess.DEVNULL
    assert calls[0][1]["stderr"] == join_checks.subprocess.DEVNULL
    assert calls[0][1]["timeout"] == 15
    assert calls[0][1]["check"] is False


@pytest.mark.parametrize("exception", [OSError("offline"), TimeoutError("late")])
def test_a_probe_exception_becomes_a_failed_check(exception):
    from scripts.hive import join_checks

    def probe():
        raise exception

    assert join_checks.checked(probe) is False


@pytest.mark.parametrize("mode", [None, "app"])
def test_github_app_credentials_are_checked_as_an_installation(monkeypatch, mode):
    from scripts.hive import join_checks

    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "member")
    if mode is None:
        monkeypatch.delenv("HIVE_GITHUB_AUTH_MODE", raising=False)
    else:
        monkeypatch.setenv("HIVE_GITHUB_AUTH_MODE", mode)
    calls = []
    monkeypatch.setattr(
        join_checks.subprocess, "run", lambda argv, **kwargs: calls.append(argv) or SimpleNamespace(returncode=0)
    )
    assert join_checks.github_ready() is True
    assert calls == [["gh", "api", "installation/repositories", "--silent"]]


@pytest.mark.feature("root-hive-github-user-login")
def test_root_hive_without_an_auth_mode_checks_github_as_its_user_login(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.hive import join_checks

    monkeypatch.delenv("AGENTIHOOKS_HIVE_ID", raising=False)
    monkeypatch.delenv("HIVE_GITHUB_AUTH_MODE", raising=False)
    calls: list[list[str]] = []
    monkeypatch.setattr(
        join_checks.subprocess, "run", lambda argv, **kwargs: calls.append(argv) or SimpleNamespace(returncode=0)
    )
    assert join_checks.github_ready() is True
    assert calls == [["gh", "api", "user", "--silent"]]


@pytest.mark.feature("root-hive-github-user-login")
def test_a_member_with_a_token_auth_mode_checks_github_as_its_user(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.hive import join_checks

    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "member")
    monkeypatch.setenv("HIVE_GITHUB_AUTH_MODE", "token")
    calls: list[list[str]] = []
    monkeypatch.setattr(
        join_checks.subprocess, "run", lambda argv, **kwargs: calls.append(argv) or SimpleNamespace(returncode=0)
    )
    assert join_checks.github_ready() is True
    assert calls == [["gh", "api", "user", "--silent"]]


@pytest.mark.feature("join-check-small-read")
def test_the_status_probe_reads_the_last_tick_activity_and_the_verdict_probe_only_its_field() -> None:
    from scripts.hive import join_checks
    from scripts.swarm.store import RedisStore
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    store = RedisStore(redis)
    names = ("last-tick-activity", "published", "agents", "findings")
    activity, published, agents, findings = (store.key("sw", name) for name in names)
    touched: list[tuple[object, ...]] = []

    def recorded(*command: object) -> None:
        if len(command) > 1 and command[1] in (activity, published, agents, findings):
            touched.append(command[:3])

    redis.server.on_command = recorded
    checks = join_checks.redis_checks(redis, "sw", "execution")
    assert checks["redis_status"] is True
    assert checks["redis_verdict"] is True
    field = "join-check-execution"
    assert touched == [
        ("GET", activity),
        ("HSET", findings, field),
        ("HGET", findings, field),
        ("HDEL", findings, field),
    ]


@pytest.mark.feature("join-check-small-read")
def test_the_store_checks_receive_under_ten_kilobytes_of_a_large_swarm(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.hive import join_checks
    from scripts.swarm.store import RedisStore
    from tests.store_double import StoreDouble

    redis: Any = StoreDouble()
    store = RedisStore(redis)
    redis.set(store.key("sw", "published"), "x" * 4_000_000)
    redis.hset(store.key("sw", "agents"), mapping={f"agent-{number}": "x" * 1_000 for number in range(50)})
    redis.set(store.key("sw", "last-tick-activity"), 1_798_133_650_433)
    answer = redis._one
    received: list[int] = []

    def sized(call: Any) -> Any:
        found = answer(call)
        received.append(len(str(found)))
        return found

    monkeypatch.setattr(redis, "_one", sized)
    checks = join_checks.redis_checks(redis, "sw", "execution")
    assert checks["redis_status"] is True
    assert 13 <= sum(received) < 10_000


def test_claim_probe_takes_a_one_minute_lease(monkeypatch):
    from scripts.hive import join_checks
    from scripts.swarm.store import RedisStore
    from tests.store_double import StoreDouble

    leases = []
    original = RedisStore.claim
    monkeypatch.setattr(RedisStore, "claim", lambda self, *args: leases.append(args) or original(self, *args))
    assert join_checks.redis_checks(StoreDouble(), "sw", "execution")["redis_claim"] is True
    assert leases == [("sw", "join-check-execution", "execution", 60_000)]


def test_cheap_checks_pass_their_context_and_read_the_brain_overlay(tmp_path, monkeypatch):
    from scripts.hive import join_checks
    from scripts.swarm import runtime
    from tests.store_double import StoreDouble

    home = tmp_path / "home"
    home.mkdir()
    (home / ".agentihooks-render.json").write_text(json.dumps({"chain": ["engineer"], "overlays": ["brain"]}))
    listed, seen = [], []
    monkeypatch.setattr(runtime, "herdr_call", lambda args: listed.append(args) or {"panes": [{"pane_id": "other"}]})
    monkeypatch.setattr(join_checks, "settings_ready", lambda context: seen.append(context) or True)
    context = {"home": str(home), "harness": "claude", "profile": "engineer", "pane": "pane", "transcript_dir": ""}
    report = {"context": context, "slug": "sw", "execution_id": "execution", "started_at": 1}
    checks = join_checks.cheap(StoreDouble(), report)
    assert checks["brain"] is True
    assert checks["started_at"] is True
    assert checks["pane"] is False
    assert seen == [context]
    assert listed == [["pane", "list"]]


def test_shared_login_join_checks_use_each_holders_chain_and_brain(tmp_path, monkeypatch):
    from scripts import master_claude_login as login
    from scripts.hive import join_checks
    from tests.store_double import StoreDouble

    home = tmp_path / "login" / "claude"
    home.mkdir(parents=True)
    (home / ".agentihooks-render.json").write_text(json.dumps({"chain": ["rig-base"], "overlays": []}))
    (home.parent / login.RENDERS).write_text(
        json.dumps(
            {
                "master@rig-1": {"chain": ["rig-base"], "overlays": []},
                "master@doctor-1": {"chain": ["doctor-base", "brain"], "overlays": ["brain"]},
            }
        )
    )
    monkeypatch.setattr(join_checks, "redis_checks", lambda *_: {})
    monkeypatch.setattr(join_checks, "settings_ready", lambda *_: True)
    monkeypatch.setattr(join_checks, "pane_ready", lambda *_: True)
    for slug, expected_brain in (("doctor", True), ("rig", False)):
        report = {
            "agent": f"master@{slug}-1",
            "slug": slug,
            "execution_id": "execution",
            "started_at": 1,
            "context": {"home": str(home), "profile": f"{slug}-base", "transcript_dir": str(tmp_path), "pane": "pane"},
        }
        found = join_checks.cheap(StoreDouble(), report)
        assert (found["profile"], found["brain"]) == (True, expected_brain)


def test_settings_probe_reads_hooks_rendered_for_the_harness(monkeypatch, tmp_path):
    from scripts.hive import join_checks
    from scripts.swarm import live_binding

    seen = []
    monkeypatch.setattr(live_binding, "hooks", lambda home, harness: seen.append((home, harness)) or True)
    assert join_checks.settings_ready({"home": str(tmp_path), "harness": "codex"}) is True
    assert seen == [(tmp_path, "codex")]


@pytest.mark.feature("new-home-transcript")
def test_transcript_probe_passes_a_folder_claude_has_not_made_yet(tmp_path: Path) -> None:
    from scripts.hive import join_checks

    home = tmp_path / "home"
    home.mkdir()
    assert join_checks.transcript_ready(str(home)) is True
    assert join_checks.transcript_ready(str(home / "projects" / "session")) is True
    assert list(home.iterdir()) == []


@pytest.mark.feature("new-home-transcript")
@pytest.mark.parametrize("code", [errno.EACCES, errno.ENOSPC])
@pytest.mark.parametrize("below", ["", "projects/session"])
def test_transcript_probe_refuses_a_folder_that_takes_no_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, code: int, below: str
) -> None:
    from scripts.hive import join_checks

    home = tmp_path / "home"
    home.mkdir()
    tried: list[Path] = []

    def refuse(dir: str | Path) -> None:
        tried.append(Path(dir))
        raise OSError(code, os.strerror(code))

    monkeypatch.setattr(join_checks, "TemporaryFile", refuse)
    assert join_checks.checked(lambda: join_checks.transcript_ready(str(home / below))) is False
    assert tried == [home]


@pytest.mark.feature("new-home-transcript")
def test_transcript_probe_refuses_an_empty_path_a_file_and_a_broken_link(tmp_path: Path) -> None:
    from scripts.hive import join_checks

    (tmp_path / "file").touch()
    (tmp_path / "link").symlink_to(tmp_path / "gone")
    for folder in ("", str(tmp_path / "file" / "session"), str(tmp_path / "link" / "session")):
        assert join_checks.checked(lambda: join_checks.transcript_ready(folder)) is False


@pytest.mark.feature("new-home-transcript")
def test_the_new_home_check_fails_once_the_probe_refuses_a_new_home_or_passes_everything(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.feature_checks.new_home_transcript import passes_new_home
    from scripts.hive import join_checks

    def existing_only(folder: str) -> bool:
        return os.path.isdir(folder)

    def anything(folder: str) -> bool:
        return True

    assert passes_new_home()
    for wrong in (existing_only, anything):
        monkeypatch.setattr(join_checks, "transcript_ready", wrong)
        assert not passes_new_home()


@pytest.mark.parametrize("joined,written", [(False, False), (True, False), (False, True), (True, True)])
def test_ledger_checks_retry_only_unproven_capabilities(
    monkeypatch: pytest.MonkeyPatch, joined: bool, written: bool
) -> None:
    from types import SimpleNamespace

    from scripts.hive import join_checks
    from scripts.swarm import ledger_client

    calls = []

    def join(slug, name, role):
        assert (slug, name, role) == ("swarm", "engineer", "member")
        calls.append("join")

    def write(slug, ops):
        assert slug == "swarm"
        assert len(ops) == 1
        assert ops[0]["id"].startswith("ack-")
        assert {key: value for key, value in ops[0].items() if key != "id"} == {"op": "ack", "by": "engineer", "rev": 0}
        calls.append("write")
        return {"applied": True}

    monkeypatch.setattr(ledger_client, "LedgerClient", client_class(SimpleNamespace(join=join, _call=write)))
    report = {"slug": "swarm", "agent": "engineer", "checks": {"ledger_join": joined, "ledger_write": written}}
    assert join_checks.ledger_checks(report) == {"ledger_join": True, "ledger_write": True}
    assert calls == (["join"] if not joined else []) + (["write"] if not written else [])
