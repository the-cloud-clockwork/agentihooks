import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm import merge_queue, publish, stack
from scripts.swarm.store import AgentRecord
from scripts.swarm_ledger import ledger_tasks

pytestmark = pytest.mark.unit

WT_SCRIPT = stack.WT_SCRIPT


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()


@pytest.fixture
def repositories(tmp_path, monkeypatch):
    roots = []
    for name in ("agentihooks", "agentihooks-bundle"):
        root = tmp_path / name
        root.mkdir()
        git(root, "init", "-q", "-b", "dev")
        git(root, "config", "user.name", "test")
        git(root, "config", "user.email", "test@example.com")
        (root / "chosen.txt").write_text(name)
        git(root, "add", "chosen.txt")
        git(root, "commit", "-qm", "base")
        remote = tmp_path / f"{name}.git"
        git(root, "init", "--bare", str(remote))
        git(root, "remote", "add", "origin", str(remote))
        git(root, "push", "-u", "origin", "dev")
        roots.append(root)
    script = tmp_path / "wt.sh"
    script.write_text(
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        '[[ "$#" == 3 && "$1" == new && "$2" == --repo && "$PWD" == "$3" ]]\n'
        'git -C "$3" fetch origin dev >&2\n'
        'dest="$3-worktree"\n'
        'git -C "$3" worktree add -b engineer-test "$dest" origin/dev >&2\n'
        'printf "%s\\n" "$dest"\n'
    )
    monkeypatch.setattr(stack, "WT_SCRIPT", script)
    task = {"id": "t1", "claimed_by": "engineer@test", "state": "claimed"}
    updates = []

    def update(slug, task_id, fields, by):
        assert (slug, task_id, by) == ("swarm", "t1", task["claimed_by"])
        ledger_tasks.check({"op": "task_update", "item": f"tasks/{task_id}", "fields": fields, "by": by})
        updates.append(fields)
        task.update(fields)

    return SimpleNamespace(
        swarm=roots[0],
        bundle=roots[1],
        task=task,
        agent=AgentRecord("engineer@test", "eng", "t1"),
        ledger=SimpleNamespace(
            task=lambda slug, task_id: task if (slug, task_id) == ("swarm", "t1") else None, update_task=update
        ),
        updates=updates,
    )


@pytest.fixture
def github_origin(monkeypatch):
    original = publish.git

    def git(root, *args):
        if args == ("remote", "get-url", "origin"):
            assert root is not None
            return "https://github.com/example/repo.git"
        return original(root, *args)

    monkeypatch.setattr(publish, "git", git)


def test_prepare_uses_the_explicit_bundle_repository(repositories):
    p = repositories
    p.task["repositories"] = [str(p.bundle)]
    fields = publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)
    assert fields["worktree"] == f"{p.bundle}-worktree"
    assert fields["repository_source"] == "task"
    assert git(p.bundle, "rev-parse", "origin/dev") == git(fields["worktree"], "rev-parse", "HEAD")
    assert git(fields["worktree"], "show", "HEAD:chosen.txt") == "agentihooks-bundle"
    assert publish.prepare("swarm", p.agent, str(p.swarm), p.ledger) == fields
    assert len(git(p.swarm, "worktree", "list", "--porcelain").split("worktree ")) == 2


def test_prepare_keeps_one_worktree_per_repository(repositories):
    p = repositories
    p.task["repositories"] = [str(p.swarm), str(p.bundle)]
    fields = publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)
    roots = [entry["worktree"] for entry in fields["worktrees"]]
    assert roots == [f"{p.swarm}-worktree", f"{p.bundle}-worktree"]
    assert [git(root, "show", "HEAD:chosen.txt") for root in roots] == ["agentihooks", "agentihooks-bundle"]
    assert publish.prepare("swarm", p.agent, str(p.swarm), p.ledger) == fields
    assert p.task["repository_branches"] == {str(p.swarm): "engineer-test", str(p.bundle): "engineer-test"}


def _pull(monkeypatch: pytest.MonkeyPatch, pull: str) -> list[str]:
    import json

    from scripts.tick.ports.source_control import ChangeRef, ChangeState

    fields = json.loads(pull)
    asked: list[str] = []

    def change(url: str, refused: str) -> ChangeState:
        assert refused == f"cannot read pull request {url}"
        asked.append(url)
        state = "open" if fields["state"] == "OPEN" else "closed"
        merged = fields["state"] == "MERGED"
        return ChangeState(ChangeRef("example/repo", 7), state, "a" * 40, "dev", merged, url, fields["headRefName"])

    monkeypatch.setattr(publish.stack, "change", change)
    return asked


@pytest.mark.parametrize("repository", ["swarm", "bundle"])
def test_prepare_starts_from_dev_after_the_recorded_branch_merged_and_was_deleted(
    repositories, monkeypatch, repository, github_origin
):
    p = repositories
    root = getattr(p, repository)
    git(root, "push", "origin", "HEAD:predecessor")
    git(root, "push", "origin", "--delete", "predecessor")
    p.task.update(
        repositories=[str(root)],
        branch="predecessor",
        repository_branches={str(root): "predecessor"},
        pr_url="https://github.com/example/repo/pull/7",
    )
    from scripts.tick.ports.source_control import ChangeRef, ChangeState

    def change(url: str, refused: str) -> ChangeState:
        assert (url, refused) == (p.task["pr_url"], f"cannot read pull request {p.task['pr_url']}")
        return ChangeState(ChangeRef("example/repo", 7), "closed", "a" * 40, "dev", True, url, "predecessor")

    monkeypatch.setattr(publish.stack, "change", change)
    result = publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)
    assert git(result["worktree"], "rev-parse", "HEAD") == git(root, "rev-parse", "origin/dev")
    assert p.task["branch"] == "engineer-test"
    assert p.task["repository_branches"] == {str(root): "engineer-test"}


@pytest.mark.parametrize(
    "pull",
    [
        '{"state":"OPEN","baseRefName":"dev","headRefName":"predecessor"}',
        '{"state":"CLOSED","baseRefName":"dev","headRefName":"predecessor"}',
        '{"state":"MERGED","baseRefName":"dev","headRefName":"another-task"}',
    ],
)
def test_prepare_does_not_discard_missing_work_without_a_matching_dev_merge(
    repositories, monkeypatch, pull, github_origin
):
    p = repositories
    p.task.update(branch="predecessor", pr_url="https://github.com/example/repo/pull/7")
    _pull(monkeypatch, pull)
    with pytest.raises(publish.SwarmError, match="origin/predecessor"):
        publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)
    assert p.updates == []


def test_prepare_does_not_use_another_repositorys_merged_pull_request(repositories, monkeypatch, github_origin):
    p = repositories
    p.task.update(branch="predecessor", pr_url="https://github.com/example/another/pull/7")
    _pull(monkeypatch, '{"state":"MERGED","baseRefName":"dev","headRefName":"predecessor"}')
    with pytest.raises(publish.SwarmError, match="origin/predecessor"):
        publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)
    assert p.updates == []


def cut_from_any_base() -> None:
    """Let the worktree script cut from the branch it is asked to start from, or from dev."""
    stack.WT_SCRIPT.write_text(
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        'base="${5:-origin/dev}"\n'
        'git -C "$3" fetch origin "${base#origin/}" >&2\n'
        'git -C "$3" worktree add --no-track -b engineer-test "$3-worktree" "$base" >&2\n'
        'printf "%s\\n" "$3-worktree"\n'
    )


