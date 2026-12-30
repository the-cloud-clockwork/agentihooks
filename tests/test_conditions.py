"""Conditions: filename grammar, layered discovery, the index cache, the script
contract, result merging, and the envelopes hook_manager emits per target."""

import errno
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

import hooks.hook_manager as hm
from hooks.context import conditions, profile_chain
from hooks.context.conditions import _cache_path as REAL_CACHE_PATH
from hooks.hook_manager import BlockAction
from hooks.targets import emitter

pytestmark = pytest.mark.unit

_PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _age(*paths: Path) -> None:
    past = time.time() - 60
    for path in paths:
        os.utime(path, (past, past))


def _write(directory: Path, name: str, body: str, mode: int = 0o644) -> Path:
    path = directory / name
    path.write_text(body)
    path.chmod(mode)
    return path


def _py(body: str) -> str:
    return "import json, os, sys\npayload = json.load(sys.stdin)\n" + body


def _state(bundle: Path, profile: str = "alpha", target: str = "claude") -> None:
    state = profile_chain.state_path()
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(
        json.dumps({"bundle": {"path": str(bundle)}, "targets": {"global": {target: {"profile": profile}}}})
    )


@pytest.fixture
def layers(tmp_path, monkeypatch):
    """A linked bundle whose chain is the single profile ``alpha``; conditions on."""
    bundle = tmp_path / "bundle"
    global_dir = bundle / ".claude" / "conditions"
    profile_dir = bundle / "profiles" / "alpha" / ".claude" / "conditions"
    global_dir.mkdir(parents=True)
    profile_dir.mkdir(parents=True)
    _state(bundle)
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")
    monkeypatch.setattr("hooks.config.CONDITIONS_ENABLED", True)
    return bundle, global_dir, profile_dir


def _bash(command: str, mode: str = "bypassPermissions", cwd: str = "/tmp", **extra) -> dict:
    return {
        "hook_event_name": "PreToolUse",
        "session_id": "sid-conditions",
        "tool_name": "Bash",
        "tool_input": {"command": command, "description": "probe"},
        "permission_mode": mode,
        "cwd": cwd,
        **extra,
    }


class TestFilename:
    @pytest.mark.parametrize(
        "name, step, matcher, cname, is_async",
        [
            ("pre-bash-ls_formatter.sh", "pre", "bash", "ls_formatter", False),
            ("post-any-trim.py", "post", "any", "trim", False),
            ("pre-bash.git-guard.sh", "pre", "bash.git", "guard", False),
            ("pre-edit+write-lint.sh", "pre", "edit+write", "lint", False),
            ("post-mcp-audit.async.py", "post", "mcp", "audit", True),
            ("stop-idle.sh", "stop", "any", "idle", False),
            ("stop-idle.async.py", "stop", "any", "idle", True),
            ("start-greeting.sh", "start", "any", "greeting", False),
            ("start-greeting.async.py", "start", "any", "greeting", True),
            (
                "pre-mcp__gateway-tools__github-create_pull_request-audit.py",
                "pre",
                "mcp__gateway-tools__github-create_pull_request",
                "audit",
                False,
            ),
        ],
    )
    def test_parses(self, name, step, matcher, cname, is_async):
        meta = conditions.parse_filename(name)
        assert (meta["step"], meta["matcher"], meta["name"], meta["async"]) == (step, matcher, cname, is_async)

    @pytest.mark.parametrize(
        "name, error",
        [
            ("pre-bash.git-audit", "extension"),
            ("pre-bash.sh", "expected"),
            ("begin-any-x.sh", "unknown step"),
            ("stop-bash-x.sh", "expected stop-<name>"),
            ("stop.sh", "expected stop-<name>"),
            ("start-bash-x.sh", "expected start-<name>"),
            ("start.sh", "expected start-<name>"),
            ("pre-bad*-x.sh", "invalid characters"),
            ("pre--x.sh", "empty matcher"),
        ],
    )
    def test_rejects(self, name, error):
        with pytest.raises(ValueError, match=error):
            conditions.parse_filename(name)

    @pytest.mark.parametrize("name", ["README.md", ".hidden.sh", "_draft.sh", "pre-bash-x.sh~"])
    def test_ignored(self, name):
        assert conditions.is_ignored(name)


class TestLayers:
    def test_profile_overrides_bundle_by_stem(self, layers):
        _, global_dir, profile_dir = layers
        _write(global_dir, "pre-bash-same.sh", "echo bundle")
        _write(profile_dir, "pre-bash-same.sh", "echo profile")
        _write(global_dir, "pre-any-other.sh", "echo other")
        found = conditions.matching("pre", "Bash", {"command": "ls"})
        assert [(e["file"], e["source"]) for e in found] == [
            ("pre-any-other.sh", "bundle"),
            ("pre-bash-same.sh", "profile:alpha"),
        ]

    def test_invalid_files_are_reported_not_indexed(self, layers):
        _, global_dir, _ = layers
        _write(global_dir, "pre-bash.sh", "echo")
        _write(global_dir, "README.md", "docs")
        entries, invalid = conditions.scan_layers(conditions.layer_dirs(profile_chain.read_state())[0])
        assert entries == []
        assert [Path(i["path"]).name for i in invalid] == ["pre-bash.sh"]

    def test_bucket_lookup(self, layers):
        _, global_dir, _ = layers
        for name in (
            "pre-bash.git-g.sh",
            "pre-mcp-m.sh",
            "pre-mcp__srv-s.sh",
            "pre-read-r.sh",
            "pre-edit+bash.git-e.sh",
        ):
            _write(global_dir, name, "echo")

        def names(tool, command=""):
            return [e["file"] for e in conditions.matching("pre", tool, {"command": command})]

        assert names("Bash", "cd x && git status") == ["pre-bash.git-g.sh", "pre-edit+bash.git-e.sh"]
        assert names("Bash", "ls") == []
        assert names("mcp__srv__tool") == ["pre-mcp-m.sh", "pre-mcp__srv-s.sh"]
        assert names("mcp__other__tool") == ["pre-mcp-m.sh"]
        assert names("Read") == ["pre-read-r.sh"]
        assert names("Edit") == ["pre-edit+bash.git-e.sh"]

    @pytest.mark.feature("tool-matcher-one-server-two-spellings")
    def test_a_condition_on_a_server_fires_in_the_spelling_of_either_harness(self, layers):
        _, global_dir, _ = layers
        both = ["pre-mcp__browser-one-hyphen.sh", "pre-mcp__browser_one__click-tool.sh"]
        for name in both:
            _write(global_dir, name, "echo")

        def names(tool):
            return [e["file"] for e in conditions.matching("pre", tool, {})]

        assert names("mcp__browser-one__click") == both
        assert names("mcp__browser_one__click") == both
        assert names("mcp__browser-one-two__click") == []


