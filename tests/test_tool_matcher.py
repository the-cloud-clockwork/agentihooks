"""Tests for the tool matcher grammar shared by conditions and enforcements."""

import time

import pytest

from hooks.context.tool_matcher import command_heads, parse


class TestParse:
    @pytest.mark.parametrize(
        "token, kinds",
        [
            ("any", ["any"]),
            ("Bash", ["tool"]),
            ("mcp", ["mcp"]),
            ("mcp__gateway-tools", ["mcp_server"]),
            ("mcp__gateway-tools__github-create_pull_request", ["tool"]),
            ("bash.git", ["cli"]),
            ("edit+write", ["tool", "tool"]),
            ("bash.git+mcp", ["cli", "mcp"]),
        ],
    )
    def test_valid(self, token, kinds):
        assert [alt.kind for alt in parse(token).alternatives] == kinds

    def test_token_is_normalized(self):
        assert parse("  Edit+WRITE ").token == "edit+write"

    @pytest.mark.parametrize("token", ["", "  ", "a++b", "+bash", "mcp__", "mcp__srv__", "bash.", "a b", "a*", "a|b"])
    def test_invalid(self, token):
        with pytest.raises(ValueError):
            parse(token)


class TestMatches:
    def test_exact_is_case_insensitive(self):
        assert parse("bash").matches("Bash")
        assert not parse("bash").matches("Read")

    def test_any(self):
        assert parse("any").matches("WebFetch")

    def test_mcp_scopes(self):
        name = "mcp__gateway-tools__github-create_pull_request"
        assert parse("mcp").matches(name)
        assert parse("mcp__gateway-tools").matches(name)
        assert not parse("mcp__gateway").matches(name)
        assert parse(name).matches(name)
        assert not parse("mcp").matches("Bash")

    @pytest.mark.feature("tool-matcher-one-server-two-spellings")
    def test_a_server_matches_in_the_spelling_of_either_harness(self):
        claude = "mcp__playwright-ext-tcc-gmail__browser_click"
        codex = "mcp__playwright_ext_tcc_gmail__browser_click"
        for written in ("mcp__playwright-ext-tcc-gmail", "mcp__playwright_ext_tcc_gmail"):
            assert parse(written).matches(claude)
            assert parse(written).matches(codex)
        assert parse(claude).matches(codex)
        assert parse(codex).matches(claude)
        assert not parse("mcp__playwright-ext-tcc").matches(claude)
        assert not parse("mcp__playwright-ext-tcc-gmail").matches("mcp__playwright-ext-tcc-gmail-2__browser_click")
        assert not parse("web-fetch").matches("web_fetch")

    def test_cli_matches_any_simple_command(self):
        matcher = parse("bash.git")
        assert matcher.matches("Bash", {"command": "cd repo && git push"})
        assert not matcher.matches("Bash", {"command": "echo git"})
        assert not matcher.matches("Read", {"command": "git status"})

    @pytest.mark.feature("tool-matcher-script-behind-shell")
    def test_cli_matches_a_script_behind_bash(self) -> None:
        matcher = parse("bash.argocd+bash.argocd_app.sh")
        assert matcher.matches("Bash", {"command": "scripts/argocd_app.sh sync x"})
        assert matcher.matches("Bash", {"command": "bash scripts/argocd_app.sh sync x"})
        assert not matcher.matches("Bash", {"command": "bash scripts/other.sh argocd_app.sh"})

    def test_alternation(self):
        matcher = parse("edit+write")
        assert matcher.matches("Write") and matcher.matches("Edit")
        assert not matcher.matches("NotebookEdit")


class TestCommandHeads:
    @pytest.mark.parametrize(
        "command, heads",
        [
            ("cd x && git push origin main", {"cd", "git"}),
            ('grep "a; rm x" f | wc -l', {"grep", "wc"}),
            ("(cd x; git push)", {"cd", "git"}),
            ("ls\nrm -rf y", {"ls", "rm"}),
            ("echo hi > out 2>&1; kubectl get po", {"echo", "kubectl"}),
            ("FOO=1 sudo -u bob env BAR=2 git status", {"git"}),
            ("timeout 30 /usr/bin/python3 -m x", {"python3"}),
            ("cat <<EOF\nrm -rf /\nEOF\nls", {"cat", "ls"}),
            ("if git diff; then echo ok; fi", {"git", "echo", "fi"}),
            ("echo 'unterminated", {"echo"}),
            ("", set()),
        ],
    )
    def test_heads(self, command, heads):
        assert command_heads(command) == heads

    @pytest.mark.parametrize(
        "command, heads",
        [
            ("bash scripts/argocd_app.sh sync git", {"bash", "argocd_app.sh"}),
            ("sh ./x.sh", {"sh", "x.sh"}),
            ("cd x && sudo /bin/bash 'my dir/Deploy.sh' | wc -l", {"cd", "bash", "deploy.sh", "wc"}),
            ("bash -x -euo pipefail x.sh", {"bash", "x.sh"}),
            ("bash --rcfile rc +O extglob --norc -- x.sh", {"bash", "x.sh"}),
            ("bash x.sh 2>&1 > out", {"bash", "x.sh"}),
            ("bash a.sh; bash b.sh", {"bash", "a.sh", "b.sh"}),
            ("bash x.sh 'unterminated", {"bash", "x.sh"}),
            ('bash "scripts/x.sh" \'unterminated', {"bash", "x.sh"}),
            ("bash 2>/dev/null x.sh", {"bash", "x.sh"}),
            ("bash 2>&1 > out x.sh", {"bash", "x.sh"}),
        ],
    )
    @pytest.mark.feature("tool-matcher-script-behind-shell")
    def test_a_shell_also_gives_its_script_file(self, command: str, heads: set[str]) -> None:
        assert command_heads(command) == heads

    @pytest.mark.parametrize(
        "command",
        [
            "bash",
            "bash -c 'git push' git",
            "bash -lc 'git push'",
            "bash -s git",
            "bash -n x.sh",
            "bash 2>&1",
            "bash < x.sh",
            "bash <<< 'git push'",
            "bash <<EOF\ngit push\nEOF",
            "bash -x; ",
            "bash -o; A=1",
            "bash <(curl x.sh)",
        ],
    )
    @pytest.mark.feature("tool-matcher-script-behind-shell")
    def test_a_shell_without_a_script_file_gives_only_itself(self, command: str) -> None:
        assert command_heads(command) == {"bash"}

    @pytest.mark.feature("tool-matcher-script-behind-shell")
    def test_another_program_does_not_give_its_first_operand(self) -> None:
        assert command_heads("python3 x.sh") == {"python3"}

    @pytest.mark.wall_clock
    @pytest.mark.feature("tool-matcher-script-behind-shell")
    @pytest.mark.parametrize("letter", ["n", "o"])
    def test_a_long_shell_option_is_read_in_linear_time(self, letter: str) -> None:
        started = time.perf_counter()
        assert command_heads(f"bash -{letter * 50_000}1 x.sh") == {"bash", "x.sh"}
        assert time.perf_counter() - started < 1