@pytest.mark.feature("prepare-landed-branch-gone")
@pytest.mark.parametrize("held", [False, True], ids=["branch-gone", "branch-held"])
@pytest.mark.parametrize("in_dev", [False, True], ids=["work-not-on-dev", "same-commit-landing"])
def test_prepare_of_a_landed_task_looks_for_its_branch_on_the_remote(
    repositories: SimpleNamespace,
    github_origin: None,
    monkeypatch: pytest.MonkeyPatch,
    held: bool,
    in_dev: bool,
) -> None:
    p = repositories
    monkeypatch.setattr(merge_queue, "graphql", lambda document, variables: {"resource": {}})
    cut_from_any_base()
    work = git(p.swarm, "commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "Work of the predecessor")
    git(p.swarm, "push", "origin", f"{work}:refs/heads/predecessor")
    if in_dev:
        git(p.swarm, "push", "origin", f"{work}:refs/heads/dev")
    if not held:
        git(p.swarm, "push", "origin", "--delete", "predecessor")
        git(p.swarm, "update-ref", "refs/remotes/origin/predecessor", work)
    commit = f"https://github.com/example/repo/commit/{'a' * 40}"
    p.task.update(branch="predecessor", repository_branches={str(p.swarm): "predecessor"}, pr_url=commit)

    result = publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)

    assert git(result["worktree"], "rev-parse", "HEAD") == (work if held else git(p.swarm, "rev-parse", "origin/dev"))
    upstream = git(p.swarm, "for-each-ref", "--format=%(upstream:short)", "refs/heads/engineer-test")
    assert upstream == ("origin/predecessor" if held and not in_dev else "")
    assert result["branch"] == p.task["branch"] == "engineer-test"
    assert p.task["repository_branches"] == {str(p.swarm): "engineer-test"}
    assert p.task["pr_url"] == commit
    assert publish.prepare("swarm", p.agent, str(p.swarm), p.ledger) == result


def publish_and_land(root: Path, landed: int) -> tuple[str, str]:
    """Publish two commits as the predecessor's branch, land the first landed of them on a dev that moved and
    return the heads of dev and of the branch."""
    git(root, "switch", "-q", "-c", "predecessor")
    for name in ("one", "two"):
        (root / name).write_text(f"{name}\n")
        git(root, "add", name)
        git(root, "commit", "-qm", name)
    tip = git(root, "rev-parse", "HEAD")
    git(root, "push", "-q", "origin", "predecessor")
    git(root, "switch", "-q", "dev")
    (root / "moved").write_text("dev moved\n")
    git(root, "add", "moved")
    git(root, "commit", "-qm", "moved")
    commits = (f"{tip}~1", tip)
    git(root, "cherry-pick", *commits[:landed])
    git(root, "push", "-q", "origin", "dev")
    return git(root, "rev-parse", "HEAD"), tip


@pytest.mark.feature("prepare-landed-branch-starts-from-dev")
@pytest.mark.parametrize("hint", ["", "handoff_envelope", "reclaim"])
def test_prepare_starts_from_dev_once_dev_holds_the_branch_under_other_hashes(
    repositories: SimpleNamespace, github_origin: None, monkeypatch: pytest.MonkeyPatch, hint: str
) -> None:
    p = repositories
    monkeypatch.setattr(merge_queue, "graphql", lambda document, variables: {"resource": {}})
    cut_from_any_base()
    dev, tip = publish_and_land(p.swarm, landed=2)
    commit = f"https://github.com/example/repo/commit/{dev}"
    p.task.update(branch="predecessor", repository_branches={str(p.swarm): "predecessor"}, pr_url=commit)
    if hint:
        p.task[hint] = {"continue_from": "origin/predecessor"}

    result = publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)

    assert git(result["worktree"], "rev-parse", "HEAD") == dev
    assert git(p.swarm, "for-each-ref", "--format=%(upstream:short)", "refs/heads/engineer-test") == ""
    assert result["branch"] == p.task["branch"] == "engineer-test"
    assert p.task["repository_branches"] == {str(p.swarm): "engineer-test"}
    assert p.task["pr_url"] == commit
    assert git(p.swarm, "ls-remote", "origin", "refs/heads/predecessor").split()[0] == tip


@pytest.mark.feature("prepare-landed-branch-starts-from-dev")
@pytest.mark.parametrize("landed", [1, 2], ids=["one-commit-is-open", "the-judgement-failed"])
def test_prepare_takes_up_a_branch_whose_work_is_not_shown_on_dev(
    repositories: SimpleNamespace, github_origin: None, monkeypatch: pytest.MonkeyPatch, landed: int
) -> None:
    from hooks.lifecycle import landed as judgement

    def unread(*asked: object) -> str:
        raise judgement.Unread("git log failed")

    p = repositories
    monkeypatch.setattr(merge_queue, "graphql", lambda document, variables: {"resource": {}})
    cut_from_any_base()
    _, tip = publish_and_land(p.swarm, landed)
    if landed == 2:
        monkeypatch.setattr(judgement, "judge", unread)
    p.task.update(branch="predecessor", repository_branches={str(p.swarm): "predecessor"})

    result = publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)

    assert git(result["worktree"], "rev-parse", "HEAD") == tip
    assert (
        git(p.swarm, "for-each-ref", "--format=%(upstream:short)", "refs/heads/engineer-test") == "origin/predecessor"
    )
    assert result["branch"] == p.task["branch"] == "engineer-test"