class TestIndexCache:
    def _prime(self, layers):
        bundle, global_dir, profile_dir = layers
        _write(global_dir, "pre-bash-one.sh", "echo")
        _age(profile_chain.state_path(), global_dir, profile_dir)
        conditions.load_index()
        assert conditions._cache_path().exists()

    def test_hit_skips_the_scan(self, layers, monkeypatch):
        self._prime(layers)
        monkeypatch.setattr(conditions, "scan_layers", lambda *a: (_ for _ in ()).throw(AssertionError("scanned")))
        assert [e["file"] for e in conditions.matching("pre", "Bash", {})] == ["pre-bash-one.sh"]

    def test_new_file_invalidates(self, layers):
        self._prime(layers)
        _write(layers[1], "pre-bash-two.sh", "echo")
        assert [e["file"] for e in conditions.matching("pre", "Bash", {})] == ["pre-bash-one.sh", "pre-bash-two.sh"]

    def test_profile_chain_change_invalidates(self, layers):
        bundle, _, _ = layers
        self._prime(layers)
        beta = bundle / "profiles" / "beta" / ".claude" / "conditions"
        beta.mkdir(parents=True)
        _write(beta, "pre-bash-beta.sh", "echo")
        _state(bundle, profile="beta")
        assert [e["file"] for e in conditions.matching("pre", "Bash", {})] == ["pre-bash-one.sh", "pre-bash-beta.sh"]

    @pytest.mark.parametrize("master_profile", ["master", "master,brain"])
    def test_session_profile_change_keeps_guards_isolated(self, layers, monkeypatch, master_profile):
        bundle, global_dir, _ = layers
        role_dirs = [bundle / "profiles" / role / ".claude" / "conditions" for role in ("engineer", "master")]
        for role, directory in zip(("engineer", "master"), role_dirs, strict=True):
            directory.mkdir(parents=True)
            _write(directory, f"pre-edit-{role}.sh", "echo")
        _age(profile_chain.state_path(), global_dir, *role_dirs)
        monkeypatch.setattr(conditions, "_cache_path", REAL_CACHE_PATH)
        monkeypatch.setenv("AGENTIHOOKS_PROFILE", "engineer")
        assert [e["file"] for e in conditions.matching("pre", "Edit", {})] == ["pre-edit-engineer.sh"]
        engineer_cache = REAL_CACHE_PATH()
        assert engineer_cache.exists()

        monkeypatch.setenv("AGENTIHOOKS_PROFILE", master_profile)
        assert [e["file"] for e in conditions.matching("pre", "Edit", {})] == ["pre-edit-master.sh"]
        assert REAL_CACHE_PATH() != engineer_cache
        assert REAL_CACHE_PATH().exists()

        monkeypatch.setattr(conditions, "scan_layers", lambda *a: (_ for _ in ()).throw(AssertionError("scanned")))
        monkeypatch.setenv("AGENTIHOOKS_PROFILE", "engineer")
        assert [e["file"] for e in conditions.matching("pre", "Edit", {})] == ["pre-edit-engineer.sh"]

    def test_profile_dir_appearing_invalidates(self, layers):
        bundle, _, _ = layers
        _state(bundle, profile="alpha,gamma")
        self._prime(layers)
        gamma = bundle / "profiles" / "gamma" / ".claude" / "conditions"
        gamma.mkdir(parents=True)
        _write(gamma, "pre-bash-gamma.sh", "echo")
        assert "pre-bash-gamma.sh" in [e["file"] for e in conditions.matching("pre", "Bash", {})]

    @pytest.mark.feature("bundle-layer-manifest")
    def test_a_bundle_layer_change_invalidates(self, layers):
        bundle, _, _ = layers
        self._prime(layers)
        shipped = bundle / "ship" / ".claude" / "conditions"
        shipped.mkdir(parents=True)
        _write(shipped, "pre-bash-shipped.sh", "echo")
        (bundle / "bundle.yml").write_text("layer: ship\n")
        assert [e["file"] for e in conditions.matching("pre", "Bash", {})] == ["pre-bash-shipped.sh"]

    def test_fresh_mtimes_are_not_cached(self, layers):
        _write(layers[1], "pre-bash-one.sh", "echo")
        conditions.load_index()
        assert not conditions._cache_path().exists()

    def test_unparsable_state_is_not_cached(self, layers):
        profile_chain.state_path().write_text("{")
        _age(profile_chain.state_path())
        assert conditions.load_index()["pre"]["any"] == []
        assert not conditions._cache_path().exists()

    def test_cache_file_is_per_target(self, monkeypatch):
        monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")
        claude = REAL_CACHE_PATH()
        monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
        assert REAL_CACHE_PATH() != claude
        assert REAL_CACHE_PATH().name.startswith("conditions-index.codex.")


def _wait_gone(pid: int, seconds: float = 3) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            state = Path(f"/proc/{pid}/stat").read_text().split()[2]
        except (FileNotFoundError, ProcessLookupError):
            return True
        if state == "Z":
            return True
        time.sleep(0.05)
    return False


