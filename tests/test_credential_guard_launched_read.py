"""A plain read of a credential file is refused behind a launcher, in a shell if or in brackets as the bare read is."""

import pytest

from hooks.context import credential_guard as guard

pytestmark = pytest.mark.unit

LAUNCHED = [
    "timeout 5 {}",
    "timeout -s KILL 5 {}",
    "timeout -k 5 --signal=INT 10s {}",
    'timeout "$LIMIT" {}',
    "timeout 5 \\\n  {}",
    "/usr/bin/timeout 5 {}",
    "nohup {}",
    "nice {}",
    "nice -n 10 {}",
    "nice -5 {}",
    "stdbuf -oL {}",
    "stdbuf -o L {}",
    "setsid -w {}",
    "time -p {}",
    "exec {}",
    "exec -a name {}",
    "doas -u root {}",
    "busybox {}",
    "command -p {}",
    "/usr/bin/env {}",
    "xargs {}",
    "echo x | xargs -n 1 {}",
    "xargs -I {{}} -a list timeout 5 {}",
    "sudo timeout 5 {}",
    "timeout 5 sudo -n -u git {}",
    "nohup NAME=value nice {}",
]

BRANCHES = [
    "if true; then {}; fi",
    "if true; then\n  {}\nfi",
    "if {}; then :; fi",
    "if false; then :; else {}; fi",
    "if false; then :; elif {}; then :; fi",
    "while {}; do break; done",
    "until {}; do :; done",
    "for i in 1; do {}; done",
    "! {}",
]

GROUPS = [
    "({})",
    "( {} )",
    "(({}))",
    "({}) | head -1",
    "({})2>/dev/null",
    "(cd /srv; {})",
    "(cd /srv && {})",
    "{{ {}; }}",
    "{{ {}; }} | head -1",
    "if({}); then :; fi",
    "time ({})",
    "if true; then (timeout 5 {}); fi",
    "if true; then {{ {}; }}; fi",
    'echo "$( ({}) )"',
]

SCRIPTS = [
    "timeout 5 bash -c '{}'",
    "timeout 5 bash -c 'nice {}'",
    "bash -c '({})'",
    "(sh -c '{}')",
    "xargs -n 1 sh -c '{}'",
    "ssh host '({})'",
    "timeout 5 docker exec web {}",
    "(bash <<'EOF'\n{}\nEOF\n)",
    "if true; then bash <<'EOF'\n{}\nEOF\nfi",
]

FORMS = [*LAUNCHED, *BRANCHES, *GROUPS, *SCRIPTS, "(<.env cat)"]

SAFE_COMMANDS = [
    "cat .env.example",
    "cat .env.sample",
    "head -3 main.py",
    "ls -la .env",
    "test -f .env",
    "wc -l .env",
    "grep -c KEY .env",
    "grep -q KEY .env",
    "rm .env",
    "echo cat .env",
    "git status --short .env",
    "docker run --env-file .env image",
    "find . -name .env",
]


def _refusal(command: str) -> str | None:
    return guard.decide({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": "/srv"})


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.feature("credential-guard-launched-read")
def test_a_read_of_a_dotenv_the_form_starts_gets_the_refusal_of_the_bare_read(form: str) -> None:
    refusal = _refusal("cat .env")
    assert refusal and refusal.startswith("BLOCKED: reading .env via shell")
    assert _refusal(form.format("cat .env")) == refusal


@pytest.mark.parametrize("read", ["cat < .env", "source .env", "head -2 ~/.netrc", "cat *.env", "git show HEAD:.env"])
@pytest.mark.parametrize("form", ["timeout 5 {}", "xargs {}", "({})", "if true; then {}; fi", "{{ {}; }}"])
@pytest.mark.feature("credential-guard-launched-read")
def test_every_kind_of_read_is_refused_in_the_forms(form: str, read: str) -> None:
    refusal = _refusal(read)
    assert refusal and refusal.startswith("BLOCKED: reading ")
    assert _refusal(form.format(read)) == refusal


@pytest.mark.parametrize("command", SAFE_COMMANDS)
@pytest.mark.parametrize("form", [*LAUNCHED, *BRANCHES, *GROUPS])
@pytest.mark.feature("credential-guard-launched-read")
def test_a_sample_file_or_a_command_that_only_names_a_dotenv_passes(form: str, command: str) -> None:
    assert _refusal(form.format(command)) is None


@pytest.mark.parametrize(
    "command",
    [
        "command -v cat .env",
        "timeout 5 command -V cat .env",
        "timeout",
        "timeout 5",
        "nice -n",
        "xargs",
        "xargs -n 1",
        "()",
        "cat !(.env)",
        "files=(cat .env)",
        "if [[ ( -f .env ) ]]; then echo yes; fi",
        "find . \\( -name .env \\) -print",
        "diff <(cat a) <(cat b)",
        'git commit -m "refuse (cat .env)"',
        "echo note # (cat .env)",
        "timeout 5 tee note.md <<'EOF'\ncat .env\nEOF",
        "(cat <<'EOF'\ncat .env\nEOF\n)",
        "for name in $(compgen -v); do awk -v n=$name 'NR == n' main.py; done",
    ],
)
@pytest.mark.feature("credential-guard-launched-read")
def test_a_form_that_starts_no_read_passes(command: str) -> None:
    assert _refusal(command) is None


@pytest.mark.parametrize(
    ("command", "refused"),
    [
        ("find . -name '*.py' | xargs -n 1 cat", False),
        ("find . -name '*.env' | xargs cat", True),
        ("find . -name '*.env' | xargs -n 1 cat", True),
        ("find . -name '*.env' | xargs -n 1 timeout 5 cat", True),
        ("find . -name '*.env' | xargs -n 1 ls", False),
        ("find . -name '*.env' | timeout 5 xargs cat", True),
    ],
)
@pytest.mark.feature("credential-guard-launched-read")
def test_xargs_still_reads_the_files_a_find_names(command: str, refused: bool) -> None:
    assert bool(_refusal(command)) is refused