@pytest.mark.parametrize("command", ["prepare", "publish"])
@pytest.mark.parametrize("recorded_branch", ["deleted-secondary", "dev"])
@pytest.mark.parametrize("mapped", [False, True, "foreign"])
@pytest.mark.parametrize("checkout_branch", ["engineer-test", "engineer-other"])
def test_cli_refusal_names_the_secondary_repositorys_branch(
    repositories, monkeypatch, command, recorded_branch, mapped, checkout_branch
):
    import json
    import syslog

    from scripts.swarm import cli

    p = repositories
    p.task.update(
        repositories=[str(p.bundle)],
        branch="primary-branch",
        repository_branches={str(p.swarm): "primary-branch", str(p.bundle): recorded_branch},
    )
    if mapped == "foreign":
        p.task["repository_branches"] = {"/srv/workstation/dev/agentihooks-bundle": recorded_branch}
    if not mapped:
        p.task.pop("repository_branches")
        p.task["branch"] = recorded_branch
    if command == "prepare":
        stack.WT_SCRIPT.write_text("#!/usr/bin/env bash\nset -euo pipefail\nexit 1\n")
    else:
        root = p.bundle.parent / "bundle-worktree"
        git(p.bundle, "worktree", "add", "-b", checkout_branch, str(root))
        if recorded_branch != "dev":
            retained = git(root, "commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "Secondary branch work")
            git(root, "push", "-q", "origin", f"{retained}:refs/heads/{recorded_branch}")
        monkeypatch.chdir(root)
    monkeypatch.setattr(cli, "_worker", lambda store, args: p.agent)
    monkeypatch.setattr(cli, "_local_repo", lambda store, slug: str(p.swarm))
    monkeypatch.setattr(cli, "LedgerClient", lambda: p.ledger)
    logged = []
    monkeypatch.setattr(syslog, "openlog", lambda ident: None)
    monkeypatch.setattr(syslog, "syslog", lambda priority, message: logged.append(json.loads(message)))
    args = SimpleNamespace(
        slug="swarm", command=command, message="Continue", files=["chosen.txt"], via="", direct=False
    )
    with pytest.raises(publish.SwarmError) as refused:
        getattr(cli, f"cmd_{command}")(None, args)
    if mapped or recorded_branch != "dev":
        assert isinstance(refused.value, publish.PublicationRefusal)
        assert refused.value.repository == str(p.bundle)
        assert refused.value.branch == recorded_branch
    assert len(logged) == 1
    assert logged[0]["task"] == "t1"
    assert logged[0]["branch"] == recorded_branch


@pytest.mark.parametrize("command", ["prepare", "publish"])
def test_cli_refusal_keeps_an_unrecorded_secondary_branch_empty(repositories, monkeypatch, command):
    import json
    import syslog

    from scripts.swarm import cli

    p = repositories
    p.task["repositories"] = [str(p.bundle)]
    if command == "prepare":
        stack.WT_SCRIPT.write_text("#!/usr/bin/env bash\nset -euo pipefail\nexit 1\n")
    else:
        root = p.bundle.parent / "unowned-worktree"
        git(p.bundle, "worktree", "add", "-b", "another-task", str(root))
        monkeypatch.chdir(root)
    monkeypatch.setattr(cli, "_worker", lambda store, args: p.agent)
    monkeypatch.setattr(cli, "_local_repo", lambda store, slug: str(p.swarm))
    monkeypatch.setattr(cli, "LedgerClient", lambda: p.ledger)
    logged = []
    monkeypatch.setattr(syslog, "openlog", lambda ident: None)
    monkeypatch.setattr(syslog, "syslog", lambda priority, message: logged.append(json.loads(message)))
    args = SimpleNamespace(
        slug="swarm", command=command, message="Continue", files=["chosen.txt"], via="", direct=False
    )
    with pytest.raises(publish.PublicationRefusal) as refused:
        getattr(cli, f"cmd_{command}")(None, args)
    assert refused.value.repository == str(p.bundle)
    assert refused.value.branch == ""
    assert len(logged) == 1
    assert logged[0]["branch"] == ""
    assert logged[0]["reason"]


@pytest.mark.parametrize("command", ["prepare", "publish"])
def test_early_repository_refusal_keeps_an_unrecorded_branch_empty(repositories, monkeypatch, command):
    p = repositories
    if command == "prepare":
        p.task.update(repositories=[str(p.bundle)], branch_repo=str(p.bundle))
        git(p.bundle, "remote", "remove", "origin")
    else:
        p.task["repositories"] = [str(p.swarm), str(p.bundle)]
        monkeypatch.chdir(p.swarm)
    with pytest.raises(publish.PublicationRefusal) as refused:
        if command == "prepare":
            publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)
        else:
            publish.publish("swarm", p.agent, str(p.swarm), p.ledger, "Continue", ["chosen.txt"])
    assert refused.value.branch == ""
    assert refused.value.repository == str(p.bundle if command == "prepare" else p.swarm)
    if command == "prepare":
        assert "origin" in str(refused.value)
    else:
        assert str(refused.value).startswith("publish from the task worktree to select one of its repositories")


@pytest.mark.parametrize("reverse", [False, True])
def test_prepare_retires_only_the_merged_repository_branch(repositories, monkeypatch, reverse):
    p = repositories
    roots = [p.swarm, p.bundle]
    for root in roots:
        git(root, "push", "origin", "HEAD:predecessor")
    open_worktree = f"{p.bundle}-open"
    git(p.bundle, "worktree", "add", "-b", "predecessor", open_worktree, "origin/predecessor")
    git(p.swarm, "push", "origin", "--delete", "predecessor")
    fresh = git(p.swarm, "commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "New dev")
    git(p.swarm, "push", "origin", f"{fresh}:refs/heads/dev")
    p.task.update(
        repositories=[str(root) for root in (reversed(roots) if reverse else roots)],
        branch="predecessor",
        branch_repo="git@github.com:example/agentihooks.git",
        pr_url="https://github.com/example/agentihooks/pull/7",
        repository_branches={str(root): "predecessor" for root in roots},
        handoff_envelope={"continue_from": "origin/predecessor", "task": "t1"},
        reclaim={"continue_from": "origin/predecessor", "reason": "retained"},
    )
    native_git = publish.git

    def git_call(root, *args):
        if args == ("remote", "get-url", "origin"):
            return f"git@github.com:example/{root.name.removesuffix('-worktree')}.git"
        return native_git(root, *args)

    queries = _pull(monkeypatch, '{"state": "MERGED", "headRefName": "predecessor"}')
    monkeypatch.setattr(publish, "git", git_call)
    monkeypatch.setattr(publish.publish_queue, "open_head", lambda remote, url: "")

    result = publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)

    by_repo = {entry["repository"]: entry for entry in result["worktrees"]}
    assert queries == ["https://github.com/example/agentihooks/pull/7"]
    assert by_repo[str(p.bundle)]["worktree"] == open_worktree
    assert by_repo[str(p.bundle)]["branch"] == "predecessor"
    assert git(open_worktree, "rev-parse", "--abbrev-ref", "@{upstream}") == "origin/predecessor"
    assert git(by_repo[str(p.swarm)]["worktree"], "rev-parse", "HEAD") == fresh
    assert by_repo[str(p.swarm)]["branch"] == "engineer-test"
    assert p.task["repository_branches"] == {str(p.swarm): "engineer-test", str(p.bundle): "predecessor"}
    assert p.task["pr_url"] == ""
    assert p.task["handoff_envelope"] == {"continue_from": "origin/predecessor", "task": "t1"}
    assert p.task["reclaim"] == {"continue_from": "origin/predecessor", "reason": "retained"}


def test_prepare_names_the_default_repository_without_inferring_prose(repositories):
    p = repositories
    p.task["description"] = f"Work in {p.bundle}"
    fields = publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)
    assert fields["worktree"] == f"{p.swarm}-worktree"
    assert fields["repository_source"] == "swarm default"
    assert fields["repository"] == str(p.swarm)


@pytest.mark.feature("prepare-worktree-of-the-task")
@pytest.mark.parametrize(
    "held",
    [{}, {"CLAUDE_CODE_SESSION_ID": "0123456789abcdef"}, {"AGENTIHOOKS_AGENT_NAME": "engineer@a1b2c3-0009"}],
    ids=["nothing", "a-session", "another-agent"],
)
def test_prepare_names_the_worktree_after_its_agent_whatever_the_environment_holds(
    repositories: SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, held: dict[str, str]
) -> None:
    p = repositories
    command = tmp_path / "bin" / "agentihooks"
    command.parent.mkdir()
    command.write_text(
        f'#!/usr/bin/env bash\n[[ "$1" == name ]] || exit 0\nexec {sys.executable} -m scripts.gc_cli "$@"\n'
    )
    command.chmod(0o755)
    monkeypatch.setattr(stack, "WT_SCRIPT", WT_SCRIPT)
    monkeypatch.setenv("PATH", str(command.parent), prepend=":")
    monkeypatch.setenv("PYTHONPATH", str(WT_SCRIPT.parents[5]))
    monkeypatch.setenv("WORKTREE_ROOT", str(tmp_path / "worktrees"))
    monkeypatch.setenv("WT_MIN_FREE_GB", "0")
    for name in ("AGENTIHOOKS_AGENT_NAME", "CLAUDE_CODE_SESSION_ID"):
        monkeypatch.delenv(name, raising=False)
    for name, value in held.items():
        monkeypatch.setenv(name, value)
    p.task["claimed_by"] = "engineer@a1b2c3-0001"
    agent = AgentRecord("engineer@a1b2c3-0001", "eng", "t1")

    fields = publish.prepare("swarm", agent, str(p.swarm), p.ledger)

    assert fields["branch"] == p.task["branch"] == "engineer-a1b2c3-0001"
    assert fields["worktree"] == str(tmp_path / "worktrees" / "agentihooks" / "engineer-a1b2c3-0001")


