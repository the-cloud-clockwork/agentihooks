"""A recursive search another machine runs passes only when the command keeps credential files out by itself."""

import subprocess
from pathlib import Path

import pytest

from hooks.context import credential_guard as guard

pytestmark = pytest.mark.unit

FIND_FORM = "find . -type f -name '*.py' -exec grep -n NEEDLE {} +"
FULL_EXCLUDES = f"{guard.GREP_EXCLUDES} --exclude=credentials"

OPEN_SEARCHES = [
    "grep -rn NEEDLE /srv/app",
    "grep -R NEEDLE /srv/app",
    "grep -d recurse NEEDLE /srv/app",
    "grep NEEDLE /srv/app --recursive",
    "grep -rn -- NEEDLE /srv/app",
    "grep -rn --include='*' NEEDLE /srv/app",
    "grep -rn --include='*.env' NEEDLE /srv/app",
    "grep -rn --exclude=.env NEEDLE /srv/app",
    "grep -rn --exclude-dir=.git NEEDLE /srv/app",
    f"grep -rn {guard.GREP_EXCLUDES} NEEDLE /srv/app",
    "timeout 20 grep -rn NEEDLE /srv/app",
    "busybox grep -rn NEEDLE /srv/app",
    "rg NEEDLE /srv/app",
    "ag NEEDLE /srv/app",
    "git grep -n NEEDLE",
    "find /srv/app -type f -exec grep -n NEEDLE {} +",
    "find /srv/app -type f -exec cat {} +",
    "find /srv/app -type f -exec sh -c 'grep -n NEEDLE \"$1\"' _ {} +",
    "find /srv/app -type f -exec grep -q NEEDLE {} ';' -exec cat {} ';'",
    "find /srv/app ! -name '*.py' -exec grep -n NEEDLE {} +",
    "find /srv/app ! '(' -name '*.py' ')' -exec grep -n NEEDLE {} +",
    "find /srv/app -name '*.py' -o -type f -exec grep -n NEEDLE {} +",
    "find /srv/app -name '*.env' -exec grep -n NEEDLE {} +",
    "find /srv/app -iname '*.ENV' -exec grep -n NEEDLE {} +",
    "find /srv/app -path '*/conf/*' -exec grep -n NEEDLE {} +",
    "find /srv/app -name credentials -exec grep -n NEEDLE {} +",
]

CLOSED_SEARCHES = [
    "grep -n NEEDLE /srv/app/main.py",
    "grep -rl NEEDLE /srv/app",
    "grep -rc NEEDLE /srv/app",
    "grep -rn --include='*.py' NEEDLE /srv/app",
    "grep -rn --include='*.py' --include='*.md' NEEDLE /srv/app",
    f"grep -rn NEEDLE {FULL_EXCLUDES} /srv/app",
    "rg -g '*.py' NEEDLE /srv/app",
    "which rg git",
    "rg --version",
    "cat /srv/app/main.py",
    "ls -la /srv/app",
    "git log --grep=NEEDLE",
    "find /srv/app -name .env",
    "find /srv/app -type f",
    "find /srv/app -type f -exec ls -l {} +",
    "find /srv/app -type f -exec grep -l NEEDLE {} +",
    "find /srv/app -type f -name '*.py' -exec grep -n NEEDLE {} +",
    "find /srv/app '(' -name '*.py' -o -name '*.yml' ')' -exec grep -n NEEDLE {} +",
    "find /srv/app -path '*/node_modules' -prune -o -name '*.js' -exec grep -n NEEDLE {} +",
    "find /srv/app -type f ! -name '.env' ! -name '.env.*' ! -name '*.env' ! -name '.[gnp]*' ! -name launch-grant"
    " ! -name credentials -exec grep -n NEEDLE {} +",
]

RUNNERS = [
    "docker exec web {}",
    "docker exec -it -u root -w /srv web {}",
    "docker --context far exec -uroot web {}",
    "docker compose -f stack.yml exec -T web {}",
    "docker-compose exec web {}",
    "docker run --rm -v /srv/app:/srv/app alpine {}",
    "podman exec web {}",
    "kubectl exec pod -- {}",
    "kubectl -n shop exec -it deploy/web -c app -- {}",
    "kubectl exec pod -c app -- \\\n  {}",
    "kubectl exec $(kubectl get pod -o name | head -1) -- {}",
    "oc exec pod -- {}",
    "kubectl --namespace run exec pod -- {}",
    "kubectl -n exec exec -c app pod -- {}",
    "docker --context run exec web {}",
    "docker --debug exec web {}",
    "docker compose --project-name run exec web {}",
    "sudo docker exec web {}",
    "ssh host -- {}",
    "ssh -p 2222 -i key user@host {}",
]


def _verdict(command: str, cwd: Path, *, allow_rewrite: bool = False) -> guard.Verdict:
    payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(cwd)}
    return guard.evaluate(payload, allow_rewrite=allow_rewrite)


def _refused(command: str, cwd: Path) -> bool:
    refusal = _verdict(command, cwd).block or ""
    return "another machine" in refusal and "-exec grep -n" in refusal


@pytest.mark.parametrize("search", OPEN_SEARCHES)
@pytest.mark.feature("credential-guard-remote-search")
def test_a_search_in_a_container_that_can_open_a_credential_file_is_refused(tmp_path: Path, search: str) -> None:
    assert _refused(f"docker exec web {search}", tmp_path)
    assert _refused(f"kubectl exec pod -- {search}", tmp_path)


