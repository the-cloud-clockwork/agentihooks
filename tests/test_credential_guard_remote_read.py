"""A plain read of a credential file another machine runs is refused in quotes as it is without them."""

import pytest

from hooks.context import credential_guard as guard

pytestmark = pytest.mark.unit

RUNNERS = [
    "ssh host '{}'",
    'ssh host "{}"',
    "ssh -p 2222 -i key user@host '{}'",
    "ssh host -- '{}'",
    "sudo ssh host '{}'",
    "ssh host \"bash -c '{}'\"",
    "ssh host 'sh -c \"{}\"'",
    "ssh host \"docker exec web sh -c '{}'\"",
    "ssh host <<'EOF'\n{}\nEOF",
    "docker exec web sh -c '{}'",
    'docker exec web bash -lc "{}"',
    "docker exec web ash -c '{}'",
    "docker compose exec -T web sh -c '{}'",
    "docker run --rm alpine sh -c '{}'",
    "kubectl exec pod -- sh -c '{}'",
    'kubectl -n shop exec deploy/web -c app -- ash -c "{}"',
]

READS = [
    ("cat /srv/app/.env", "/srv/app/.env"),
    ("cd /srv/app && cat .env", ".env"),
    ("cd /srv/app; head -3 stack.env", "stack.env"),
    ("cat /srv/app/.env | head -2", "/srv/app/.env"),
    ("grep KEY /srv/app/.env.local", "/srv/app/.env.local"),
    ("sudo cat /srv/app/.env", "/srv/app/.env"),
    ("cat ~/.netrc", "~/.netrc"),
]

SAFE_COMMANDS = [
    "cat /srv/app/.env.example",
    "cd /srv/app && cat .env.sample",
    "cat /srv/app/main.py",
    "cd /srv/app && head -3 README.md | tail -1",
    "grep -n timeout /srv/app/main.py",
]

NAMING_COMMANDS = ["ls -la /srv/app/.env", "find /srv/app -name .env", "wc -l /srv/app/.env"]


def _refusal(command: str) -> str | None:
    return guard.decide({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": "/srv"})


@pytest.mark.parametrize("runner", RUNNERS)
@pytest.mark.parametrize(("read", "path"), READS)
@pytest.mark.feature("credential-guard-remote-read")
def test_a_quoted_read_of_a_credential_file_on_another_machine_is_refused(runner: str, read: str, path: str) -> None:
    refusal = _refusal(runner.format(read)) or ""
    assert refusal.startswith("BLOCKED: reading ")
    assert path in refusal.splitlines()[0]


@pytest.mark.parametrize("runner", RUNNERS)
@pytest.mark.parametrize("command", SAFE_COMMANDS)
@pytest.mark.feature("credential-guard-remote-read")
def test_a_remote_command_that_reads_no_credential_file_passes(runner: str, command: str) -> None:
    assert _refusal(runner.format(command)) is None


@pytest.mark.parametrize("runner", ["ssh host '{}'", 'ssh host "{}"', "docker exec web ash -c '{}'"])
@pytest.mark.parametrize("command", NAMING_COMMANDS)
@pytest.mark.feature("credential-guard-remote-read")
def test_a_remote_command_that_only_names_a_credential_file_passes(runner: str, command: str) -> None:
    assert _refusal(runner.format(command)) is None


@pytest.mark.parametrize(
    "command",
    [
        "ssh host cat /srv/app/.env",
        "ssh host timeout 5 cat /srv/app/.env",
        "docker exec web cat /srv/app/.env",
        "kubectl exec pod -- cat /srv/app/.env",
    ],
)
@pytest.mark.feature("credential-guard-remote-read")
def test_the_bare_form_stays_refused(command: str) -> None:
    assert _refusal(command) == _refusal("cat /srv/app/.env")


@pytest.mark.parametrize("read", ["timeout 5 cat /srv/app/.env", "if true; then cat /srv/app/.env; fi"])
@pytest.mark.feature("credential-guard-remote-read")
def test_quotes_hide_no_read_the_bare_form_shows(read: str) -> None:
    assert _refusal(f"ssh host '{read}'") == _refusal("cat /srv/app/.env")


@pytest.mark.parametrize(
    "command",
    [
        'ssh host "$COMMAND"',
        "ssh host 'cat $FILE'",
        "ssh host 'cat \"/srv/app/main.py'",
        "ssh host",
        "ssh host 'cat > /srv/app/note' <<'EOF'\ncat /srv/app/.env\nEOF",
        "echo \"ssh host 'cat /srv/app/.env'\"",
        "docker run --rm --env-file .env alpine cat /srv/app/main.py",
        "ssh host 'cd /srv/app && docker compose --env-file .env up -d'",
    ],
)
@pytest.mark.feature("credential-guard-remote-read")
def test_a_command_that_shows_no_read_is_judged_as_before(command: str) -> None:
    assert _refusal(command) is None