@pytest.mark.feature("worktree-prepare-without-name")
@pytest.mark.parametrize("stream", ["stdout", "stderr", "empty"])
def test_prepare_reports_the_failed_name_command(
    repositories: SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stream: str
) -> None:
    p = repositories
    command = tmp_path / "bin" / "agentihooks"
    command.parent.mkdir()
    diagnostic = "name: cannot build a name for this session"
    output = "" if stream == "empty" else f'echo "{diagnostic}"' + (" >&2" if stream == "stderr" else "")
    command.write_text(f'#!/usr/bin/env bash\nset -euo pipefail\n[[ "$1" == name ]] || exit 0\n{output}\nexit 3\n')
    command.chmod(0o755)
    monkeypatch.setattr(stack, "WT_SCRIPT", WT_SCRIPT)
    monkeypatch.setenv("PATH", str(command.parent), prepend=":")
    monkeypatch.setenv("WORKTREE_ROOT", str(tmp_path / "worktrees"))
    p.task["claimed_by"] = "engineer@a1b2c3-0001"
    agent = AgentRecord("engineer@a1b2c3-0001", "eng", "t1")

    with pytest.raises(publish.PublicationRefusal) as refused:
        publish.prepare("swarm", agent, str(p.swarm), p.ledger)

    said = str(refused.value)
    assert "name worktree failed (exit 3)" in said
    if stream != "empty":
        assert diagnostic in said
    assert "usage:" not in said
    assert not p.updates
    assert not (tmp_path / "worktrees").exists()


@pytest.mark.feature("worktree-prepare-without-name")
def test_prepare_keeps_the_absolute_cli_available_to_the_helper(
    repositories: SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = repositories
    command = tmp_path / "bin" / "agentihooks"
    command.parent.mkdir()
    command.write_text(
        f'#!/usr/bin/env bash\nset -euo pipefail\n[[ "$1" == name ]] || exit 0\n'
        f'exec {sys.executable} -m scripts.gc_cli "$@"\n'
    )
    command.chmod(0o755)
    monkeypatch.setattr(stack, "WT_SCRIPT", WT_SCRIPT)
    monkeypatch.setattr(sys, "argv", [str(command), "swarm", "swarm", "prepare"])
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setenv("PYTHONPATH", str(WT_SCRIPT.parents[5]))
    monkeypatch.setenv("WORKTREE_ROOT", str(tmp_path / "worktrees"))
    monkeypatch.setenv("WT_MIN_FREE_GB", "0")
    p.task["claimed_by"] = "engineer@a1b2c3-0001"
    agent = AgentRecord("engineer@a1b2c3-0001", "eng", "t1")

    fields = publish.prepare("swarm", agent, str(p.swarm), p.ledger)

    assert fields["branch"] == p.task["branch"] == "engineer-a1b2c3-0001"
    assert fields["worktree"] == str(tmp_path / "worktrees" / "agentihooks" / "engineer-a1b2c3-0001")
    assert Path(fields["worktree"]).is_dir()


@pytest.mark.feature("prepare-worktree-of-the-task")
@pytest.mark.parametrize(
    "named",
    [
        {"territory": ["agentihooks-bundle netboot stack"]},
        {"territory": ["scripts/swarm", "agentihooks-bundle/profiles"]},
        {"branch_repo": "https://github.com/example/agentihooks-bundle.git"},
        {"pr_url": "https://github.com/example/agentihooks-bundle/pull/7"},
        {"issue_url": "https://github.com/example/agentihooks-bundle/issues/7"},
        {
            "territory": ["agentihooks-bundle: profiles"],
            "issue_url": "https://github.com/example/agentihooks/issues/7",
        },
    ],
    ids=["territory", "territory-path", "branch", "pull-request", "issue", "territory-before-issue"],
)
def test_a_task_without_repositories_works_in_the_checkout_it_names(
    repositories: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, named: dict[str, Any]
) -> None:
    p = repositories
    p.task.update(named)

    fields = publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)

    root = Path(f"{p.bundle}-worktree")
    assert (fields["worktree"], fields["repository"]) == (str(root), str(p.bundle))
    assert fields["repository_source"] == "task"
    monkeypatch.chdir(p.swarm)
    assert publish.publishing_root(str(p.swarm), p.task, p.agent)[:2] == (root, p.bundle)
    assert [found[2] for found in publish.task_worktrees(str(p.swarm), p.task, p.agent)] == [root]


@pytest.mark.feature("prepare-worktree-of-the-task")
@pytest.mark.parametrize("territory", [".github/workflows/proofs.yml", ".github", ".github: workflows"])
def test_a_workflow_folder_keeps_the_swarm_repository_and_earlier_branch(
    repositories: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, territory: str
) -> None:
    p = repositories
    p.bundle = p.bundle.rename(p.bundle.parent / ".github")
    (p.swarm / ".github" / "workflows").mkdir(parents=True)
    root = publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)["worktree"]
    git(root, "branch", "-m", "prior-task-branch")
    p.task["branch"] = "prior-task-branch"
    p.task["repository_branches"] = {str(p.swarm): "prior-task-branch"}
    p.task["territory"] = [territory]

    fields = publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)

    assert (fields["worktree"], fields["repository"], fields["branch"]) == (
        root,
        str(p.swarm),
        "prior-task-branch",
    )
    monkeypatch.chdir(p.swarm)
    assert publish.publishing_root(str(p.swarm), p.task, p.agent)[:2] == (Path(root), p.swarm)
    assert [found[2] for found in publish.task_worktrees(str(p.swarm), p.task, p.agent)] == [Path(root)]


@pytest.mark.feature("prepare-worktree-of-the-task")
@pytest.mark.parametrize("declared", ["path", "github"])
def test_a_full_repository_declaration_wins_over_the_swarm_folder(
    repositories: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, declared: str
) -> None:
    p = repositories
    p.bundle = p.bundle.rename(p.bundle.parent / ".github")
    (p.swarm / ".github" / "workflows").mkdir(parents=True)
    p.task.update(
        territory=[".github/workflows/proofs.yml"],
        repositories=[str(p.bundle) if declared == "path" else "https://github.com/example/.github"],
    )

    fields = publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)

    root = Path(f"{p.bundle}-worktree")
    assert (fields["worktree"], fields["repository"]) == (str(root), str(p.bundle))
    monkeypatch.chdir(p.swarm)
    assert publish.publishing_root(str(p.swarm), p.task, p.agent)[:2] == (root, p.bundle)
    assert [found[2] for found in publish.task_worktrees(str(p.swarm), p.task, p.agent)] == [root]