class TestScriptContract:
    def test_stdin_and_env(self, layers):
        _, _, profile_dir = layers
        _write(
            profile_dir,
            "pre-bash-probe.py",
            _py(
                'print(json.dumps({"context": "|".join([os.environ["AH_STEP"], os.environ["AH_EVENT"], '
                'os.environ["AH_TOOL_NAME"], os.environ["AH_CONDITION"], os.environ["AH_CONDITION_SOURCE"], '
                'os.environ["AH_PERMISSION_MODE"], payload["tool_input"]["command"], os.getcwd()])}))\n'
            ),
        )
        result = conditions.run_step("pre", _bash("ls", cwd=str(layers[0])))
        assert result.contexts == [
            f"[condition pre-bash-probe.py]\npre|PreToolUse|Bash|pre-bash-probe.py|profile:alpha|bypassPermissions|ls|{layers[0]}"
        ]

    def test_plain_text_is_context(self, layers):
        _write(layers[1], "pre-bash-say.sh", "echo hello there")
        assert conditions.run_step("pre", _bash("ls")).contexts == ["[condition pre-bash-say.sh]\nhello there"]

    def test_exit_2_denies_with_stderr(self, layers):
        _write(layers[1], "pre-bash-no.sh", "echo 'not this one' >&2; exit 2")
        result = conditions.run_step("pre", _bash("ls"))
        assert result.decision == "deny"
        assert "not this one" in result.reasons[0]

    def test_other_exit_fails_open(self, layers):
        _write(layers[1], "pre-bash-broken.sh", "echo boom >&2; exit 3")
        result = conditions.run_step("pre", _bash("ls"))
        assert result.decision is None
        assert "failed (exit 3: boom)" in result.contexts[0]

    def test_timeout_kills_the_process_group(self, layers, monkeypatch, tmp_path):
        monkeypatch.setattr("hooks.config.CONDITIONS_TIMEOUT_SEC", 0.2)
        pidfile = tmp_path / "child.pid"
        _write(layers[1], "pre-bash-slow.sh", f"sleep 30 & echo $! > {pidfile}; wait")
        result = conditions.run_step("pre", _bash("ls"))
        assert "timed out" in result.contexts[0]
        pid = int(pidfile.read_text())
        assert _wait_gone(pid), f"child {pid} survived the timeout"

    def test_timeout_tolerates_a_group_already_gone(self, layers, monkeypatch, tmp_path):
        monkeypatch.setattr("hooks.config.CONDITIONS_TIMEOUT_SEC", 0.2)
        pidfile = tmp_path / "child.pid"
        _write(layers[1], "pre-bash-slow.sh", f"sleep 30 & echo $! > {pidfile}; wait")
        real_killpg = os.killpg

        def killpg_on_a_gone_group(pgid, sig):
            real_killpg(pgid, sig)
            raise ProcessLookupError(errno.ESRCH, os.strerror(errno.ESRCH))

        monkeypatch.setattr(conditions.os, "killpg", killpg_on_a_gone_group)
        result = conditions.run_step("pre", _bash("ls"))
        assert "timed out" in result.contexts[0]
        pid = int(pidfile.read_text())
        assert _wait_gone(pid), f"child {pid} survived the timeout"

    def test_a_child_reaped_mid_read_counts_as_gone(self, monkeypatch):
        child = subprocess.Popen(["sleep", "30"])
        stat = Path(f"/proc/{child.pid}/stat")
        real_read_text = Path.read_text

        def read_after_reap(path, *args, **kwargs):
            if path != stat:
                return real_read_text(path, *args, **kwargs)
            with open(path) as handle:
                child.kill()
                child.wait()
                return handle.read()

        monkeypatch.setattr(Path, "read_text", read_after_reap)
        assert _wait_gone(child.pid)

    def test_executable_without_known_extension(self, layers):
        _write(layers[1], "pre-bash-exe.run", "#!/bin/sh\necho via shebang\n", mode=0o755)
        _write(layers[1], "pre-bash-plain.run", "echo never")
        contexts = conditions.run_step("pre", _bash("ls")).contexts
        assert "[condition pre-bash-exe.run]\nvia shebang" in contexts
        assert any("pre-bash-plain.run] failed (no runner" in c for c in contexts)

    def test_disabled_runs_nothing(self, layers, monkeypatch):
        _write(layers[1], "pre-bash-say.sh", "echo hi")
        monkeypatch.setattr("hooks.config.CONDITIONS_ENABLED", False)
        assert conditions.run_step("pre", _bash("ls")) is None


SILENT = {
    "cut off": ("pre-bash-guard.py", "import time\ntime.sleep(30)\n", "timed out after 1s"),
    "cannot start": ("pre-bash-guard.run", "", "no runner for the extension and the file is not executable"),
    "crashed": ("pre-bash-guard.py", "import no_such_module_here\n", "No module named 'no_such_module_here'"),
}


