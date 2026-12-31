"""A stop of landings holds every landing on dev of its repositories until it ends, whoever started when."""

import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from hooks.context import blocker_window, prod_lockdown
from hooks.hook_manager import BlockAction
from scripts import seat_brief
from scripts.seat_brief import sources
from scripts.storage.errors import StoreRefused, StoreSilent
from scripts.swarm import cli, landing, landing_stop, merge_queue, panic, ready
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig, SwarmError

pytestmark = pytest.mark.unit

SLUG = "sw"
MASTER, SLAVE, LATE = "master@a1b2c3-0001", "slave@a1b2c3-0002", "engineer@a1b2c3-0009"
TASK = "t9"
OWN = "the-cloud-clockwork/agentihooks"
CORE = "the-cloud-clockwork/antoncore"
PULL = f"https://github.com/{CORE}/pull/3401"
REASON = "message server zero restarts"
NOW = 1_800_000_000_000
MINUTE = 60_000
BEGIN, END = "2027-01-15 08:00:00 UTC", "2027-01-15 08:05:00 UTC"
IDENTITY = ("AGENTIHOOKS_SWARM", "AGENTIHOOKS_AGENT_NAME", "AGENTIHOOKS_SWARM_TASK")


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    time = SimpleNamespace(now=NOW)
    monkeypatch.setattr(landing_stop, "now_ms", lambda: time.now)
    return time


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> RedisStore:
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    found = RedisStore(redis)
    found.create(SwarmConfig(SLUG, "/repo", max_eng=1, max_ci=1))
    found.put_agent(SLUG, AgentRecord(MASTER, "master", "", seat=f"master@{SLUG}", state="working"))
    found.put_agent(SLUG, AgentRecord(SLAVE, "slave", "", seat=f"slave@{SLUG}", state="working"))
    found.put_agent(SLUG, AgentRecord(LATE, "eng", TASK, seat=f"eng-9@{SLUG}", state="working"))
    monkeypatch.setattr("scripts.swarm.store.redis_client", lambda environ=None: redis)
    return found


@pytest.fixture
def late(monkeypatch: pytest.MonkeyPatch) -> None:
    """The session of an engineer the swarm launched after the stop was set."""
    for name, value in zip(IDENTITY, (SLUG, LATE, TASK), strict=True):
        monkeypatch.setenv(name, value)