@pytest.mark.feature("prepare-worktree-of-the-task")
def test_block_sees_work_left_in_the_swarm_repository_and_records_the_named_checkout(
    repositories: SimpleNamespace,
) -> None:
    p = repositories
    left = publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)["worktree"]
    p.task["territory"] = ["agentihooks-bundle netboot stack"]
    named = publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)["worktree"]
    git(named, "push", "-q", "-u", "origin", "HEAD")

    assert publish.pushed_branches(str(p.swarm), p.task, p.agent)["branch_repo"] == git(
        p.bundle, "remote", "get-url", "origin"
    )

    git(left, "commit", "-q", "--allow-empty", "-m", "left behind")
    with pytest.raises(stack.Unpushed, match=left):
        publish.pushed_branches(str(p.swarm), p.task, p.agent)


@pytest.mark.feature("prepare-worktree-of-the-task")
def test_a_checkout_of_another_owner_is_never_taken(repositories: SimpleNamespace, tmp_path: Path) -> None:
    p = repositories
    git(p.bundle, "remote", "set-url", "origin", str(tmp_path / "stranger" / "agentihooks-bundle.git"))
    p.task["territory"] = ["agentihooks-bundle netboot stack"]

    fields = publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)

    assert (fields["repository"], fields["repository_source"]) == (str(p.swarm), "swarm default")


def install_gate(root):
    package = root / "scripts" / "ci_prepush"
    package.mkdir(parents=True)
    (root / "scripts" / "__init__.py").write_text("")
    (package / "__init__.py").write_text("")
    (package / "__main__.py").write_text(
        "from pathlib import Path\nimport subprocess\n"
        "head = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True)\n"
        "directory = subprocess.check_output(['git', 'rev-parse', '--absolute-git-dir'], text=True).strip()\n"
        "Path(directory, 'ci_prepush').write_text(head)\n"
    )
    git(root, "add", "scripts")
    git(root, "commit", "-qm", "Install repository gate")


def test_publish_selects_the_current_repository_and_retains_both_branches(repositories, monkeypatch):
    p = repositories
    p.task["repositories"] = [str(p.swarm), str(p.bundle)]
    fields = publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)
    roots = [entry["worktree"] for entry in fields["worktrees"]]
    for root in roots:
        from pathlib import Path

        install_gate(Path(root))
        Path(root, "chosen.txt").write_text("after")
    git(roots[1], "branch", "-m", "engineer-test-2")
    fields["worktrees"][1]["branch"] = "engineer-test-2"
    p.task["repository_branches"][str(p.bundle)] = "engineer-test-2"
    monkeypatch.chdir(roots[1])
    first = publish.publish("swarm", p.agent, str(p.swarm), p.ledger, "Change bundle", ["chosen.txt"])
    assert first["worktree"] == roots[1]
    assert first["gate"] == str(p.bundle) + "-worktree/scripts/ci_prepush"
    assert git(roots[0], "show", "HEAD:chosen.txt") == "agentihooks"
    assert git(p.swarm, "ls-remote", "origin", "refs/heads/engineer-test") == ""
    monkeypatch.chdir(roots[0])
    second = publish.publish("swarm", p.agent, str(p.swarm), p.ledger, "Change hooks", ["chosen.txt"])
    assert second["worktree"] == roots[0]
    assert p.task["repository_branches"] == {str(p.bundle): "engineer-test-2", str(p.swarm): "engineer-test"}
    for root, repository, branch in zip(roots, (p.swarm, p.bundle), ("engineer-test", "engineer-test-2"), strict=True):
        assert git(repository, "ls-remote", "origin", f"refs/heads/{branch}").split()[0] == git(
            root, "rev-parse", "HEAD"
        )
    p.agent = AgentRecord("engineer@successor", "eng", "t1")
    p.task["claimed_by"] = p.agent.name
    assert publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)["worktrees"] == fields["worktrees"]
    monkeypatch.chdir(roots[1])
    successor = publish.publish("swarm", p.agent, str(p.swarm), p.ledger, "Continue bundle", ["chosen.txt"])
    assert successor["branch"] == "engineer-test-2"
    p.task["repositories"] = [str(p.bundle)]
    monkeypatch.chdir(p.swarm)
    continued = publish.publish("swarm", p.agent, str(p.swarm), p.ledger, "Continue from primary", ["chosen.txt"])
    assert continued["worktree"] == roots[1]
    assert continued["branch"] == "engineer-test-2"


@pytest.mark.parametrize(
    "source, succeeds",
    [
        ("value = 1\n", True),
        ("value =\n", False),
        ("import os\n", False),
        ("value=1\n", False),
        ("def chosen():\n" + "    print(1)\n" * 300, False),
        ("def chosen():\n" + "    print(1)\n" * 299, True),
        ("print(1)\n" * 3000, True),
        ("print(1)\n" * 3001, False),
        ("def chosen(a, b, c, d, e, f, g, h):\n    return a, b, c, d, e, f, g, h\n", False),
        ("def chosen(a, b, c, d, e, f, g):\n    return a, b, c, d, e, f, g\n", True),
        (
            "def chosen(value):\n    result = 0\n"
            + "".join(f"    if value == {n}:\n        result += 1\n" for n in range(11))
            + "    return result\n",
            True,
        ),
    ],
    ids=[
        "valid",
        "syntax",
        "lint",
        "format",
        "function_length",
        "function_limit",
        "file_limit",
        "file_length",
        "arguments",
        "argument_limit",
        "complexity_limit",
    ],
)
def test_bundle_without_a_gate_uses_the_named_touched_file_fallback(
    repositories, monkeypatch, capsys, source, succeeds
):
    from pathlib import Path

    from scripts.swarm.store import SwarmError

    p = repositories
    (p.bundle / "untouched.py").write_text("broken =\n")
    git(p.bundle, "add", "untouched.py")
    git(p.bundle, "commit", "-qm", "Existing unrelated source")
    git(p.bundle, "push", "origin", "dev")
    p.task["repositories"] = [str(p.bundle)]
    root = Path(publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)["worktree"])
    (root / "chosen.py").write_text(source)
    (root / "chosen.txt").write_text("not Python source\n")
    git(root, "add", "chosen.py", "chosen.txt")
    git(root, "commit", "-qm", "Commit source for grading")
    monkeypatch.chdir(root)
    from scripts import ci_prepush
    from scripts.swarm import publish_gate

    assert publish_gate.main() == (0 if succeeds else 1)
    output = capsys.readouterr().out
    assert output.startswith(f"AgentiHooks touched Python fallback: {root}\n")
    if succeeds:
        assert output.endswith("Graded 1 changed Python files\n")
    assert ci_prepush.passed(root) is succeeds
    ci_prepush.stamp_path(root).unlink(missing_ok=True)
    monkeypatch.chdir(p.swarm)
    if succeeds:
        result = publish.publish("swarm", p.agent, str(p.swarm), p.ledger, "Change bundle", ["chosen.py"])
        assert result["gate"] == "AgentiHooks touched Python fallback"
        assert result["worktree"] == str(root)
        assert git(p.bundle, "ls-remote", "origin", "refs/heads/engineer-test").split()[0] == result["head"]
    else:
        with pytest.raises(SwarmError) as error:
            publish.publish("swarm", p.agent, str(p.swarm), p.ledger, "Bad bundle", ["chosen.py"])
        assert str(error.value).startswith(f"AgentiHooks touched Python fallback for {root}: ")
        assert git(p.bundle, "ls-remote", "origin", "refs/heads/engineer-test") == ""