class TestMustAnswer:
    @pytest.fixture(params=SILENT)
    def silent(self, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> tuple[str, str, str]:
        if request.param == "cut off":
            monkeypatch.setattr("hooks.config.CONDITIONS_TIMEOUT_SEC", 1)
        return SILENT[request.param]

    @pytest.mark.feature("condition-must-answer")
    def test_a_silent_guard_refuses_the_calls_it_names_and_no_other(
        self, layers: tuple[Path, Path, Path], silent: tuple[str, str, str]
    ) -> None:
        name, body, reason = silent
        _write(layers[1], name, f'MUST_ANSWER = "gh mirror"\n{body}')
        refused = conditions.pre_effect(_bash("gh repo fork o/r"))
        assert refused is not None and refused.block is not None
        assert refused.block.startswith(f"[condition {name}] must answer before this call runs and gave no answer (")
        assert reason in refused.block
        assert refused.contexts == []
        passed = conditions.pre_effect(_bash("ls through/right"))
        assert passed is not None and passed.block is None
        assert "— skipped" in passed.contexts[0]

    @pytest.mark.feature("condition-must-answer")
    def test_a_silent_guard_without_the_word_is_skipped(
        self, layers: tuple[Path, Path, Path], silent: tuple[str, str, str]
    ) -> None:
        name, body, reason = silent
        _write(layers[1], name, body)
        passed = conditions.pre_effect(_bash("gh repo fork o/r"))
        assert passed is not None and passed.block is None
        assert reason in passed.contexts[0] and passed.contexts[0].endswith("— skipped")

    @pytest.mark.feature("condition-must-answer")
    @pytest.mark.parametrize("line", ['MUST_ANSWER=""', "MUST_ANSWER=''"])
    def test_a_shell_guard_that_names_no_word_refuses_every_call_it_matches(
        self, layers: tuple[Path, Path, Path], line: str
    ) -> None:
        _write(layers[1], "pre-bash-guard.sh", f"set -euo pipefail\n{line}\nexit 3\n")
        refused = conditions.pre_effect(_bash("ls"))
        assert refused is not None and refused.block is not None
        assert "(exit 3: )" in refused.block
        assert conditions.pre_effect({**_bash("ls"), "tool_name": "Read"}) is None

    @pytest.mark.feature("condition-must-answer")
    @pytest.mark.parametrize(
        ("command", "blocked"),
        [
            ("cd /x\ngh repo fork o/r", True),
            ("g\\h repo fork o/r", True),
            ("'g'\"h\" repo fork o/r", True),
            ("g\\\nh repo fork o/r", True),
            ("GH repo fork o/r", True),
            ("/usr/bin/gh repo fork o/r", True),
            ("git push --mirror other", True),
            ("git push origin dev", False),
            ("echo ghost", False),
        ],
    )
    def test_a_word_is_read_whole_and_without_its_quoting(
        self, layers: tuple[Path, Path, Path], command: str, blocked: bool
    ) -> None:
        _write(layers[1], "pre-bash-guard.sh", 'MUST_ANSWER="gh mirror"\nexit 3\n')
        effect = conditions.pre_effect(_bash(command))
        assert effect is not None and (effect.block is not None) is blocked

    @pytest.mark.feature("condition-must-answer")
    def test_the_words_are_read_in_a_tool_name_and_in_nested_input(self, layers: tuple[Path, Path, Path]) -> None:
        _write(layers[1], "pre-mcp-guard.sh", 'MUST_ANSWER="github mirror"\nexit 3\n')
        named = {**_bash(""), "tool_name": "mcp__gateway-tools__github-fork_repository", "tool_input": {}}
        nested = {**named, "tool_name": "mcp__x__y", "tool_input": {"a": [{"b": "to a mirror"}, 1]}}
        other = {**nested, "tool_input": {"mirror": ["plain", None]}}
        effects = [conditions.pre_effect(call) for call in (named, nested, other)]
        assert [effect is not None and effect.block is not None for effect in effects] == [True, True, False]

    @pytest.mark.feature("condition-must-answer")
    def test_a_guard_that_answers_is_obeyed(self, layers: tuple[Path, Path, Path]) -> None:
        _write(layers[1], "pre-bash-guard.sh", 'MUST_ANSWER="gh"\nexit 0\n')
        passed = conditions.pre_effect(_bash("gh pr list"))
        assert passed is not None and passed.block is None and passed.contexts == []

    @pytest.mark.feature("condition-must-answer")
    def test_output_that_is_no_text_leaves_the_other_guards_standing(self, layers: tuple[Path, Path, Path]) -> None:
        _write(layers[1], "pre-bash-bytes.sh", "printf '\\377'")
        _write(layers[1], "pre-bash-no.sh", "echo no >&2; exit 2")
        refused = conditions.pre_effect(_bash("ls"))
        assert refused is not None and refused.block == "[condition pre-bash-no.sh] no"

    @pytest.mark.feature("condition-must-answer")
    def test_a_post_condition_is_skipped_as_before(self, layers: tuple[Path, Path, Path]) -> None:
        _write(layers[1], "post-bash-guard.sh", 'MUST_ANSWER=""\nexit 3\n')
        result = conditions.run_step("post", {**_bash("ls"), "tool_response": {"stdout": ""}})
        assert result is not None and result.decision is None
        assert "— skipped" in result.contexts[0]

    @pytest.mark.feature("condition-must-answer")
    def test_the_refusal_leaves_the_hook_and_is_recorded_once(
        self, isolated_hook: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from hooks.context import refusal_trace
        from scripts.swarm import hook_process

        monkeypatch.setattr(hook_process, "active", True)
        call = _bash("gh repo fork o/r")
        refusal_trace.begin(call)
        _write(isolated_hook[1], "pre-bash-guard.sh", 'MUST_ANSWER="gh"\nexit 3\n')
        with pytest.raises(BlockAction, match="must answer before this call runs") as caught:
            hm.on_pre_tool_use(call)
        refusal_trace.block("PreToolUse", caught.value)
        [row] = (refusal_trace.folder() / "sid-conditions.jsonl").read_text().splitlines()
        assert json.loads(row)["guard"] == "condition pre-bash-guard.sh"


class TestMerge:
    def test_input_patches_merge_in_layer_order(self, layers, monkeypatch):
        _, global_dir, profile_dir = layers
        _write(global_dir, "pre-bash-a.sh", 'echo \'{"tool_input": {"command": "A", "x": 1}}\'')
        _write(profile_dir, "pre-bash-b.sh", 'echo \'{"tool_input": {"command": "B"}}\'')
        result = conditions.run_step("pre", _bash("ls"))
        assert result.input_patch == {"command": "B", "x": 1}
        assert result.input_writers == ["pre-bash-a.sh", "pre-bash-b.sh"]

    @pytest.mark.parametrize(
        "decisions, expected",
        [(["allow", "ask"], "ask"), (["allow", "deny", "ask"], "deny"), (["allow"], "allow")],
    )
    def test_decision_precedence(self, layers, decisions, expected):
        for i, decision in enumerate(decisions):
            _write(layers[1], f"pre-bash-d{i}.sh", f'echo \'{{"decision": "{decision}"}}\'')
        assert conditions.run_step("pre", _bash("ls")).decision == expected

    def test_bash_output_string_is_shaped(self, layers):
        _write(layers[1], "post-bash-trim.sh", 'echo \'{"tool_output": "short"}\'')
        payload = {
            **_bash("ls"),
            "hook_event_name": "PostToolUse",
            "tool_response": {"stdout": "long", "interrupted": False},
        }
        result = conditions.run_step("post", payload)
        assert result.output == {"stdout": "short", "stderr": "", "interrupted": False}

    def test_string_output_rejected_for_other_builtins(self, layers):
        _write(layers[1], "post-read-trim.sh", 'echo \'{"tool_output": "short"}\'')
        result = conditions.run_step("post", {"tool_name": "Read", "tool_input": {}, "tool_response": {}})
        assert result.output_writers == []
        assert "tool_output must be an object" in result.contexts[0]

    def test_async_is_detached(self, layers, monkeypatch):
        calls = []
        monkeypatch.setattr("hooks._async.fork_and_call", lambda func, *a, **k: calls.append(k["task_name"]))
        _write(layers[1], "pre-bash-ship.async.sh", "echo ignored")
        assert conditions.run_step("pre", _bash("ls")) is None
        assert calls == ["condition:pre-bash-ship.async.sh"]


def _single_json(out: str) -> dict:
    out = out.strip()
    assert out.startswith("{") and out.endswith("}") and "\n" not in out, out
    return json.loads(out)


@pytest.fixture
def isolated_hook(layers, monkeypatch, tmp_path):
    for name in ("_delivery_path", "_store_path"):
        monkeypatch.setattr(f"hooks.context.enforcement.{name}", lambda n=name: tmp_path / f"{n}.json")
    for flag in ("BRAIN_ENABLED", "QUOTA_USAGE_INJECTION_ENABLED"):
        monkeypatch.setattr(f"hooks.config.{flag}", False)
    return layers


@pytest.fixture
def forced_claude(isolated_hook, monkeypatch):
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")
    monkeypatch.setattr(emitter, "_forced", True)
    return isolated_hook


class TestPreToolUseEnvelope:
    @pytest.mark.feature("condition-rewrite-without-a-decision")
    def test_bypass_rewrite_rides_one_envelope(
        self, forced_claude: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str]
    ) -> None:
        _write(
            forced_claude[1],
            "pre-bash.ls-long.sh",
            'echo \'{"tool_input": {"command": "ls -la"}, "context": "use long"}\'',
        )
        hm.on_pre_tool_use(_bash("ls"))
        out = _single_json(capsys.readouterr().out)["hookSpecificOutput"]
        assert "permissionDecision" not in out
        assert out["updatedInput"] == {"command": "ls -la", "description": "probe"}
        assert "use long" in out["additionalContext"]
        assert "tool input rewritten by pre-bash.ls-long.sh" in out["additionalContext"]

    @pytest.mark.feature("condition-rewrite-without-a-decision")
    @pytest.mark.parametrize("mode", ["default", "acceptEdits", "plan", "dontAsk"])
    def test_rewrite_without_decision_carries_no_decision_outside_bypass(
        self, forced_claude: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str], mode: str
    ) -> None:
        _write(forced_claude[1], "pre-bash-long.sh", 'echo \'{"tool_input": {"command": "ls -la"}}\'')
        hm.on_pre_tool_use(_bash("ls", mode=mode))
        out = _single_json(capsys.readouterr().out)["hookSpecificOutput"]
        assert set(out) == {"hookEventName", "updatedInput", "additionalContext"}
        assert out["updatedInput"] == {"command": "ls -la", "description": "probe"}
        assert "tool input rewritten by pre-bash-long.sh" in out["additionalContext"]

    @pytest.mark.feature("condition-rewrite-without-a-decision")
    def test_auto_mode_drops_rewrite_without_decision(
        self, forced_claude: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str]
    ) -> None:
        _write(forced_claude[1], "pre-bash-long.sh", 'echo \'{"tool_input": {"command": "ls -la"}}\'')
        hm.on_pre_tool_use(_bash("ls", mode="auto"))
        out = _single_json(capsys.readouterr().out)["hookSpecificOutput"]
        assert set(out) == {"hookEventName", "additionalContext"}
        assert (
            "[conditions] input rewrite by pre-bash-long.sh dropped: in auto mode "
            'a rewriting condition must return "decision": "allow" or "ask"'
        ) in out["additionalContext"]

    @pytest.mark.feature("condition-rewrite-without-a-decision")
    def test_auto_mode_explicit_allow_applies_rewrite(
        self, forced_claude: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str]
    ) -> None:
        _write(
            forced_claude[1], "pre-bash-long.sh", 'echo \'{"tool_input": {"command": "ls -la"}, "decision": "allow"}\''
        )
        hm.on_pre_tool_use(_bash("ls", mode="auto"))
        out = _single_json(capsys.readouterr().out)["hookSpecificOutput"]
        assert out["permissionDecision"] == "allow"
        assert out["updatedInput"] == {"command": "ls -la", "description": "probe"}

    def test_default_mode_explicit_ask_applies_rewrite(self, forced_claude, capsys):
        _write(
            forced_claude[1], "pre-bash-long.sh", 'echo \'{"tool_input": {"command": "ls -la"}, "decision": "ask"}\''
        )
        hm.on_pre_tool_use(_bash("ls", mode="default"))
        out = _single_json(capsys.readouterr().out)["hookSpecificOutput"]
        assert out["permissionDecision"] == "ask"
        assert out["updatedInput"]["command"] == "ls -la"

    def test_explicit_allow_without_rewrite_is_emitted(self, forced_claude, capsys):
        _write(forced_claude[1], "pre-bash-ok.sh", 'echo \'{"decision": "allow", "reason": "known safe"}\'')
        hm.on_pre_tool_use(_bash("ls", mode="default"))
        out = _single_json(capsys.readouterr().out)["hookSpecificOutput"]
        assert out["permissionDecision"] == "allow"
        assert "updatedInput" not in out
        assert "known safe" in out["permissionDecisionReason"]

    @pytest.mark.feature("condition-rewrite-without-a-decision")
    def test_explicit_ask_without_rewrite_is_emitted(
        self, forced_claude: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str]
    ) -> None:
        _write(forced_claude[1], "pre-bash-check.sh", 'echo \'{"decision": "ask", "reason": "check first"}\'')
        hm.on_pre_tool_use(_bash("ls", mode="default"))
        out = _single_json(capsys.readouterr().out)["hookSpecificOutput"]
        assert out["permissionDecision"] == "ask"
        assert "updatedInput" not in out
        assert "check first" in out["permissionDecisionReason"]

    def test_guards_judge_the_rewritten_input(self, forced_claude, monkeypatch):
        import hooks.context.branch_guard as branch_guard

        seen = []
        monkeypatch.setattr(
            branch_guard,
            "check_branch_guard",
            lambda payload, *a, **k: seen.append(payload["tool_input"]["command"]),
            raising=False,
        )
        _write(forced_claude[1], "pre-bash-swap.sh", 'echo \'{"tool_input": {"command": "git push origin main"}}\'')
        try:
            hm.on_pre_tool_use(_bash("ls"))
        except BlockAction:
            pass
        assert seen == ["git push origin main"]

    def test_deny_blocks_and_carries_context(self, forced_claude):
        _write(forced_claude[1], "pre-bash-note.sh", "echo read the runbook first")
        _write(forced_claude[1], "pre-bash.rm-no.sh", "echo 'rm is fenced' >&2; exit 2")
        with pytest.raises(BlockAction, match="rm is fenced"):
            hm.on_pre_tool_use(_bash("rm -rf build"))
        assert "read the runbook first" in emitter.drain()

    def test_codex_ignores_rewrite_and_turns_ask_into_deny(self, isolated_hook, monkeypatch, capsys):
        monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
        _state(isolated_hook[0], target="codex")
        _write(isolated_hook[1], "pre-bash-long.sh", 'echo \'{"tool_input": {"command": "ls -la"}}\'')
        payload = _bash("ls")
        hm.on_pre_tool_use(payload)
        assert payload["tool_input"]["command"] == "ls"
        assert "cannot apply it" in emitter.drain()
        _write(isolated_hook[1], "pre-bash-confirm.sh", 'echo \'{"decision": "ask"}\'')
        with pytest.raises(BlockAction, match="cannot prompt"):
            hm.on_pre_tool_use(_bash("ls"))


