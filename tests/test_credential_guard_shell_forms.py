from pathlib import Path

import pytest

from hooks.context import credential_guard as guard

pytestmark = pytest.mark.unit

READ_FORMS = [
    "case word in word) {};; esac",
    "case word in other) :;; word) {};; esac",
    "read_file() {{ {}; }}; read_file",
    "function read_file {{ {}; }}; read_file",
    "true & {}",
    "{} & wait",
    "> /dev/null {}",
    "2>/dev/null {}",
    "< /dev/null {}",
    "ionice {}",
    "ionice -c 3 {}",
    "ionice --class=3 -- {}",
    "/usr/bin/ionice -c3 -n7 {}",
    "nohup ionice -c 3 {}",
]

ENV_FORMS = [
    "timeout 5 {}",
    "nohup {}",
    "nice -n 10 {}",
    "stdbuf -oL {}",
    "setsid {}",
    "time -p {}",
    "exec {}",
    "doas -u root {}",
    "busybox {}",
    "ionice -c 3 {}",
    "if {}; then :; fi",
    "if true; then {}; fi",
    "if false; then :; else {}; fi",
    "while {}; do break; done",
    "for item in word; do {}; done",
    "({})",
    "{{ {}; }}",
    "case word in word) {};; esac",
    "read_env() {{ {}; }}; read_env",
    "true & {}",
    ">/dev/null {}",
]

SAFE_READS = [
    "cat .env.example",
    "cat .env.sample",
    "ls -la .env",
    "test -f .env",
    "wc -l .env",
    "grep -c KEY .env",
    "grep -q KEY .env",
    "echo cat .env",
    "printf '%s' .env",
    "git status --short .env",
    "docker run --env-file .env image",
    "find . -name .env",
]