@pytest.mark.feature("publish-cuts-long-findings")
def test_a_ruff_warning_does_not_hide_the_findings_of_the_fallback(
    repositories: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm.store import SwarmError

    p = repositories
    (p.bundle / "ruff.toml").write_text('select = ["F"]\n')
    git(p.bundle, "add", "ruff.toml")
    git(p.bundle, "commit", "-qm", "Configure ruff in its deprecated form")
    git(p.bundle, "push", "origin", "dev")
    p.task["repositories"] = [str(p.bundle)]
    root = Path(publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)["worktree"])
    (root / "chosen.py").write_text("import os\n")
    monkeypatch.chdir(p.swarm)
    with pytest.raises(SwarmError) as refused:
        publish.publish("swarm", p.agent, str(p.swarm), p.ledger, "Bad bundle", ["chosen.py"])
    assert "ruff.toml" in str(refused.value)
    assert "chosen.py:1:8: F401 " in str(refused.value)


@pytest.mark.parametrize("shape", ["script", "package"])
def test_native_gate_without_a_scripts_package_runs_its_own_entry_point(repositories, monkeypatch, shape):
    from pathlib import Path

    p = repositories
    p.task["repositories"] = [str(p.bundle)]
    root = Path(publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)["worktree"])
    install_gate(root)
    (root / "scripts" / "__init__.py").unlink()
    if shape == "script":
        source = root / "scripts" / "ci_prepush"
        source.with_suffix(".py").write_text((source / "__main__.py").read_text())
        (source / "__main__.py").unlink()
        (source / "__init__.py").unlink()
        source.rmdir()
    git(root, "add", "scripts")
    git(root, "commit", "-qm", "Use namespace scripts directory")
    installed = p.bundle.parent / "installed"
    (installed / "scripts").mkdir(parents=True)
    (installed / "scripts" / "__init__.py").write_text("")
    (installed / "scripts" / "ci_prepush.py").write_text("raise SystemExit('foreign installed gate selected')\n")
    monkeypatch.setenv("PYTHONPATH", str(installed))
    (root / "chosen.txt").write_text("after")
    monkeypatch.chdir(root)
    result = publish.publish("swarm", p.agent, str(p.swarm), p.ledger, "Use native gate", ["chosen.txt"])
    suffix = "scripts/ci_prepush.py" if shape == "script" else "scripts/ci_prepush"
    assert result["gate"] == str(root / suffix)
    assert git(p.bundle, "ls-remote", "origin", "refs/heads/engineer-test").split()[0] == result["head"]


def test_publish_from_primary_requires_a_repository_choice(repositories, monkeypatch):
    from scripts.swarm.store import SwarmError

    p = repositories
    p.task["repositories"] = [str(p.swarm), str(p.bundle)]
    publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)
    monkeypatch.chdir(p.swarm)
    with pytest.raises(SwarmError) as error:
        publish.publish("swarm", p.agent, str(p.swarm), p.ledger, "Choose repository", ["chosen.txt"])
    assert str(error.value) == "publish from the task worktree to select one of its repositories"


def test_publish_refuses_a_current_worktree_outside_the_task_repositories(repositories, monkeypatch):
    from scripts.swarm.store import SwarmError

    p = repositories
    root = publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)["worktree"]
    p.task["repositories"] = [str(p.bundle)]
    monkeypatch.chdir(root)
    with pytest.raises(SwarmError) as error:
        publish.publish("swarm", p.agent, str(p.swarm), p.ledger, "Wrong repository", ["chosen.txt"])
    assert str(error.value) == f"current worktree repository {p.swarm} is not in the task repositories"


def test_publish_refuses_an_unowned_current_worktree(repositories, monkeypatch):
    from scripts.swarm.store import SwarmError

    p = repositories
    root = publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)["worktree"]
    git(root, "branch", "-m", "unrelated-task")
    monkeypatch.chdir(root)
    with pytest.raises(SwarmError) as error:
        publish.publish("swarm", p.agent, str(p.swarm), p.ledger, "Wrong task", ["chosen.txt"])
    assert str(error.value) == f"current worktree {root} does not belong to this task"


def test_prepare_scopes_legacy_branch_records_to_their_repository(repositories):
    p = repositories
    p.task.update(
        repositories=[str(p.bundle)], branch="foreign-task", branch_repo=git(p.swarm, "remote", "get-url", "origin")
    )
    result = publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)
    assert result["worktree"] == f"{p.bundle}-worktree"
    assert git(result["worktree"], "rev-parse", "HEAD") == git(p.bundle, "rev-parse", "origin/dev")


def test_prepare_ignores_an_unscoped_branch_for_multiple_repositories(repositories):
    p = repositories
    p.task.update(repositories=[str(p.swarm), str(p.bundle)], branch="ambiguous-task")
    result = publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)
    assert [entry["worktree"] for entry in result["worktrees"]] == [f"{p.swarm}-worktree", f"{p.bundle}-worktree"]


@pytest.mark.parametrize("record_remote", [False, True])
def test_prepare_reuses_a_legacy_branch_with_one_explicit_repository(repositories, monkeypatch, record_remote):
    p = repositories
    p.task["repositories"] = [str(p.bundle)]
    root = publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)["worktree"]
    git(root, "branch", "-m", "prior-task-branch")
    p.task["branch"] = "prior-task-branch"
    p.task.pop("repository_branches", None)
    p.task.pop("branch_repo", None)
    if record_remote:
        p.task["branch_repo"] = git(p.bundle, "remote", "get-url", "origin")
    monkeypatch.chdir(p.swarm)
    result = publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)
    assert result["worktree"] == root
    assert result["branch"] == "prior-task-branch"


def test_fallback_grades_committed_python_files_and_ignores_deleted_untracked_source(repositories, monkeypatch, capsys):
    from pathlib import Path

    from scripts.swarm import publish_gate

    p = repositories
    (p.bundle / "deleted.py").write_text("value = 1\n")
    git(p.bundle, "add", "deleted.py")
    git(p.bundle, "commit", "-qm", "Base source")
    git(p.bundle, "push", "origin", "dev")
    p.task["repositories"] = [str(p.bundle)]
    root = Path(publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)["worktree"])
    git(root, "rm", "deleted.py")
    (root / "chosen.py").write_text("value = 2\n")
    git(root, "add", "chosen.py")
    git(root, "commit", "-qm", "Replace source")
    (root / "deleted.py").write_text("invalid =\n")
    monkeypatch.chdir(root)
    assert publish_gate.main() == 0
    assert capsys.readouterr().out == f"AgentiHooks touched Python fallback: {root}\nGraded 1 changed Python files\n"


def test_fallback_reports_each_size_violation(repositories, monkeypatch, capsys):
    from pathlib import Path

    from scripts.swarm import publish_gate

    p = repositories
    p.task["repositories"] = [str(p.bundle)]
    root = Path(publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)["worktree"])
    (root / "chosen.py").write_text("def chosen():\n" + "    print(1)\n" * 3001)
    git(root, "add", "chosen.py")
    git(root, "commit", "-qm", "Oversized source")
    monkeypatch.chdir(root)
    assert publish_gate.main() == 1
    assert capsys.readouterr().out == (
        f"AgentiHooks touched Python fallback: {root}\n"
        "chosen.py: file exceeds 3000 lines\nchosen.py: chosen exceeds 300 lines\n"
    )