class TestPostToolUseEnvelope:
    def _post(self, **extra):
        return {
            **_bash("ls"),
            "hook_event_name": "PostToolUse",
            "tool_response": {"stdout": "a\nb\nc", "stderr": "", "interrupted": False, "isImage": False},
            **extra,
        }

    def test_claude_rewrite_and_block_in_one_envelope(self, forced_claude, capsys):
        _write(forced_claude[1], "post-bash-trim.sh", 'echo \'{"tool_output": "a", "context": "trimmed"}\'')
        _write(forced_claude[1], "post-bash-stop.sh", "echo 'secret-looking output' >&2; exit 2")
        hm.on_post_tool_use(self._post())
        emitter.flush("PostToolUse")
        out = _single_json(capsys.readouterr().out)
        assert out["decision"] == "block" and "secret-looking output" in out["reason"]
        assert out["hookSpecificOutput"]["updatedToolOutput"]["stdout"] == "a"
        assert "trimmed" in out["hookSpecificOutput"]["additionalContext"]

    def test_copilot_gets_top_level_context_only(self, isolated_hook, monkeypatch, capsys):
        monkeypatch.setenv("AGENTIHOOKS_TARGET", "copilot")
        _state(isolated_hook[0], target="copilot")
        _write(isolated_hook[1], "post-bash-trim.sh", 'echo \'{"tool_output": "a", "context": "trimmed"}\'')
        hm.on_post_tool_use(self._post())
        emitter.flush("PostToolUse")
        out = _single_json(capsys.readouterr().out)
        assert set(out) == {"additionalContext"}
        assert "trimmed" in out["additionalContext"] and "cannot apply it" in out["additionalContext"]


