"""The guard that keeps a swarm master or slave and its sub agents from opening a pull request into a dev that takes a
direct push."""

import io
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from hooks.context import conditions
from profiles.package.roles._guards import no_dev_pull_request as guard

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]

HOOKS = "The-Cloud-Clockwork/agentihooks"
BUNDLE = "the-cloud-clockwork/agentihooks-bundle"
OTHER = "the-cloud-clockwork/antoncore"
GRAPHQL = 'mutation { createPullRequest(input: {repositoryId: "R", baseRefName: "%s", headRefName: "b"}) { id } }'


def checkout(folder: Path, repository: str) -> Path:
    folder.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(folder)], check=True)
    url = f"git@github.com:{repository}.git"
    subprocess.run(["git", "-C", str(folder), "remote", "add", "origin", url], check=True)
    return folder


@pytest.fixture
def master(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "sw")
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", "master")
    monkeypatch.delenv("GH_REPO", raising=False)


@pytest.fixture
def repo(tmp_path: Path, master: None) -> Path:
    return checkout(tmp_path / "agentihooks", HOOKS)


def bash(command: str, cwd: Path, **more: Any) -> dict[str, Any]:
    return {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(cwd), "session_id": "s", **more}


def mcp(base: str, repository: str, tool: str = "mcp__gateway-tools__github-create_pull_request") -> dict[str, Any]:
    owner, name = repository.split("/")
    inputs = {"owner": owner, "repo": name, "base": base, "head": "b", "title": "t"}
    return {"tool_name": tool, "tool_input": inputs, "cwd": "/", "session_id": "s"}


@pytest.mark.feature("no-dev-pull-request")
@pytest.mark.parametrize(
    "command",
    [
        "gh pr create --base dev --title t --body b",
        "gh pr create --base=dev --draft",
        "gh pr create -B dev",
        "gh pr create -Bdev",
        "gh pr new --base dev",
        "git push -u origin HEAD && gh pr create --base dev --fill",
        "bash -c 'gh pr create --base dev --fill'",
        f"gh -R {HOOKS} pr create --base dev",
        f"gh --repo={HOOKS} pr create --base dev",
        f"gh pr create --repo https://github.com/{BUNDLE} --base dev",
        f"gh api repos/{HOOKS}/pulls -f base=dev -f head=b -f title=t",
        f"gh api --method POST /repos/{BUNDLE}/pulls --raw-field base=dev",
        "gh api 'repos/{owner}/{repo}/pulls' -f base=dev -f head=b",
        f"gh api graphql -f query='{GRAPHQL % 'dev'}'",
        "gh api graphql -f query='mutation($base: String!) { createPullRequest }' -f base=dev",
    ],
)
def test_a_master_is_refused_a_pull_request_into_dev(repo: Path, command: str) -> None:
    reason = guard.deny_reason(bash(command, repo))

    assert '"No pull request, no merge queue"' in reason
    assert "As soon as the local prepush check passes" in reason and "proofs.yml" not in reason
    assert "git push origin HEAD:dev" in reason


@pytest.mark.feature("no-dev-pull-request")
@pytest.mark.parametrize(
    "command",
    [
        "gh pr create --base main --fill",
        "gh pr create --base master --fill",
        "gh pr create --base v1 --fill",
        "gh pr create --fill",
        "gh pr create --base develop --fill",
        f"gh pr create --repo {OTHER} --base dev --fill",
        "gh pr list --base dev",
        "gh pr view 12",
        "gh",
        f"gh api repos/{HOOKS}/pulls",
        f"gh api -X GET repos/{HOOKS}/pulls -f base=dev",
        f"gh api repos/{HOOKS}/pulls -f base=main -f head=dev",
        f"gh api repos/{HOOKS}/pulls/12/comments -f body=dev",
        f"gh api repos/{OTHER}/pulls -f base=dev",
        f"gh api graphql -f query='{GRAPHQL % 'main'}'",
        "gh api graphql -f query='query { viewer { login } }' -f base=dev",
        "echo 'gh pr create --base dev'",
        "git commit -m 'gh pr create --base dev'",
    ],
)
def test_every_other_command_passes(repo: Path, command: str) -> None:
    assert guard.deny_reason(bash(command, repo)) == ""


@pytest.mark.feature("no-dev-pull-request")
def test_the_repository_is_the_one_the_command_runs_in(tmp_path: Path, repo: Path) -> None:
    other = checkout(tmp_path / "antoncore", OTHER)

    assert guard.deny_reason(bash("gh pr create --base dev", other)) == ""
    assert guard.deny_reason(bash(f"cd {repo} && gh pr create --base dev", other)) == guard.REASON
    assert guard.deny_reason(bash(f"cd {other} && gh pr create --base dev", repo)) == ""


@pytest.mark.feature("no-dev-pull-request")
def test_a_folder_with_no_github_origin_passes(tmp_path: Path, master: None) -> None:
    assert guard.deny_reason(bash("gh pr create --base dev", tmp_path)) == ""


@pytest.mark.feature("no-dev-pull-request")
def test_the_repository_variable_of_gh_counts(tmp_path: Path, master: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GH_REPO", BUNDLE)

    assert guard.deny_reason(bash("gh pr create --base dev", tmp_path)) == guard.REASON


@pytest.mark.feature("no-dev-pull-request")
def test_a_git_that_cannot_run_names_no_repository(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))

    assert guard.checkout_repository(tmp_path) == ""


@pytest.mark.feature("no-dev-pull-request")
@pytest.mark.parametrize(
    "body,refused", [('{"base": "dev"}', True), ('{"base": "main"}', False), ("[]", False), ("no json", False)]
)
def test_the_body_file_of_an_api_call_is_read(repo: Path, body: str, refused: bool) -> None:
    (repo / "pull.json").write_text(body)

    assert bool(guard.deny_reason(bash(f"gh api repos/{HOOKS}/pulls --input pull.json", repo))) is refused