def test_fallback_selects_the_committed_diff_when_working_source_is_reverted(repositories, monkeypatch, capsys):
    from pathlib import Path

    from scripts.swarm import publish_gate

    p = repositories
    (p.bundle / "chosen.py").write_text("value = 1\n")
    git(p.bundle, "add", "chosen.py")
    git(p.bundle, "commit", "-qm", "Base source")
    git(p.bundle, "push", "origin", "dev")
    p.task["repositories"] = [str(p.bundle)]
    root = Path(publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)["worktree"])
    (root / "chosen.py").write_text("value = 2\n")
    git(root, "add", "chosen.py")
    git(root, "commit", "-qm", "Changed source")
    (root / "chosen.py").write_text("value = 1\n")
    monkeypatch.chdir(root)
    assert publish_gate.main() == 0
    assert capsys.readouterr().out == f"AgentiHooks touched Python fallback: {root}\nGraded 1 changed Python files\n"


def test_fallback_does_not_start_an_interactive_python(repositories, monkeypatch):
    import sys
    from pathlib import Path

    p = repositories
    p.task["repositories"] = [str(p.bundle)]
    root = Path(publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)["worktree"])
    (root / "chosen.py").write_text("value = 1\n")
    wrapper = p.bundle.parent / "noninteractive-python"
    wrapper.write_text(
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        'for arg in "$@"; do [[ "$arg" != -i ]]; done\n'
        'exec "$PUBLISH_REAL_PYTHON" "$@"\n'
    )
    wrapper.chmod(0o755)
    monkeypatch.setenv("PUBLISH_REAL_PYTHON", sys.executable)
    monkeypatch.setattr(publish, "gate_python", lambda repository: str(wrapper))
    monkeypatch.chdir(p.swarm)
    result = publish.publish("swarm", p.agent, str(p.swarm), p.ledger, "Noninteractive gate", ["chosen.py"])
    assert git(p.bundle, "ls-remote", "origin", "refs/heads/engineer-test").split()[0] == result["head"]


def test_fallback_applies_size_limits_even_when_repository_config_ignores_them(repositories, monkeypatch):
    from pathlib import Path

    from scripts.swarm import publish_gate

    p = repositories
    (p.bundle / ".ruff.toml").write_text('[lint.per-file-ignores]\n"chosen.py" = ["PLR0913"]\n')
    git(p.bundle, "add", ".ruff.toml")
    git(p.bundle, "commit", "-qm", "Existing lint configuration")
    git(p.bundle, "push", "origin", "dev")
    p.task["repositories"] = [str(p.bundle)]
    root = Path(publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)["worktree"])
    (root / "chosen.py").write_text("def chosen(a, b, c, d, e, f, g, h):\n    return a, b, c, d, e, f, g, h\n")
    git(root, "add", "chosen.py")
    git(root, "commit", "-qm", "Excess arguments")
    monkeypatch.chdir(root)
    assert publish_gate.main() == 1


def test_fallback_grades_a_literal_leading_dash_filename(repositories, monkeypatch):
    from pathlib import Path

    from scripts.swarm import publish_gate

    p = repositories
    p.task["repositories"] = [str(p.bundle)]
    root = Path(publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)["worktree"])
    (root / "-chosen.py").write_text("value = 1\n")
    git(root, "add", "--", "-chosen.py")
    git(root, "commit", "-qm", "Literal source filename")
    monkeypatch.chdir(root)
    assert publish_gate.main() == 0


BRANCHY = "def branchy(value):\n    result = 0\n" + "".join(
    f"    if value == {n}:\n        result += 1\n" for n in range(13)
)
OFFENDERS = (
    "def wide(a, b, c, d, e, f, g, h):\n    return a, b, c, d, e, f, g, h\n\n\n"
    "def long():\n" + "    print(1)\n" * 300 + "\n\n" + BRANCHY + "    return result\n\n\n"
)
OFFENDERS += "print(1)\n" * (3001 - OFFENDERS.count("\n"))
FRESH = "\n\nclass Holder:\n    def fresh(self, a, b, c, d, e, f, g, h):\n        return a, b, c, d, e, f, g, h\n"


def unchanged_edit(source):
    return source[: -len("print(1)\n")] + "print(2)\n"


def grown_branches(source):
    return source.replace(BRANCHY, BRANCHY + "    if value == 13:\n        result += 1\n")


@pytest.mark.parametrize(
    "edit, target, reported",
    [
        (unchanged_edit, "tests/deep/test_chosen.py", None),
        (unchanged_edit, "tests/deep/test_moved.py", None),
        (
            lambda source: source + "print(1)\n",
            "tests/deep/test_chosen.py",
            "tests/deep/test_chosen.py: file lines grew from 3001 to 3002",
        ),
        (
            lambda source: source.replace("def long():\n", "def long():\n    print(1)\n"),
            "tests/deep/test_chosen.py",
            "tests/deep/test_chosen.py: long lines grew from 301 to 302",
        ),
        (
            lambda source: source.replace(
                "h):\n    return a, b, c, d, e, f, g, h\n", "h, i):\n    return a, b, c, d, e, f, g, h, i\n"
            ),
            "tests/deep/test_chosen.py",
            "tests/deep/test_chosen.py: wide PLR0913 grew from 8 to 9",
        ),
        (grown_branches, "tests/deep/test_chosen.py", "tests/deep/test_chosen.py: branchy C901 grew from 14 to 15"),
        (grown_branches, "tests/deep/test_chosen.py", "tests/deep/test_chosen.py: branchy PLR0912 grew from 13 to 14"),
        (
            lambda source: source[: -len("print(1)\n")] + FRESH,
            "tests/deep/test_chosen.py",
            "tests/deep/test_chosen.py: Holder.fresh PLR0913 Too many arguments in function definition (8 > 7)",
        ),
    ],
    ids=[
        "unchanged",
        "renamed",
        "file_growth",
        "function_growth",
        "argument_growth",
        "complexity_growth",
        "branch_growth",
        "new_offender",
    ],
)
def test_fallback_grades_touched_offenders_against_the_merge_base(
    repositories, monkeypatch, capsys, edit, target, reported
):
    from pathlib import Path

    from scripts import ci_prepush
    from scripts.swarm import publish_gate

    p = repositories
    (p.bundle / "tests" / "deep").mkdir(parents=True)
    (p.bundle / "tests" / "deep" / "test_chosen.py").write_text(OFFENDERS)
    git(p.bundle, "add", "tests/deep/test_chosen.py")
    git(p.bundle, "commit", "-qm", "Existing offenders")
    git(p.bundle, "push", "origin", "dev")
    p.task["repositories"] = [str(p.bundle)]
    root = Path(publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)["worktree"])
    git(root, "config", "diff.renames", "false")
    if target != "tests/deep/test_chosen.py":
        git(root, "mv", "tests/deep/test_chosen.py", target)
    (root / target).write_text(edit(OFFENDERS))
    git(root, "add", target)
    git(root, "commit", "-qm", "Touch offenders")
    monkeypatch.chdir(root)
    assert publish_gate.main() == (0 if reported is None else 1)
    output = capsys.readouterr().out
    assert ci_prepush.passed(root) is (reported is None)
    if reported is None:
        assert output.endswith("Graded 1 changed Python files\n")
    else:
        assert f"{reported}\n" in output