def _decision(command: str, cwd: str = "/srv") -> str | None:
    return guard.decide({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": cwd})


@pytest.mark.parametrize("form", READ_FORMS)
@pytest.mark.parametrize("read", ["cat .env", "source .env", "cat < .env", "git show HEAD:.env"])
@pytest.mark.feature("credential-guard-shell-forms")
def test_a_shell_form_keeps_the_credential_read_refusal(form: str, read: str) -> None:
    refusal = _decision(read)
    assert refusal and refusal.startswith("BLOCKED: reading ")
    assert _decision(form.format(read)) == refusal


@pytest.mark.parametrize("form", ENV_FORMS)
@pytest.mark.parametrize("dump", ["env", "printenv", "export -p", "declare -x", "set"])
@pytest.mark.feature("credential-guard-shell-forms")
def test_a_shell_form_refuses_a_bare_environment_dump(form: str, dump: str) -> None:
    refusal = _decision(dump)
    assert refusal and "dumping the whole environment" in refusal
    assert _decision(form.format(dump)) == refusal


@pytest.mark.parametrize("form", READ_FORMS)
@pytest.mark.parametrize("command", SAFE_READS)
@pytest.mark.feature("credential-guard-shell-forms")
def test_a_shell_form_keeps_allowed_reads_and_file_names(form: str, command: str) -> None:
    assert _decision(form.format(command)) is None


@pytest.mark.parametrize("launcher", ["timeout 5", "nice", "nohup", "stdbuf -oL", "setsid", "time -p", "doas"])
@pytest.mark.feature("credential-guard-shell-forms")
def test_an_ordinary_awk_loop_keeps_its_existing_allowance(launcher: str) -> None:
    command = "for name in $(compgen -v); do " + launcher + " awk -v n=$name 'NR == n' main.py; done"
    assert _decision(command) is None


@pytest.mark.parametrize("form", ["{}", "timeout 5 {}", "({})", "if true; then {}; fi", "{{ {}; }}"])
@pytest.mark.parametrize("command", ["env | wc -l", "printenv | cut -d= -f1 | sort | wc -l", "compgen -v"])
@pytest.mark.feature("credential-guard-shell-forms")
def test_a_shell_form_keeps_complete_count_pipelines(form: str, command: str) -> None:
    assert _decision(form.format(command)) is None


@pytest.mark.parametrize("command", ["cat '.env", 'cat ".env', "echo $(cat .env"])
@pytest.mark.feature("credential-guard-shell-forms")
def test_a_parse_error_near_a_credential_read_stays_refused(command: str) -> None:
    assert _decision(command)


@pytest.mark.feature("credential-guard-shell-forms")
def test_shell_syntax_inside_quoted_data_stays_data() -> None:
    assert _decision("printf '%s' 'case word in word) cat .env;; esac'") is None
    assert _decision("cat <<'EOF'\ncase word in word) cat .env;; esac\nEOF") is None


@pytest.mark.feature("credential-guard-shell-forms")
def test_a_heredoc_delimiter_line_keeps_a_literal_file_name_literal() -> None:
    assert _decision("bash <<'EOF' && echo cat .env\necho safe\nEOF") is None


@pytest.mark.feature("credential-guard-shell-forms")
def test_a_search_rewrite_keeps_the_shell_form_and_background_separator(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("PLANTED_ONLY=yes\n")
    command = "case word in word) rg needle .;; esac & wait"
    verdict = guard.evaluate(
        {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(tmp_path)},
        allow_rewrite=True,
    )
    assert verdict.block is None
    assert isinstance(verdict.rewrite, dict)
    rewritten = verdict.rewrite["command"]
    assert rewritten.startswith("case word in word) rg ")
    assert "'!.env'" in rewritten
    assert rewritten.endswith(" needle .;; esac & wait")


@pytest.mark.parametrize(
    "command",
    [
        "(cat) < .env",
        "{ cat; } < .env",
        "(true; cat .env) | cat",
        "{ true; cat .env; } | cat",
        "(true; env) | cat",
        "{ true; env; } | cat",
    ],
)
@pytest.mark.feature("credential-guard-shell-forms")
def test_a_group_keeps_its_redirects_and_each_command_in_its_pipeline(command: str) -> None:
    assert _decision(command)


@pytest.mark.parametrize("command", ["(true; env) | wc -l", "{ true; env; } | wc -l"])
@pytest.mark.feature("credential-guard-shell-forms")
def test_a_count_still_protects_the_dump_in_a_compound_pipeline(command: str) -> None:
    assert _decision(command) is None


@pytest.mark.parametrize(
    "command",
    [
        "(bash) <<'EOF'\ncat .env\nEOF",
        "{ true; bash; } <<'EOF'\ncat .env\nEOF",
        "ionice -c3 bash <<'EOF'\ncat .env\nEOF",
    ],
)
@pytest.mark.feature("credential-guard-shell-forms")
def test_a_group_or_launcher_keeps_the_script_its_input_runs(command: str) -> None:
    assert _decision(command)


@pytest.mark.parametrize(
    "scope", ["f() { cd safe; }", "(cd safe)", "if false; then cd safe; fi", "case word in other) cd safe;; esac"]
)
@pytest.mark.feature("credential-guard-shell-forms")
def test_an_isolated_scope_cannot_change_the_directory_of_a_later_search(tmp_path: Path, scope: str) -> None:
    (tmp_path / ".env").write_text("PLANTED_ONLY=yes\n")
    (tmp_path / "safe").mkdir()
    assert guard.evaluate(
        {"tool_name": "Bash", "tool_input": {"command": f"{scope}; grep -R planted ."}, "cwd": str(tmp_path)}
    ).block


@pytest.mark.feature("credential-guard-shell-forms")
def test_ionice_keeps_the_recursive_search_scan_and_rewrite(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("PLANTED_ONLY=yes\n")
    command = "ionice -c3 grep -R planted ."
    assert guard.evaluate({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(tmp_path)}).block
    verdict = guard.evaluate(
        {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(tmp_path)}, allow_rewrite=True
    )
    assert verdict.block is None
    assert isinstance(verdict.rewrite, dict)
    assert verdict.rewrite["command"].startswith("ionice -c3 grep ")
    assert "--exclude=.env" in verdict.rewrite["command"]
