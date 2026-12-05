import pytest

from scripts.routing import launch_override


@pytest.mark.feature("custom-launch-command")
def test_no_override_is_a_blank_string() -> None:
    assert launch_override.command("claude", {}) == ""
    assert launch_override.command("claude", {"AGENTIHOOKS_CUSTOM_LAUNCH_AGENT_COMMAND_CC": "   "}) == ""


@pytest.mark.feature("custom-launch-command")
def test_each_harness_reads_its_own_variable() -> None:
    environ = {
        "AGENTIHOOKS_CUSTOM_LAUNCH_AGENT_COMMAND_CC": "claude-api",
        "AGENTIHOOKS_CUSTOM_LAUNCH_AGENT_COMMAND_CX": "codex-api",
    }
    assert launch_override.command("claude", environ) == "claude-api"
    assert launch_override.command("codex", environ) == "codex-api"
    assert launch_override.command("program", environ) == ""


@pytest.mark.feature("custom-launch-command")
def test_wrap_builds_a_login_shell_command_forwarding_the_rest() -> None:
    wrapped = launch_override.wrap("claude-api", ["claude", "--dangerously-skip-permissions", "--model", "sonnet"], {})
    assert wrapped == [
        "/bin/bash",
        "-lic",
        'claude-api "$@"',
        "agentihooks-custom",
        "--dangerously-skip-permissions",
        "--model",
        "sonnet",
    ]


@pytest.mark.feature("custom-launch-command")
def test_wrap_uses_the_callers_shell_when_set() -> None:
    wrapped = launch_override.wrap("claude-api", ["claude"], {"SHELL": "/usr/bin/zsh"})
    assert wrapped[0] == "/usr/bin/zsh"


@pytest.mark.feature("custom-launch-command")
def test_applied_leaves_the_argv_alone_without_an_override() -> None:
    argv = ["claude", "--model", "sonnet"]
    assert launch_override.applied("claude", argv, {"AGENTIHOOKS_CUSTOM_LAUNCH_AGENT_COMMAND_CX": "codex-api"}) == argv


@pytest.mark.feature("custom-launch-command")
def test_applied_wraps_the_argv_in_the_harness_override() -> None:
    environ = {"AGENTIHOOKS_CUSTOM_LAUNCH_AGENT_COMMAND_CX": "codex-api", "SHELL": "/bin/zsh"}
    assert launch_override.applied("codex", ["codex", "exec"], environ) == [
        "/bin/zsh",
        "-lic",
        'codex-api "$@"',
        "agentihooks-custom",
        "exec",
    ]


@pytest.mark.feature("custom-launch-command")
@pytest.mark.parametrize(
    ("environ", "expected"),
    [
        ({}, ("claude", ["claude", "--resume"])),
        (
            {"AGENTIHOOKS_CUSTOM_LAUNCH_AGENT_COMMAND_CC": "claude-api", "SHELL": "/bin/sh"},
            ("/bin/sh", ["/bin/sh", "-lic", 'claude-api "$@"', "agentihooks-custom", "--resume"]),
        ),
    ],
)
def test_execvpe_execs_the_applied_argv_with_the_given_environment(
    monkeypatch: pytest.MonkeyPatch, environ: dict[str, str], expected: tuple[str, list[str]]
) -> None:
    executed: list[tuple[str, list[str], dict[str, str]]] = []
    monkeypatch.setattr(
        launch_override.os, "execvpe", lambda binary, argv, env: executed.append((binary, argv, dict(env)))
    )
    launch_override.execvpe("claude", ["claude", "--resume"], environ)
    assert executed == [(*expected, environ)]