@pytest.mark.parametrize("search", CLOSED_SEARCHES)
@pytest.mark.feature("credential-guard-remote-search")
def test_a_remote_command_that_prints_no_credential_file_passes(tmp_path: Path, search: str) -> None:
    assert _verdict(f"docker exec web {search}", tmp_path) == guard.ALLOW
    assert _verdict(f"kubectl exec pod -- {search}", tmp_path) == guard.ALLOW
    assert _verdict(f'ssh host "{search}"', tmp_path) == guard.ALLOW


@pytest.mark.parametrize("runner", RUNNERS)
@pytest.mark.feature("credential-guard-remote-search")
def test_every_way_to_another_machine_is_judged(tmp_path: Path, runner: str) -> None:
    assert _refused(runner.format("grep -rn NEEDLE /srv/app"), tmp_path)
    assert _refused(runner.format("sh -c 'cd /srv/app && grep -rn NEEDLE .'"), tmp_path)
    assert _verdict(runner.format("grep -n NEEDLE /srv/app/main.py"), tmp_path) == guard.ALLOW
    assert _verdict(runner.format("grep -rn --include='*.py' NEEDLE /srv/app"), tmp_path) == guard.ALLOW


@pytest.mark.parametrize(
    "command",
    [
        "ssh host 'grep -rn NEEDLE /srv/app'",
        'ssh host "cd /srv/app; grep -rn NEEDLE ."',
        "ssh host 'docker exec web grep -rn NEEDLE /srv/app'",
        "ssh host 'X=$(grep -rn NEEDLE /srv/app); echo \"$X\"'",
        "ssh host <<'EOF'\ngrep -rn NEEDLE /srv/app\nEOF",
        "ssh host bash -s <<EOF\ngrep -rn NEEDLE /srv/app\nEOF",
        "kubectl exec -i pod -- sh <<'EOF'\ngrep -rn NEEDLE /srv/app\nEOF",
        "cat <<'EOF' | ssh host bash\ngrep -rn NEEDLE /srv/app\nEOF",
        "bash -c 'docker exec web grep -rn NEEDLE /srv/app'",
        "docker exec web ash -c 'grep -rn NEEDLE /srv/app'",
        "docker exec web su app -c 'grep -rn NEEDLE /srv/app'",
        "docker exec web sh -c 'find /srv/app -type f | xargs grep -n NEEDLE'",
        "docker exec web sh -c 'find /srv/app -type f | xargs cat'",
        "docker exec web sh -c 'git ls-files | xargs grep -n NEEDLE'",
        "docker run --rm --entrypoint grep alpine -rn NEEDLE /srv/app",
        "for p in a b; do kubectl exec $p -- grep -rn NEEDLE /srv/app; done",
        "docker ps -q | xargs -I{} docker exec {} grep -rn NEEDLE /srv/app",
        "OUT=$(docker exec web grep -rn NEEDLE /srv/app)",
        "docker exec web grep -rn NEEDLE /srv/app | head -5",
        "docker exec web grep -rn NEEDLE /srv/app & wait",
        "true & docker exec web grep -rn NEEDLE /srv/app",
    ],
)
@pytest.mark.feature("credential-guard-remote-search")
def test_a_remote_search_inside_quotes_a_script_or_a_loop_is_refused(tmp_path: Path, command: str) -> None:
    assert _refused(command, tmp_path)
    assert _verdict(command, tmp_path, allow_rewrite=True).block
    assert guard.decide({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(tmp_path)})


@pytest.mark.parametrize(
    "command",
    [
        "kubectl logs pod | grep -n NEEDLE",
        "kubectl logs pod -c app --since=1h 2>&1 | grep -iE 'error|warn' | head",
        "docker logs web 2>&1 | grep NEEDLE",
        "docker exec web cat /srv/app/main.py | grep -n NEEDLE",
        "ssh host 'ps aux | grep NEEDLE'",
        "ssh host 'journalctl -u web | grep NEEDLE | tail -5'",
        "docker exec web sh -c \"find /srv/app -name '*.py' | xargs grep -n NEEDLE\"",
        "docker exec web sh -c 'grep -n NEEDLE /srv/app/main.py'",
        "ssh host 'cat > /srv/app/note' <<'EOF'\nrun grep -rn NEEDLE . by hand\nEOF",
        "echo 'docker exec web grep -rn NEEDLE /srv/app'",
        "docker build -t web . && docker ps",
    ],
)
@pytest.mark.feature("credential-guard-remote-search")
def test_logs_named_files_and_pipes_into_grep_still_pass(tmp_path: Path, command: str) -> None:
    assert _verdict(command, tmp_path) == guard.ALLOW


@pytest.mark.feature("credential-guard-remote-search")
def test_the_form_the_refusal_shows_passes_and_prints_no_credential_line(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("NEEDLE in code\n")
    (tmp_path / ".env").write_text("NEEDLE=made-up-value\n")
    refusal = _verdict("docker exec web grep -rn NEEDLE /srv/app", tmp_path).block or ""
    assert "find <folder> -type f -name '*.py' -exec grep -n <pattern> {} +" in refusal
    assert FULL_EXCLUDES in refusal
    assert _verdict(f"docker exec web {FIND_FORM}", tmp_path) == guard.ALLOW
    assert _verdict(f'ssh host "{FIND_FORM}"', tmp_path) == guard.ALLOW
    printed = subprocess.run(["bash", "-c", FIND_FORM], cwd=tmp_path, capture_output=True, text=True).stdout
    assert "NEEDLE in code" in printed
    assert "made-up-value" not in printed