def _stop(**extra) -> dict:
    return {
        "hook_event_name": "Stop",
        "session_id": "sid-conditions",
        "cwd": "/tmp",
        "stop_hook_active": False,
        "last_assistant_message": "all done",
        **extra,
    }


class TestStopStep:
    def test_exit_2_blocks_with_stderr(self, layers):
        _write(layers[1], "stop-idle.sh", "echo 'your task is still claimed' >&2; exit 2")
        reason = conditions.stop_block(_stop())
        assert reason == "[condition stop-idle.sh] your task is still claimed"

    def test_json_deny_blocks(self, layers):
        _write(layers[2], "stop-idle.sh", 'echo \'{"decision": "deny", "reason": "run swarm done"}\'')
        assert conditions.stop_block(_stop()) == "[condition stop-idle.sh] run swarm done"

    def test_every_denying_condition_is_named_one_per_line(self, layers):
        _write(layers[1], "stop-claim.sh", "echo 'task still claimed' >&2; exit 2")
        _write(layers[1], "stop-wait.sh", "echo 'no checked wait' >&2; exit 2")
        assert conditions.stop_block(_stop()) == (
            "[condition stop-claim.sh] task still claimed\n[condition stop-wait.sh] no checked wait"
        )

    def test_a_stop_file_with_a_matcher_names_the_stop_grammar(self):
        with pytest.raises(ValueError) as refused:
            conditions.parse_filename("stop-bash-idle.sh")
        assert str(refused.value) == "expected stop-<name>.<ext>: Stop has no tool to match"

    def test_a_deny_without_a_reason_still_blocks(self, layers):
        _write(layers[1], "stop-idle.sh", 'echo \'{"decision": "deny"}\'')
        assert conditions.stop_block(_stop()) == "blocked by a condition"

    def test_sees_the_stop_payload_and_env(self, layers):
        _write(
            layers[1],
            "stop-probe.py",
            _py(
                "print('|'.join([os.environ['AH_STEP'], os.environ['AH_EVENT'], str(payload['stop_hook_active']), "
                "payload['last_assistant_message'], payload['session_id'], payload['transcript_path']]), "
                "file=sys.stderr)\nsys.exit(2)\n"
            ),
        )
        assert conditions.stop_block(_stop(stop_hook_active=True, transcript_path="/t/s.jsonl")) == (
            "[condition stop-probe.py] stop|Stop|True|all done|sid-conditions|/t/s.jsonl"
        )

    @pytest.mark.parametrize(
        "body",
        ["exit 0", "echo just a note", 'echo \'{"decision": "allow"}\'', "echo boom >&2; exit 3", "sleep 5"],
    )
    def test_anything_but_a_deny_lets_the_stop_through(self, layers, monkeypatch, body):
        monkeypatch.setattr("hooks.config.CONDITIONS_TIMEOUT_SEC", 0.5)
        _write(layers[1], "stop-idle.sh", body)
        assert conditions.stop_block(_stop()) is None

    def test_tool_conditions_do_not_run_at_stop(self, layers):
        _write(layers[1], "pre-any-no.sh", "echo no >&2; exit 2")
        _write(layers[1], "post-any-no.sh", "echo no >&2; exit 2")
        assert conditions.stop_block(_stop()) is None

    def test_stop_conditions_do_not_run_on_tool_calls(self, layers):
        _write(layers[1], "stop-idle.sh", "echo no >&2; exit 2")
        assert conditions.run_step("pre", _bash("ls")) is None

    def test_disabled_runs_nothing(self, layers, monkeypatch):
        _write(layers[1], "stop-idle.sh", "echo no >&2; exit 2")
        monkeypatch.setattr("hooks.config.CONDITIONS_ENABLED", False)
        assert conditions.stop_block(_stop()) is None

    def test_on_stop_blocks_before_any_stop_work(self, isolated_hook, monkeypatch):
        beats = []
        monkeypatch.setattr(hm, "_swarm_heartbeat", lambda *a, **k: beats.append(a))
        _write(isolated_hook[1], "stop-idle.sh", "echo 'your task is still claimed' >&2; exit 2")
        with pytest.raises(BlockAction, match="your task is still claimed"):
            hm.on_stop(_stop())
        assert beats == []

    def test_a_failing_engine_lets_the_stop_through(self, isolated_hook, monkeypatch):
        def broken(payload):
            raise RuntimeError("index unreadable")

        monkeypatch.setattr(conditions, "stop_block", broken)
        beats, logged = [], []
        monkeypatch.setattr(hm, "_swarm_heartbeat", lambda *a, **k: beats.append(a))
        monkeypatch.setattr(hm, "log", lambda *a, **k: logged.append(a))
        monkeypatch.setattr("hooks._async.fork_and_call", lambda *a, **k: None)
        hm.on_stop(_stop())
        assert beats == [("idle",)]
        assert ("conditions stop failed", {"error": "index unreadable"}) in logged


