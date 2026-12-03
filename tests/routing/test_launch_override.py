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