@pytest.fixture
def unnamed(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in IDENTITY:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    root = tmp_path / "work"
    subprocess.run(["git", "init", "-q", "-b", "engineer-a1b2c3-0009", str(root)], check=True)
    url = f"https://github.com/{OWN}.git"
    subprocess.run(["git", "-C", str(root), "remote", "add", "origin", url], check=True)
    return root


def stop(store: RedisStore, *exempt: str, repositories: tuple[str, ...] = panic.REPOS) -> None:
    landing_stop.start(store.redis, landing_stop.Stop(repositories, NOW, NOW + 5 * MINUTE, REASON, SLAVE, exempt))


def typed(root: Path, command: str = "git push origin HEAD:dev") -> str | None:
    return blocker_window.checked(
        {"tool_name": "Bash", "tool_input": {"command": command}, "session_id": "late", "cwd": str(root)}
    )


@pytest.mark.feature("landing-stop")
def test_an_agent_started_after_the_stop_is_refused_with_the_reason_and_the_end(
    store: RedisStore, late: None, tree: Path
) -> None:
    stop(store)
    held = typed(tree) or ""
    assert all(word in held for word in (landing_stop.STOPPED, OWN, REASON, END, SLAVE))


@pytest.mark.feature("landing-stop")
@pytest.mark.parametrize(
    "command",
    [
        "git push origin HEAD:refs/heads/dev",
        "cd . && git push origin HEAD:dev",
        "git push origin --all",
        f"git push https://github.com/{OWN}.git HEAD:dev",
        f"gh api -X PUT repos/{CORE}/pulls/3401/merge",
        f"gh api --method=put /repos/{CORE}/pulls/3401/merge -f merge_method=squash",
        "gh api graphql -f query='mutation { mergePullRequest(input: {pullRequestId: \"x\"}) { clientMutationId } }'",
    ],
)
def test_every_way_to_land_on_dev_is_held(store: RedisStore, late: None, tree: Path, command: str) -> None:
    stop(store)
    assert landing_stop.STOPPED in (typed(tree, command) or "")


@pytest.mark.feature("landing-stop")
@pytest.mark.parametrize(
    "command",
    [
        "git push -u origin HEAD",
        "git push origin HEAD:engineer-a1b2c3-0009",
        "git push https://github.com/the-cloud-clockwork/other.git HEAD:dev",
        f"gh api repos/{CORE}/pulls/3401/merge",
        "git status",
    ],
)
def test_a_command_that_lands_nothing_there_goes_on(store: RedisStore, late: None, tree: Path, command: str) -> None:
    stop(store)
    assert typed(tree, command) is None


@pytest.mark.feature("landing-stop-own-branch")
@pytest.mark.parametrize("relative", [False, True])
def test_exact_reported_push_uses_the_tool_directory(store: RedisStore, late: None, tree: Path, relative: bool) -> None:
    primary = tree.parent / "primary"
    subprocess.run(["git", "init", "-q", "-b", "dev", str(primary)], check=True)
    subprocess.run(["git", "-C", str(primary), "remote", "add", "origin", f"https://github.com/{OWN}.git"], check=True)
    stop(store)
    workdir = "../work" if relative else str(tree)
    assert (
        blocker_window.checked(
            {
                "tool_name": "Bash",
                "tool_input": {"command": "git push origin HEAD", "workdir": workdir},
                "cwd": str(primary),
            }
        )
        is None
    )


@pytest.mark.feature("landing-stop-own-branch")
@pytest.mark.parametrize("destination", ["dev", "main", "master"])
def test_a_tool_directory_on_a_protected_branch_is_held(
    store: RedisStore, late: None, tree: Path, destination: str
) -> None:
    primary = tree.parent / "primary"
    subprocess.run(["git", "init", "-q", "-b", destination, str(primary)], check=True)
    subprocess.run(["git", "-C", str(primary), "remote", "add", "origin", f"https://github.com/{OWN}.git"], check=True)
    stop(store)
    reason = blocker_window.checked(
        {
            "tool_name": "Bash",
            "tool_input": {"command": "git push origin HEAD", "workdir": str(primary)},
            "cwd": str(tree),
        }
    )
    assert landing_stop.STOPPED in (reason or "")


@pytest.mark.feature("landing-stop-own-branch")
@pytest.mark.parametrize(
    "command",
    [
        "git push origin HEAD",
        "git push -u origin HEAD",
        "git push origin",
        "git push origin HEAD:engineer-a1b2c3-0009",
        "git push origin HEAD:refs/heads/engineer-a1b2c3-0009",
        "git push origin +HEAD:refs/heads/engineer-a1b2c3-0009",
        "git push origin --delete engineer-a1b2c3-0009",
        "git push origin -d engineer-a1b2c3-0009",
        "git push lab -o branch=engineer-a1b2c3-0009 HEAD",
        "git push lab --push-option=branch=engineer-a1b2c3-0009 HEAD",
        "git -C . push origin HEAD",
        "cd . && git push origin HEAD",
    ],
)
def test_a_proven_push_to_the_checked_out_branch_goes_on(
    store: RedisStore, late: None, tree: Path, command: str
) -> None:
    stop(store)
    assert typed(tree, command) is None


@pytest.mark.feature("landing-stop-own-branch")
@pytest.mark.parametrize(
    "command",
    [
        "git push origin HEAD:dev",
        "git push origin HEAD:main",
        "git push origin HEAD:master",
        "git push origin HEAD:refs/heads/main",
        "git push origin HEAD:refs/heads/master",
        "git push origin HEAD:engineer-a1b2c3-0009 HEAD:dev",
        "git push origin HEAD:engineer-a1b2c3-0009 HEAD:master",
        "git push origin --all",
        "git push origin --mirror",
        "git push origin :",
        "git push origin 'refs/heads/*:refs/heads/*'",
        "git push origin HEAD:$TARGET",
        "git push missing HEAD:dev",
        "git push $REMOTE HEAD",
        "git push origin HEAD:someone-else",
        "git push origin --delete dev",
        "git push origin --delete main",
        "git push origin --delete master",
        "git push origin -d dev",
        "git push origin -d main",
        "git push origin -d master",
        "git --git-dir .git push origin HEAD:dev",
        "git --git-dir .git push origin HEAD:$TARGET",
        "git --work-tree . push origin HEAD:master",
        "git --work-tree . push origin HEAD:$TARGET",
        "git -c remote.origin.mirror=true push origin HEAD",
        "git push --repo=unknown origin HEAD",
        "GIT_CONFIG_COUNT=1 git push origin HEAD",
        "git push lab -o branch=dev HEAD",
        "git push lab HEAD",
    ],
)
def test_protected_or_unreadable_push_destinations_are_held(
    store: RedisStore, late: None, tree: Path, command: str
) -> None:
    stop(store)
    assert landing_stop.STOPPED in (typed(tree, command) or "")


@pytest.mark.feature("landing-stop-own-branch")
@pytest.mark.parametrize(
    ("key", "value"),
    [("remote.origin.push", "HEAD:dev"), ("push.default", "matching"), ("remote.origin.mirror", "true")],
)
def test_an_implicit_push_with_unproven_configuration_is_held(
    store: RedisStore, late: None, tree: Path, key: str, value: str
) -> None:
    subprocess.run(["git", "-C", str(tree), "config", key, value], check=True)
    stop(store)
    assert landing_stop.STOPPED in (typed(tree, "git push origin") or "")


@pytest.mark.feature("landing-stop-own-branch")
def test_an_unreadable_push_directory_is_held(store: RedisStore, late: None, tree: Path) -> None:
    stop(store)
    reason = blocker_window.checked(
        {
            "tool_name": "Bash",
            "tool_input": {"command": "git push origin HEAD", "workdir": str(tree / "missing")},
            "cwd": str(tree),
        }
    )
    assert landing_stop.STOPPED in (reason or "")


@pytest.mark.feature("landing-stop-own-branch")
def test_a_push_from_a_directory_without_a_repository_is_held(store: RedisStore, late: None, tree: Path) -> None:
    plain = tree.parent / "plain"
    plain.mkdir()
    stop(store)
    reason = blocker_window.checked(
        {
            "tool_name": "Bash",
            "tool_input": {"command": "git push origin HEAD", "workdir": str(plain)},
            "cwd": str(tree),
        }
    )
    assert landing_stop.STOPPED in (reason or "")


@pytest.mark.feature("landing-stop-own-branch")
def test_the_fresh_command_check_detects_the_original_directory_bug(monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks.context import landing_stop as hook
    from scripts.feature_checks import landing_stop_own_branch

    assert landing_stop_own_branch.holds()
    checked = hook.checked

    def ignores_workdir(payload: dict[str, Any]) -> str:
        return checked({**payload, "tool_input": {"command": payload["tool_input"]["command"]}})

    monkeypatch.setattr(hook, "checked", ignores_workdir)
    assert not landing_stop_own_branch.holds()


@pytest.mark.feature("landing-stop")
def test_a_repository_the_stop_does_not_name_lands(store: RedisStore, late: None, tree: Path) -> None:
    stop(store, repositories=(CORE,))
    assert typed(tree) is None


@pytest.mark.feature("landing-stop")
@pytest.mark.parametrize("name", [LATE, "engineer-a1b2c3-0009", TASK])
def test_an_exempt_agent_or_task_lands(store: RedisStore, late: None, tree: Path, name: str) -> None:
    stop(store, name)
    assert typed(tree) is None
    landing_stop.require(PULL, TASK)


@pytest.mark.feature("landing-stop")
def test_a_stop_ends_by_itself(store: RedisStore, late: None, tree: Path, clock: SimpleNamespace) -> None:
    stop(store)
    clock.now += 5 * MINUTE - 1
    assert typed(tree)
    clock.now += 1
    assert typed(tree) is None
    landing_stop.require(PULL, TASK)


@pytest.mark.feature("landing-stop")
def test_the_key_of_a_stop_lives_no_longer_than_the_stop(store: RedisStore) -> None:
    stop(store)
    assert 0 < store.redis.pttl(landing_stop.KEY) <= 5 * MINUTE


@pytest.mark.feature("landing-stop")
def test_a_session_with_no_agent_name_is_never_held(store: RedisStore, unnamed: None, tree: Path) -> None:
    stop(store)
    assert typed(tree) is None


@pytest.mark.feature("landing-stop")
def test_a_silent_store_lets_the_landing_through(late: None, tree: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def silent(key: str) -> str:
        raise StoreSilent("no answer")

    monkeypatch.setattr("scripts.swarm.store.redis_client", lambda environ=None: SimpleNamespace(get=silent))
    assert typed(tree) is None
    landing_stop.require(PULL, TASK)


@pytest.mark.feature("landing-stop")
@pytest.mark.parametrize("error", [StoreRefused, StoreSilent])
def test_a_stop_that_cannot_be_read_leaves_panic_in_force(
    store: RedisStore, late: None, tree: Path, monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    panic.engage(store, SLUG, "pressed", False, (), NOW)
    kept = store.redis.get

    def read(key: str) -> Any:
        if key == landing_stop.KEY:
            raise error("no answer")
        return kept(key)

    monkeypatch.setattr(store.redis, "get", read)
    assert "panic mode holds" in (typed(tree) or "")


@pytest.mark.feature("landing-stop")
def test_seats_that_exempt_at_the_same_moment_lose_no_name(store: RedisStore) -> None:
    stop(store)
    names = [f"t{number}" for number in range(8)]
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda name: landing_stop.exempt(store.redis, [name], NOW), names))
    running = landing_stop.current(store.redis, NOW)
    assert running is not None
    assert running.exempt == tuple(names)
    assert 0 < store.redis.pttl(landing_stop.KEY) <= 5 * MINUTE


@pytest.mark.feature("landing-stop")
def test_the_land_command_is_refused_before_its_push(store: RedisStore, late: None, tree: Path) -> None:
    stop(store)
    with pytest.raises(SwarmError, match=landing_stop.STOPPED):
        landing.judge(tree, SLUG)


@pytest.mark.feature("landing-stop")
def test_a_typed_merge_into_dev_is_held(store: RedisStore, late: None, monkeypatch: pytest.MonkeyPatch) -> None:
    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if argv[1:3] == ["api", "graphql"]:
            answer = '{"data": {"resource": {"repository": {"mergeQueue": null}}}}'
            return subprocess.CompletedProcess(argv, 0, answer, "")
        return subprocess.CompletedProcess(argv, 0, f"dev {PULL}\n", "")

    def merge(command: str) -> None:
        prod_lockdown.check_prod_lockdown({"tool_input": {"command": command}, "session_id": "late"})

    monkeypatch.setattr(prod_lockdown.subprocess, "run", run)
    merge("gh pr merge 3401 --squash")
    stop(store)
    with pytest.raises(BlockAction, match=landing_stop.STOPPED):
        merge("gh pr merge 3401 --squash")
    merge("gh pr merge 3401 --disable-auto")


@pytest.mark.feature("landing-stop")
def test_the_swarm_merge_is_held_also_for_the_merge_pass_that_has_no_agent_name(
    store: RedisStore, unnamed: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    pull = {
        "state": "OPEN",
        "headRefOid": "abc",
        "baseRefName": "dev",
        "mergeQueueEntry": None,
        "isDraft": False,
        "reviewDecision": None,
        "repository": {"mergeQueue": None},
    }

    def run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 0, json.dumps({"data": {"resource": pull}}), "")

    landed: list[str] = []

    def squash(*args: Any) -> str:
        landed.append("abc")
        return "abc"

    monkeypatch.setattr(merge_queue.staged_compatibility, "require", lambda *args: None)
    monkeypatch.setattr(merge_queue, "settle", lambda *args: None)
    monkeypatch.setattr(merge_queue, "batching_admission", lambda *args: {})
    monkeypatch.setattr(merge_queue, "squash", squash)
    journal = SimpleNamespace(context={"swarm": SLUG, "task": TASK})
    stop(store)
    with pytest.raises(SwarmError, match=landing_stop.STOPPED) as held:
        merge_queue.operate("queue", PULL, run, journal=journal)
    assert landed == []
    assert any(hold in str(held.value) for hold in ready.HOLDS)
    landing_stop.exempt(store.redis, [TASK], NOW)
    merge_queue.operate("queue", PULL, run, journal=journal)
    assert landed == ["abc"]


@pytest.mark.feature("landing-stop")
def test_the_brief_of_a_new_agent_names_a_running_stop(store: RedisStore, clock: SimpleNamespace) -> None:
    def shown() -> str:
        brief = sources.RedisSeat(SLUG, LATE, lambda: store).brief()
        assert brief is not None
        return seat_brief.brief_text(brief, seat_brief.DEFAULT_MAX_BYTES)

    quiet = shown()
    stop(store, "t1")
    named = shown()
    assert named.startswith(quiet)
    assert all(word in named for word in (landing_stop.STOPPED, CORE, REASON, END, "Exempt: t1"))
    clock.now += 5 * MINUTE
    assert shown() == quiet


def command(*argv: str, by: str = SLAVE) -> int:
    return cli.main([SLUG, "--as", by, "landings", *argv])


@pytest.mark.feature("landing-stop")
@pytest.mark.parametrize("by", [MASTER, SLAVE])
def test_a_master_or_slave_seat_sets_exempts_and_lifts(
    store: RedisStore, capsys: pytest.CaptureFixture[str], by: str
) -> None:
    assert command("stop", "--for", "5m", "--reason", REASON, "--exempt", "t1", by=by) == 0
    assert json.loads(capsys.readouterr().out) == {
        "landings": "stopped",
        "repositories": sorted(panic.REPOS),
        "since": BEGIN,
        "until": END,
        "reason": REASON,
        "by": by,
        "exempt": ["t1"],
    }
    assert command("exempt", TASK, by=by) == 0
    assert json.loads(capsys.readouterr().out)["exempt"] == ["t1", TASK]
    assert command("lift", by=by) == 0
    assert json.loads(capsys.readouterr().out) == {"landings": "open"}


@pytest.mark.feature("landing-stop")
@pytest.mark.parametrize("argv", [["stop", "--for", "5m", "--reason", REASON], ["exempt", TASK], ["lift"]])
def test_an_engineer_changes_no_stop_and_reads_it(
    store: RedisStore, capsys: pytest.CaptureFixture[str], argv: list[str]
) -> None:
    stop(store, "t1")
    assert command(*argv, by=LATE) == 1
    assert landing_stop.ONLY_MASTER in capsys.readouterr().err
    assert command(by=LATE) == 0
    assert json.loads(capsys.readouterr().out)["exempt"] == ["t1"]


@pytest.mark.feature("landing-stop")
@pytest.mark.parametrize(
    ("argv", "says"),
    [
        (["stop", "--reason", REASON], "--for"),
        (["stop", "--for", "5m"], "--reason"),
        (["stop", "--for", "soon", "--reason", REASON], "time to live"),
        (["stop", "--for", "5h", "--reason", REASON], "at most 4 hours"),
        (["stop", "--for", "5m", "--reason", REASON, "--repo", "antoncore"], "OWNER/NAME"),
        (["stop", TASK, "--for", "5m", "--reason", REASON], "no other action takes names"),
        (["exempt"], "takes the agents or tasks"),
        (["exempt", TASK], "no stop of landings runs"),
    ],
)
def test_a_malformed_stop_is_refused_and_records_nothing(
    store: RedisStore, capsys: pytest.CaptureFixture[str], argv: list[str], says: str
) -> None:
    assert command(*argv) == 1
    assert says in capsys.readouterr().err
    assert store.redis.get(landing_stop.KEY) is None


@pytest.mark.feature("landing-stop")
def test_a_second_stop_leaves_the_running_one(store: RedisStore, capsys: pytest.CaptureFixture[str]) -> None:
    stop(store)
    assert command("stop", "--for", "1m", "--reason", "another") == 1
    assert END in capsys.readouterr().err
    running = landing_stop.current(store.redis, NOW)
    assert running is not None
    assert running.reason == REASON


@pytest.mark.feature("landing-stop")
def test_the_live_check_plays_a_stop_and_fails_once_one_holds_nobody(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import landing_stop_held

    assert landing_stop_held.main() == 0
    monkeypatch.setattr(landing_stop, "refusal", lambda *args: "")
    assert landing_stop_held.main() == 1