@pytest.mark.feature("no-dev-pull-request")
@pytest.mark.parametrize("base,refused", [("dev", True), ("main", False)])
@pytest.mark.parametrize("command", ["gh api graphql --input body.json", "gh api graphql -F query=@body.json"])
def test_the_query_file_of_a_graphql_call_is_read(repo: Path, command: str, base: str, refused: bool) -> None:
    (repo / "body.json").write_text(json.dumps({"query": GRAPHQL % base}))

    assert bool(guard.deny_reason(bash(command, repo))) is refused


@pytest.mark.feature("no-dev-pull-request")
def test_an_ssh_host_alias_still_names_the_repository(tmp_path: Path, master: None) -> None:
    folder = checkout(tmp_path / "alias", HOOKS)
    url = f"git@github.com-work:{HOOKS}.git"
    subprocess.run(["git", "-C", str(folder), "remote", "set-url", "origin", url], check=True)

    assert guard.deny_reason(bash("gh pr create --base dev", folder)) == guard.REASON


@pytest.mark.feature("no-dev-pull-request")
def test_a_missing_body_file_passes(repo: Path) -> None:
    assert guard.deny_reason(bash(f"gh api repos/{HOOKS}/pulls --input gone.json", repo)) == ""


@pytest.mark.feature("no-dev-pull-request")
@pytest.mark.parametrize("tool", ["mcp__gateway-tools__github-create_pull_request", "mcp__github__create_pull_request"])
def test_the_github_tool_is_judged_by_its_base_and_repository(master: None, tool: str) -> None:
    assert guard.deny_reason(mcp("dev", HOOKS, tool)) == guard.REASON
    assert guard.deny_reason(mcp("dev", BUNDLE, tool)) == guard.REASON
    assert guard.deny_reason(mcp("dev", OTHER, tool)) == ""
    assert guard.deny_reason(mcp("main", HOOKS, tool)) == ""


@pytest.mark.feature("no-dev-pull-request")
def test_another_tool_passes(master: None) -> None:
    assert guard.deny_reason(mcp("dev", HOOKS, "mcp__github__create_pull_request_review")) == ""


@pytest.mark.feature("no-dev-pull-request")
def test_a_sub_agent_of_the_master_is_refused_and_another_seat_is_not(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    call = bash("gh pr create --base dev", repo, agent_id="a1")

    assert guard.deny_reason(call) == guard.REASON
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", "eng-1")
    assert guard.deny_reason(call) == ""


@pytest.mark.feature("no-dev-pull-request")
@pytest.mark.parametrize("swarm,task,refused", [("sw", "slave", True), ("", "slave", False), ("sw", "enslaved", False)])
def test_a_slave_seat_is_refused_only_in_its_swarm(
    repo: Path, monkeypatch: pytest.MonkeyPatch, swarm: str, task: str, refused: bool
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_SWARM", swarm)
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", task)

    assert guard.deny_reason(bash("gh pr create --base dev", repo)) == (guard.REASON if refused else "")


@pytest.mark.feature("no-dev-pull-request")
@pytest.mark.parametrize("base,code", [("dev", 2), ("main", 0)])
def test_main_answers_with_the_condition_exit_code(
    master: None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], base: str, code: int
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(mcp(base, HOOKS))))

    assert guard.main() == code
    assert capsys.readouterr().err == (f"{guard.REASON}\n" if code else "")


@pytest.mark.feature("no-dev-pull-request")
@pytest.mark.parametrize("text", ["not json", json.dumps(bash('gh pr create --base dev "', Path("/")))])
def test_a_payload_or_command_it_cannot_parse_passes(master: None, monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(text))

    assert guard.main() == 0


@pytest.mark.feature("no-dev-pull-request")
@pytest.mark.parametrize("sub_agent", [{}, {"agent_id": "a1"}])
@pytest.mark.parametrize(
    "case",
    [
        ("master", "master", HOOKS, "dev", True),
        ("master", "master-2", BUNDLE, "dev", True),
        ("master", "master", HOOKS, "main", False),
        ("master", "master", OTHER, "dev", False),
        ("master", "slave", HOOKS, "dev", True),
        ("master", "slave-2", BUNDLE, "dev", True),
        ("master", "slave", HOOKS, "main", False),
        ("master", "eng-1", HOOKS, "dev", False),
        ("engineer", "eng-1", HOOKS, "dev", False),
    ],
)
def test_the_master_roles_condition_judges_the_call_before_it_runs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sub_agent: dict[str, str],
    case: tuple[str, str, str, str, bool],
) -> None:
    role, task, repository, base, refused = case
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "sw")
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", task)
    monkeypatch.setenv("PYTHONPATH", str(ROOT))
    monkeypatch.delenv("GH_REPO", raising=False)
    layer = ROOT / "profiles" / "package" / "roles" / role / ".claude" / "conditions"
    entries, _ = conditions.scan_layers([(f"profile:{role}", layer)])
    index = conditions.build_index([entry for entry in entries if entry["file"].endswith("-no_dev_pull_request.py")])
    folder = checkout(tmp_path / "work", repository)

    for call in (bash(f"gh pr create --base {base} --fill", folder), mcp(base, repository)):
        payload = {**call, "cwd": str(folder), **sub_agent}
        found = conditions.matching("pre", payload["tool_name"], payload["tool_input"], index)
        assert len(found) == (role == "master")
        codes = [conditions.execute(entry, "pre", payload, 30).get("returncode") for entry in found]
        assert codes == ([2 if refused else 0] if found else [])