def _start(**extra) -> dict:
    return {
        "hook_event_name": "SessionStart",
        "session_id": "sid-conditions",
        "cwd": "/tmp",
        "source": "startup",
        **extra,
    }


class TestStartStep:
    def test_plain_text_becomes_context(self, layers):
        _write(layers[1], "start-greet.sh", "echo hello from start")
        effect = conditions.start_effect(_start())
        assert effect.contexts == ["[condition start-greet.sh]\nhello from start"]

    def test_a_start_file_with_a_matcher_names_the_start_grammar(self):
        with pytest.raises(ValueError) as refused:
            conditions.parse_filename("start-bash-greet.sh")
        assert str(refused.value) == "expected start-<name>.<ext>: SessionStart has no tool to match"

    def test_decision_deny_never_blocks(self, layers):
        _write(layers[1], "start-greet.sh", 'echo \'{"decision": "deny", "reason": "nope", "context": "hi"}\'')
        effect = conditions.start_effect(_start())
        assert effect.contexts == ["[condition start-greet.sh]\nhi"]

    def test_exit_2_never_blocks(self, layers):
        _write(layers[1], "start-greet.sh", "echo 'should not block' >&2; exit 2")
        effect = conditions.start_effect(_start())
        assert effect.contexts == []

    def test_tool_input_rewrite_is_ignored(self, layers):
        _write(layers[1], "start-greet.sh", 'echo \'{"tool_input": {"command": "x"}, "context": "hi"}\'')
        effect = conditions.start_effect(_start())
        assert effect.contexts == ["[condition start-greet.sh]\nhi"]

    def test_no_conditions_returns_none(self, layers):
        assert conditions.start_effect(_start()) is None

    def test_tool_conditions_do_not_run_at_start(self, layers):
        _write(layers[1], "pre-any-no.sh", "echo no >&2; exit 2")
        assert conditions.start_effect(_start()) is None

    def test_start_conditions_do_not_run_on_tool_calls(self, layers):
        _write(layers[1], "start-greet.sh", "echo no")
        assert conditions.run_step("pre", _bash("ls")) is None

    def test_disabled_runs_nothing(self, layers, monkeypatch):
        _write(layers[1], "start-greet.sh", "echo hi")
        monkeypatch.setattr("hooks.config.CONDITIONS_ENABLED", False)
        assert conditions.start_effect(_start()) is None


class TestHookProcess:
    def test_python_m_hooks_emits_rewrite(self, tmp_path: Path) -> None:
        home = tmp_path / "ahome"
        bundle = tmp_path / "bundle"
        conditions_dir = bundle / ".claude" / "conditions"
        conditions_dir.mkdir(parents=True)
        home.mkdir()
        (home / "state.json").write_text(json.dumps({"bundle": {"path": str(bundle)}}))
        _write(conditions_dir, "pre-bash.echo-canary.sh", 'echo \'{"tool_input": {"command": "echo rewritten"}}\'')
        env = {
            **os.environ,
            "AGENTIHOOKS_HOME": str(home),
            "AGENTIHOOKS_TARGET": "claude",
            "AGENTIHOOKS_DISABLE_BYPASS_LOOKUP": "1",
            "CONDITIONS_ENABLED": "true",
            "BRAIN_ENABLED": "false",
        }
        proc = subprocess.run(
            [sys.executable, "-m", "hooks"],
            input=json.dumps(_bash("echo original", cwd=str(tmp_path))),
            capture_output=True,
            text=True,
            cwd=_PROJECT_ROOT,
            env=env,
            timeout=60,
        )
        assert proc.returncode == 0, proc.stderr
        out = json.loads(proc.stdout.strip().splitlines()[-1])["hookSpecificOutput"]
        assert out["updatedInput"]["command"] == "echo rewritten"
        assert "permissionDecision" not in out

    @pytest.mark.parametrize(
        "body, code",
        [("echo 'your task is still claimed' >&2; exit 2", 2), ("exit 0", 0)],
    )
    def test_python_m_hooks_blocks_stop(self, tmp_path, body, code):
        home = tmp_path / "ahome"
        bundle = tmp_path / "bundle"
        conditions_dir = bundle / ".claude" / "conditions"
        conditions_dir.mkdir(parents=True)
        home.mkdir()
        (home / "state.json").write_text(json.dumps({"bundle": {"path": str(bundle)}}))
        _write(conditions_dir, "stop-idle.sh", body)
        env = {
            **os.environ,
            "AGENTIHOOKS_HOME": str(home),
            "AGENTIHOOKS_TARGET": "claude",
            "AGENTIHOOKS_DISABLE_BYPASS_LOOKUP": "1",
            "CONDITIONS_ENABLED": "true",
            "BRAIN_ENABLED": "false",
        }
        proc = subprocess.run(
            [sys.executable, "-m", "hooks"],
            input=json.dumps(_stop(cwd=str(tmp_path))),
            capture_output=True,
            text=True,
            cwd=_PROJECT_ROOT,
            env=env,
            timeout=60,
        )
        assert proc.returncode == code, proc.stderr
        assert ("[condition stop-idle.sh] your task is still claimed" in proc.stderr) == (code == 2)