def test_fallback_keeps_same_named_offenders_apart(repositories, monkeypatch, capsys):
    from pathlib import Path

    from scripts.swarm import publish_gate

    p = repositories
    body = "import sys\n\nif sys.platform:\n\n    def run():\n{long}else:\n\n    def run():\n{other}"
    other = "        print(2)\n" * 304
    (p.bundle / "chosen.py").write_text(body.format(long="        print(1)\n" * 310, other=other))
    git(p.bundle, "add", "chosen.py")
    git(p.bundle, "commit", "-qm", "Same named functions")
    git(p.bundle, "push", "origin", "dev")
    p.task["repositories"] = [str(p.bundle)]
    root = Path(publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)["worktree"])
    (root / "chosen.py").write_text(body.format(long="        print(1)\n" * 311, other=other))
    git(root, "add", "chosen.py")
    git(root, "commit", "-qm", "Grow the first")
    monkeypatch.chdir(root)
    assert publish_gate.main() == 1
    assert "chosen.py: run lines grew from 311 to 312\n" in capsys.readouterr().out


@pytest.mark.parametrize(
    "base_name, status", [("notes.txt", "R"), ("chosen.py", "M")], ids=["renamed_prose", "repaired_source"]
)
def test_fallback_grades_an_unparsable_base_as_new(repositories, monkeypatch, base_name, status):
    from pathlib import Path

    from scripts.swarm import publish_gate

    p = repositories
    source = "".join(f"value_{n} = {n}\n" for n in range(20))
    wide = "def wide(a, b, c, d, e, f, g, h):\n    return a, b, c, d, e, f, g, h\n"
    (p.bundle / base_name).write_text(source + "not python at all\n")
    (p.bundle / "later.py").write_text(wide)
    git(p.bundle, "add", base_name, "later.py")
    git(p.bundle, "commit", "-qm", "Unparsable base")
    git(p.bundle, "push", "origin", "dev")
    p.task["repositories"] = [str(p.bundle)]
    root = Path(publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)["worktree"])
    if base_name != "chosen.py":
        git(root, "mv", base_name, "chosen.py")
    (root / "chosen.py").write_text(source)
    (root / "later.py").write_text(wide + "\n\nvalue = 1\n")
    git(root, "add", "chosen.py", "later.py")
    git(root, "commit", "-qm", "Valid source")
    assert status in {line[0] for line in git(root, "diff", "--name-status", "-M", "HEAD~1", "HEAD").splitlines()}
    monkeypatch.chdir(root)
    assert publish_gate.main() == 0


def test_prepare_and_publish_resolve_a_repository_recorded_on_another_host(repositories, monkeypatch, tmp_path):
    from pathlib import Path

    p = repositories
    monkeypatch.setenv("HIVE_REPO_ROOT", str(tmp_path / "empty"))
    foreign = f"/srv/workstation/dev/{p.bundle.name}"
    p.task["repositories"] = [foreign]
    fields = publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)
    root = Path(fields["worktree"])
    assert (fields["repository"], root) == (str(p.bundle), Path(f"{p.bundle}-worktree"))
    install_gate(root)
    (root / "chosen.txt").write_text("after")
    monkeypatch.chdir(root)
    first = publish.publish("swarm", p.agent, str(p.swarm), p.ledger, "Change bundle", ["chosen.txt"])
    assert first["worktree"] == str(root)
    assert git(p.bundle, "ls-remote", "origin", "refs/heads/engineer-test").split()[0] == git(root, "rev-parse", "HEAD")
    (root / "chosen.txt").write_text("again")
    monkeypatch.chdir(p.swarm)
    second = publish.publish("swarm", p.agent, str(p.swarm), p.ledger, "Change from primary", ["chosen.txt"])
    assert second["worktree"] == str(root)
    assert git(p.bundle, "ls-remote", "origin", "refs/heads/engineer-test").split()[0] == git(root, "rev-parse", "HEAD")


def test_prepare_finds_a_foreign_repository_in_the_hive_checkout_root(repositories, monkeypatch, tmp_path):
    p = repositories
    monkeypatch.setenv("HIVE_REPO_ROOT", str(tmp_path))
    p.task["repositories"] = ["git@github.com:The-Cloud-Clockwork/AgentiHooks-Bundle.git"]
    fields = publish.prepare("swarm", p.agent, str(tmp_path / "elsewhere" / "agentihooks"), p.ledger)
    assert fields["repository"] == str(p.bundle)


def test_prepare_uses_a_recorded_checkout_present_here_outside_the_search(repositories, monkeypatch, tmp_path):
    p = repositories
    monkeypatch.setenv("HIVE_REPO_ROOT", str(tmp_path / "empty"))
    copy = tmp_path / "scratch" / "copy"
    git(tmp_path, "clone", "-q", str(tmp_path / "agentihooks-bundle.git"), str(copy))
    p.task["repositories"] = [str(copy)]
    assert publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)["repository"] == str(copy)


def test_publish_from_a_worktree_skips_a_declared_repository_missing_here(repositories, monkeypatch, tmp_path):
    from pathlib import Path

    p = repositories
    monkeypatch.setenv("HIVE_REPO_ROOT", str(tmp_path / "empty"))
    p.task["repositories"] = [str(p.bundle)]
    root = publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)["worktree"]
    install_gate(Path(root))
    p.task["repositories"] = ["/srv/workstation/dev/agentibrain-kernel", str(p.bundle)]
    monkeypatch.chdir(root)
    result = publish.publish("swarm", p.agent, str(p.swarm), p.ledger, "Gate bundle", ["chosen.txt"])
    assert result["worktree"] == root


def test_prepare_reuses_a_branch_recorded_under_another_host_path(repositories, monkeypatch, tmp_path):
    p = repositories
    monkeypatch.setenv("HIVE_REPO_ROOT", str(tmp_path / "empty"))
    p.task["repositories"] = [str(p.bundle)]
    root = publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)["worktree"]
    git(root, "branch", "-m", "prior-task-branch")
    foreign = "/srv/workstation/dev/AgentiHooks-Bundle"
    p.task.update(repositories=[foreign], repository_branches={foreign: "prior-task-branch"})
    p.task.pop("branch", None)
    result = publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)
    assert (result["worktree"], result["branch"]) == (root, "prior-task-branch")


def test_prepare_prefers_this_host_branch_record_over_a_same_named_foreign_one(repositories, monkeypatch, tmp_path):
    p = repositories
    monkeypatch.setenv("HIVE_REPO_ROOT", str(tmp_path / "empty"))
    p.task["repositories"] = [str(p.bundle)]
    first = publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)
    git(p.bundle, "push", "origin", "dev:refs/heads/stale-branch")
    git(p.bundle, "fetch", "origin")
    foreign = f"/srv/workstation/dev/{p.bundle.name}"
    p.task["repository_branches"] = {foreign: "stale-branch", str(p.bundle): "engineer-test"}
    p.task.pop("branch", None)
    result = publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)
    assert (result["worktree"], result["branch"]) == (first["worktree"], "engineer-test")


@pytest.mark.parametrize("copies", [0, 2])
def test_prepare_refuses_a_foreign_repository_without_one_local_checkout(repositories, monkeypatch, tmp_path, copies):
    from scripts.swarm.store import SwarmError

    p = repositories
    hive = tmp_path / "hive"
    hive.mkdir()
    monkeypatch.setenv("HIVE_REPO_ROOT", str(hive))
    name = "agentihooks-bundle" if copies else "agentibrain-kernel"
    if copies:
        git(hive, "clone", "-q", str(tmp_path / "agentihooks-bundle.git"), name)
    foreign = f"/srv/workstation/dev/{name}"
    p.task["repositories"] = [foreign]
    with pytest.raises(SwarmError) as error:
        publish.prepare("swarm", p.agent, str(p.swarm), p.ledger)
    assert str(error.value) == f"repository {foreign} has {copies} checkouts named {name} on this host"