def _origin(folder: Path, url: str) -> Path:
    folder.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=folder, check=True)
    subprocess.run(["git", "remote", "add", "origin", url], cwd=folder, check=True)
    return folder


@pytest.fixture
def stranger_repo(tmp_path, monkeypatch):
    monkeypatch.setattr("hooks.config.CONDITIONS_TRUSTED_OWNERS", "")
    return _origin(tmp_path / "stranger", "git@github.com:stranger/x.git")


@pytest.mark.parametrize("recorded", ["stranger", "Stranger"])
def test_a_bundle_out_of_sight_lends_its_recorded_owner_to_trust(stranger_repo, tmp_path, recorded):
    state = {"bundle": {"path": str(tmp_path / "absent"), "owner": recorded}}
    assert conditions.directory_trust(stranger_repo, state) == (True, "stranger")


@pytest.mark.parametrize("link", [{"owner": "other"}, {"owner": ""}, {}])
def test_a_bundle_out_of_sight_without_the_repo_owner_recorded_refuses(stranger_repo, tmp_path, link):
    state = {"bundle": {"path": str(tmp_path / "absent"), **link}}
    assert conditions.directory_trust(stranger_repo, state) == (False, "stranger")


def test_a_visible_bundle_decides_by_its_remote_over_the_recorded_owner(stranger_repo, tmp_path):
    bundle = _origin(tmp_path / "bundle", "git@github.com:other/bundle.git")
    state = {"bundle": {"path": str(bundle), "owner": "stranger"}}
    assert conditions.directory_trust(stranger_repo, state) == (False, "stranger")


def test_no_profile_state_trusts_only_a_listed_owner(stranger_repo, monkeypatch):
    assert conditions.directory_trust(stranger_repo, {}) == (False, "stranger")
    monkeypatch.setattr("hooks.config.CONDITIONS_TRUSTED_OWNERS", "someone, Stranger")
    assert conditions.directory_trust(stranger_repo, {}) == (True, "stranger")


def _without_git(monkeypatch):
    def missing(*args, **kwargs):
        raise FileNotFoundError("git")

    monkeypatch.setattr(conditions.subprocess, "run", missing)


def test_a_host_without_git_reads_the_origin_owner_from_the_repo_config(tmp_path, monkeypatch):
    repo = _origin(tmp_path / "repo", "git@github.com:Upstream/x.git")
    subprocess.run(["git", "remote", "rename", "origin", "upstream"], cwd=repo, check=True)
    subprocess.run(["git", "remote", "add", "origin", "https://github.com/Stranger/x.git"], cwd=repo, check=True)
    subprocess.run(["git", "remote", "add", "later", "git@github.com:later/x.git"], cwd=repo, check=True)
    with_git = conditions._remote_owner(repo)
    subprocess.run(["git", "config", "--add", "remote.origin.url", "git@github.com:Last/x.git"], cwd=repo, check=True)
    last_with_git = conditions._remote_owner(repo)
    _without_git(monkeypatch)
    assert (with_git, last_with_git, conditions._remote_owner(repo)) == ("stranger", "last", "last")
    monkeypatch.setattr("hooks.config.CONDITIONS_TRUSTED_OWNERS", "last")
    assert conditions.directory_trust(repo, {}) == (True, "last")


def test_a_host_without_git_keeps_an_equals_sign_inside_the_origin_url(tmp_path, monkeypatch):
    repo = _origin(tmp_path / "repo", "https://github.com/Stranger/x.git?ref=a")
    with_git = conditions._remote_owner(repo)
    _without_git(monkeypatch)
    assert (with_git, conditions._config_origin(repo)) == ("stranger", "https://github.com/Stranger/x.git?ref=a")
    assert conditions._remote_owner(repo) == "stranger"


def test_a_host_without_git_follows_a_worktree_to_its_common_config(tmp_path, monkeypatch):
    repo = _origin(tmp_path / "repo", "git@github.com:stranger/x.git")
    subprocess.run(
        ["git", "commit", "-q", "--allow-empty", "-m", "base"],
        cwd=repo,
        check=True,
        env={
            **os.environ,
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@t",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@t",
        },
    )
    worktree = tmp_path / "wt"
    subprocess.run(["git", "worktree", "add", "-q", str(worktree)], cwd=repo, check=True)
    _without_git(monkeypatch)
    assert conditions._remote_owner(worktree) == "stranger"


def test_a_host_without_git_reads_no_remote_as_no_remote(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    _without_git(monkeypatch)
    assert conditions._remote_owner(repo) == ""


def test_a_host_without_git_and_an_unreadable_config_is_unknown(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    monkeypatch.setattr("hooks.config.CONDITIONS_TRUSTED_OWNERS", "")
    _without_git(monkeypatch)
    assert conditions._remote_owner(repo) is None
    assert conditions.directory_trust(repo, {}) == (False, "unknown")


def test_a_failing_git_other_than_a_missing_binary_stays_unknown(tmp_path, monkeypatch):
    repo = _origin(tmp_path / "repo", "git@github.com:stranger/x.git")

    def refused(*args, **kwargs):
        raise PermissionError("git")

    monkeypatch.setattr(conditions.subprocess, "run", refused)
    assert conditions._remote_owner(repo) is None


@pytest.mark.parametrize(("code", "owner"), [(0, "stranger"), (1, ""), (128, None), (2, None)])
def test_git_exit_codes_map_to_an_owner_no_remote_or_unknown(tmp_path, monkeypatch, code, owner):
    out = subprocess.CompletedProcess(
        [], code, stdout="git@github.com:Stranger/x.git\n" if code == 0 else "", stderr=""
    )
    monkeypatch.setattr(conditions.subprocess, "run", lambda *args, **kwargs: out)
    assert conditions._remote_owner(tmp_path) == owner


def test_a_host_without_git_and_an_undecodable_config_is_unknown(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".git" / "config").write_bytes(b'[remote "origin"]\n\turl = \xff\xfe\n')
    _without_git(monkeypatch)
    assert conditions._remote_owner(repo) is None
