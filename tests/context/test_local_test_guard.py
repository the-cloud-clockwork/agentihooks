from pathlib import Path

import pytest

from hooks.context.shell_commands import commands
from hooks.hook_manager import BlockAction

pytestmark = pytest.mark.unit

RUNNERS = [
    "pytest -q",
    "pytest-3",
    "npx vitest@latest@extra",
    "python /venv/bin/pytest",
    "python tests/test_a.py",
    "python tests/test-a.py",
    "./test-suite.sh",
    "./test_suite.sh",
    "node -e jest.runCLI()",
    "node --eval vitest.start()",
    "/venv/bin/pytest",
    "$V/pytest",
    "python -m pytest",
    "python -m pytest -q",
    "python -mpytest",
    "python -m coverage run -m pytest",
    "python -c'import pytest; pytest.main()'",
    "bash <<'EOF'\npytest\nEOF",
    "bash <<< 'pytest -q'",
    "cat <<'EOF' | bash\npytest\nEOF",
    "echo $((1 << 2)); pytest -q",
    "python - <<'PY'\nimport pytest\npytest.main()\nPY",
    "python3 -I -m unittest discover",
    "uv run pytest",
    "uv run --project app python -m pytest",
    "uvx pytest",
    "poetry run pytest",
    "pipenv run pytest",
    "hatch run test",
    "pdm run pytest",
    "tox",
    "nox",
    "mutmut run",
    "cosmic-ray exec config.toml",
    "mutation",
    "stryker run",
    "npm test",
    "npm run test:unit",
    "npm exec -- vitest run",
    "pnpm test",
    "pnpm -C app test",
    "yarn test",
    "yarn run test:ci",
    "npx jest",
    "pnpm exec vitest run",
    "bun test",
    "vitest run",
    "jest",
    "node --test",
    "node --test=tests/*.js",
    "playwright test",
    "npx playwright test",
    "go test ./...",
    "go -C app test ./...",
    "cargo test",
    "cargo +nightly test",
    "cargo nextest run",
    "make test",
    "make -C app test-unit",
    "ctest",
    "meson test",
    "dotnet test",
    "mvn test",
    "gradle test",
    "ruby -S rspec",
    "rspec",
    "phpunit",
    "prove",
    "python -c 'import pytest; pytest.main()'",
    "python -m scripts.ci_mutation",
    "python3 -c \"import subprocess; subprocess.run(['pytest', '-q'])\"",
    "python3 -c \"__import__('pytest').main()\"",
    "python3 -c \"import runpy; runpy.run_module('pytest')\"",
    "python3 - <<'EOF'\nimport os\nos.system('python -m pytest')\nEOF",
    "node -e \"require('child_process').execSync('npx jest')\"",
    "node -e \"require('node:test')\"",
    "python3 -c \"getattr(__builtins__, '__import__')('pytest').main()\"",
    "python3 -c \"vars(__builtins__)['__import__']('unittest').main()\"",
    "node -e \"const M = require('mocha'); new M().run()\"",
    "node -e \"require('jest-cli').run()\"",
    "node -e \"require('vitest/node').startVitest('unit')\"",
    "python3 -c \"import os; getattr(os, 'system')('python -m pytest')\"",
    "python3 -c \"eval(\\\"__import__('os').system('python -m pytest')\\\")\"",
    "node -e \"require('child_process')['exec']('npx jest')\"",
    'node -e "new Function(\'require(\\"child_process\\").execSync(\\"npx jest\\")\')()"',
    "python3 - $'\\' ' <<EOF\nimport pytest; pytest.main(); print(\"'\")  # \"\nEOF",
    "# don't\npython3 - <<'EOF'\nimport pytest; pytest.main(); print(\"'\")  # \"\nEOF",
    "cd tests # run them\npytest -q",
    "echo a#b\npytest -q",
    "echo \\ #x; pytest -q",
    "node -e \"import('vitest/node').then(v => v.startVitest('unit'))\"",
    "node --input-type=module -e \"import M from 'mocha'; await new M().run()\"",
    "python3 -c \"import asyncio; asyncio.run(asyncio.create_subprocess_shell('python -m pytest'))\"",
    "python3 -c \"eval('import pytest; pytest.main()')\"",
    "python3 -c \"exec(compile('import pytest; pytest.main()', 'x', 'exec'))\"",
    'node -e "eval(\'require(\\"mocha\\").run()\')"',
    "node -e \"const m = 'mocha'; new (require(m))().run()\"",
    "node -e \"require('vm').runInThisContext('require(\\\"jest\\\").run()')\"",
    "node --input-type=module -e \"import { startVitest } from 'vitest/node'; await startVitest('unit')\"",
]

WRAPPERS = [
    "{}",
    "timeout 30s {}",
    "timeout --signal TERM --kill-after=5s 30s {}",
    "timeout -s TERM -k 5s 30s {}",
    "sudo -u worker -- {}",
    "sudo --user=worker {}",
    "nice -n 10 {}",
    "nice --adjustment=10 {}",
    "env -i -u UNUSED FOO=bar {}",
    "FOO=bar {}",
    "env -S '{}'",
    "env -S'{}'",
    "env --split-string='{}'",
    "command -- {}",
    "nohup {}",
    "timeout --foreground 30s sudo -n nice -n 5 env FOO=bar {}",
    "bash -lc '{}'",
]


@pytest.mark.parametrize("command", RUNNERS)
def test_test_and_mutation_commands_are_blocked_by_default(command, monkeypatch):
    from hooks.context.local_test_guard import check_local_tests

    monkeypatch.delenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN", raising=False)
    with pytest.raises(BlockAction, match="run Proofs so CI runs the tests"):
        check_local_tests({"tool_name": "Bash", "tool_input": {"command": command}})


@pytest.mark.parametrize("wrapper", WRAPPERS)
def test_wrapped_test_commands_are_blocked(wrapper, monkeypatch):
    from hooks.context.local_test_guard import check_local_tests

    monkeypatch.delenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN", raising=False)
    assert ["pytest", "-q"] in commands(wrapper.format("pytest -q"))
    with pytest.raises(BlockAction):
        check_local_tests({"tool_name": "Bash", "tool_input": {"command": wrapper.format("pytest -q")}})


@pytest.mark.parametrize("value", ["true", "TRUE"])
def test_explicit_true_allows_tests(value, monkeypatch):
    from hooks.context.local_test_guard import check_local_tests

    monkeypatch.setenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN", value)
    check_local_tests({"tool_name": "Bash", "tool_input": {"command": "pytest -q"}})


@pytest.mark.parametrize(
    "command",
    [
        "echo pytest",
        "python -m json.tool",
        "python -m json.tool pytest",
        "python -m",
        "python -c",
        "python -c pass pytest",
        "python -mjson.tool",
        "python app.py",
        "python test_app.txt",
        "node -e console.log(1)",
        "node jest",
        "ruby app.rb",
        "./build.sh",
        "./test-app.txt",
        "echo '\\$(pytest)'",
        """echo '\\`pytest`'""",
        "printf '%s' 'pytest -q'",
        "git show tests/test_a.py",
        "npm install",
        "npm run build",
        "go build",
        "cargo check",
        "make build",
        "cat <<'EOF'\npytest -q\nEOF",
        "# pytest\necho ok",
    ],
)
def test_non_test_commands_pass(command, monkeypatch):
    from hooks.context.local_test_guard import check_local_tests

    monkeypatch.delenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN", raising=False)
    check_local_tests({"tool_name": "Bash", "tool_input": {"command": command}})


@pytest.mark.parametrize(
    "command",
    [
        "grep -n pytest .github/workflows/test.yml",
        "grep -n '<<' .github/workflows/test.yml",
        'grep -n "cat <<EOF" .github/workflows/test.yml',
        "grep -c \\<\\< tests/test_a.py",
        "awk '/<<EOF/,/^EOF/' .github/workflows/test.yml",
        "sed -n '/pytest/,+3p' .github/workflows/test.yml",
        "cat tests/context/test_local_test_guard.py",
        "git show origin/dev:.github/workflows/test.yml | grep -n 'python -m pytest'",
        "python3 -c \"import pathlib; p = pathlib.Path('t.yml'); p.write_text(p.read_text().replace('pytest -x', 'pytest -q'))\"",
        "python3 - <<'EOF'\nfrom pathlib import Path\np = Path('.github/workflows/test.yml')\nold = '''run: python -m pytest -x'''\n"
        'p.write_text(p.read_text().replace(old, "run: python -m pytest -q"))  # pytest\nEOF',
        "node -e \"fs.writeFileSync('p.json', s.replace('jest', 'vitest')) // jest\"",
        "python3 -c \"print('pytest')\"",
        "python3 -c \"import pathlib; p = pathlib.Path('ecosystem.yml'); p.write_text(p.read_text().replace('pytest -x', 'pytest -q'))\"",
        "python3 -c \"print(open('pytest.ini').read())\"",
        "node -e \"console.log('jest')\"",
        "echo ok #c; pytest -q",
        " # ok; pytest -q",
        "# ok; pytest -q\necho done",
        "python3 -c'print(1)  # pytest'",
        "cat 'a\\' <<EOF\npytest\nEOF",
        "cat \\\\'x' <<EOF\npytest\nEOF",
        "cat $'a' <<EOF\npytest\nEOF",
        "python3 -c \"'" + "\\\\" * 80 + '"',
        "echo \"don't\" # it's\ncat <<EOF\npytest\nEOF",
        "grep -n '^<<<<<<< \\|^=======\\|^>>>>>>> ' .github/workflows/test.yml",
        'git show HEAD:tests/test_a.py | grep -c "<<<<<<< HEAD"',
    ],
)
def test_reads_and_quoted_runner_names_pass(command, monkeypatch):
    from hooks.context.local_test_guard import check_local_tests

    monkeypatch.delenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN", raising=False)
    check_local_tests({"tool_name": "Bash", "tool_input": {"command": command}})


@pytest.mark.parametrize(
    "command",
    [
        "python3 filter.py report.json tests/test_a.py",
        "python3 -I scripts/read_artifact.py --test tests/context/test_local_test_guard.py artifact/report.json",
        "python3 -W ignore filter.py tests/test_a.py",
        "unzip -p artifact.zip report.json | python3 filter.py - tests/test_a.py",
        "python3 - tests/test_a.py < filter.py",
        "python3 -mjson.tool tests/test_a.py",
        "python3 -cpass tests/test_a.py",
        "jq '.tests[] | select(.nodeid | startswith(\"tests/test_a.py\"))' artifact/report.json",
    ],
)
def test_filters_over_an_artifact_naming_a_test_file_pass(command, monkeypatch):
    from hooks.context.local_test_guard import check_local_tests

    monkeypatch.delenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN", raising=False)
    check_local_tests({"tool_name": "Bash", "tool_input": {"command": command}})


@pytest.mark.parametrize(
    "command",
    [
        "python3 -I tests/test_a.py report.json",
        "python3 -W ignore tests/test_a.py",
        "python3 -X dev /venv/bin/pytest -q",
        "python3 --check-hash-based-pycs never /venv/bin/pytest -q",
        "python3 tests/test_a.py -c x",
        "python2 -Q new tests/test_a.py",
    ],
)
def test_a_test_file_run_as_the_script_is_still_blocked(command, monkeypatch):
    from hooks.context.local_test_guard import check_local_tests

    monkeypatch.delenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN", raising=False)
    with pytest.raises(BlockAction, match="run Proofs"):
        check_local_tests({"tool_name": "Bash", "tool_input": {"command": command}})


@pytest.mark.parametrize(
    "target,name,args",
    [
        ("claude", "Bash", {"command": "pytest"}),
        ("codex", "exec", {"cmd": "pytest"}),
        ("copilot", "bash", {"command": "pytest"}),
    ],
)
def test_pre_tool_use_blocks_each_harness(target, name, args, monkeypatch):
    from hooks import config, hook_manager
    from hooks.targets.normalizer import normalize_payload

    monkeypatch.setenv("AGENTIHOOKS_TARGET", target)
    monkeypatch.setattr(config, "SECRETS_MODE", "off")
    monkeypatch.setattr(config, "QUOTA_POLICY_ENABLED", False)
    monkeypatch.delenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN", raising=False)
    payload = normalize_payload({"tool_name": name, "tool_input": args, "session_id": "local-test-guard"})
    with pytest.raises(BlockAction, match="run Proofs"):
        hook_manager.on_pre_tool_use(payload)


CLEARANCE_WRITER = (
    "python3 - <<'PY'\n"
    "import json\n"
    "from pathlib import Path\n"
    "from scripts.ci_mutation.clearances import write_clearance\n"
    "root = Path('/home/iamroot/dev/worktrees/agentihooks/engineer-323133-0837')\n"
    "records = json.loads(Path('/home/iamroot/scratchpad/agentihooks/rig-grade-swarm-mt3/"
    "standards-equivalence-rulings.json').read_text())\n"
    "for record in records:\n"
    "    write_clearance(root, record['key'], {'reader': 'Standards reader', 'reason': record['reason']})\n"
    "print(len(records))\n"
    "PY"
)
CLEARANCE_COMMAND = (
    "python3 -m scripts.ci_mutation.clearances write ~/scratchpad/agentihooks/t466/report.json "
    "hooks.example.x_f__mutmut_1 hooks.example.x_g__mutmut_2 "
    "--reader 'Standards reader' --reason 'Same output for every input'"
)


@pytest.mark.parametrize(
    "args",
    [
        {"cmd": CLEARANCE_WRITER},
        {"command": CLEARANCE_WRITER},
        {"cmd": "python3 -m scripts.ci_mutation.clearances"},
        {"cmd": CLEARANCE_COMMAND},
        {"command": CLEARANCE_COMMAND},
    ],
)
def test_native_clearance_writer_passes(args, monkeypatch):
    from hooks.context.local_test_guard import check_local_tests
    from hooks.targets.normalizer import normalize_payload

    monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
    monkeypatch.delenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN", raising=False)
    check_local_tests(normalize_payload({"tool_name": "exec", "tool_input": args}))


@pytest.mark.parametrize(
    "command",
    [
        CLEARANCE_WRITER.removesuffix("PY") + "from scripts.ci_mutation.runner import main\nmain()\nPY",
        CLEARANCE_WRITER.removesuffix("PY") + "import scripts.ci_mutation.selection\nPY",
        CLEARANCE_WRITER.removesuffix("PY") + "import subprocess\nsubprocess.run(['python', '-m', 'pytest'])\nPY",
        CLEARANCE_WRITER.removesuffix("PY") + "import pytest\npytest.main()\nPY",
        CLEARANCE_WRITER + "\npython -m scripts.ci_mutation",
        "python3 -m scripts.ci_mutation",
        CLEARANCE_WRITER.removesuffix("PY") + "from scripts.ci_mutation.report import clearance_key\nPY",
        "python3 -c 'from scripts.ci_mutation.report import clearance_key; print(clearance_key(p, r))'",
        CLEARANCE_COMMAND + " && python3 -m scripts.ci_mutation.report out.json 0 1 hooks/example.py",
    ],
)
def test_clearance_writer_mixed_with_a_runner_is_blocked(command, monkeypatch):
    from hooks.context.local_test_guard import check_local_tests
    from hooks.targets.normalizer import normalize_payload

    monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
    monkeypatch.delenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN", raising=False)
    with pytest.raises(BlockAction, match="run Proofs"):
        check_local_tests(normalize_payload({"tool_name": "exec", "tool_input": {"cmd": command}}))


MUTATION_GATE_PATHS = [
    "python scripts/ci_mutation/__main__.py --base origin/dev",
    "python3 scripts/ci_mutation/__main__.py --base origin/dev",
    "python ./scripts/ci_mutation/__main__.py --base origin/dev",
    "python /home/u/dev/agentihooks/scripts/ci_mutation/__main__.py --base origin/dev",
    "python scripts/ci_mutation --base origin/dev",
    "python scripts/gates/../ci_mutation/__main__.py --base origin/dev",
]


@pytest.mark.parametrize("key", ["command", "cmd"])
@pytest.mark.parametrize("command", MUTATION_GATE_PATHS)
def test_mutation_gate_run_by_its_file_path_is_blocked(command, key, monkeypatch):
    from hooks.context.local_test_guard import check_local_tests

    monkeypatch.delenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN", raising=False)
    with pytest.raises(BlockAction, match="run Proofs"):
        check_local_tests({"tool_name": "Bash", "tool_input": {key: command}})


@pytest.mark.parametrize("command", MUTATION_GATE_PATHS)
def test_native_codex_mutation_gate_file_path_is_blocked(command, monkeypatch):
    from hooks.context.local_test_guard import check_local_tests
    from hooks.targets.normalizer import normalize_payload

    monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
    monkeypatch.delenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN", raising=False)
    with pytest.raises(BlockAction, match="run Proofs"):
        check_local_tests(normalize_payload({"tool_name": "exec", "tool_input": {"cmd": command}}))


@pytest.mark.parametrize(
    "command",
    [
        "python scripts/other.py",
        "python3 scripts/ci_mutation_notes.py",
        "python myscripts/ci_mutation/x.py",
        "python3 scripts/ci_mutation/clearances.py",
    ],
)
def test_unrelated_script_paths_pass(command: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from hooks.context.local_test_guard import check_local_tests

    monkeypatch.delenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN", raising=False)
    check_local_tests({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(tmp_path)})


TYPE_CHECKS = [
    "basedpyright",
    "basedpyright scripts/type_gate.py",
    "$V/basedpyright --outputjson",
    "uv run basedpyright",
    "uvx basedpyright@1.40.2",
    "uvx --from basedpyright basedpyright hooks",
    "python -m basedpyright --outputjson",
    "python3 -I -mbasedpyright",
    "python3 -Im basedpyright",
    "python /venv/bin/basedpyright hooks",
    "python -m scripts.type_gate --tree",
    "$V/python -m scripts.type_gate --base /tmp/base --head .",
    "AGENTIHOOKS_TYPE_WORKERS=1 python3 -W ignore -m scripts.type_gate --write",
    "python3 -Im scripts.type_gate --tree",
    "python scripts/type_gate.py --tree",
    "python3 -I ./scripts/type_gate.py --tree",
    "python /home/u/dev/agentihooks/scripts/type_gate.py --tree",
    "cd scripts && python type_gate.py --tree",
    "cd /elsewhere/agentihooks/scripts; python type_gate.py --tree",
    "python -m scripts.type_env --base /tmp/base --head .",
    "python scripts/type_env.py --base /tmp/base --head .",
    "git fetch -q && python -m scripts.type_gate --tree | tail -5",
    "eval 'python -m scripts.type_gate --tree'",
    "bash -c 'basedpyright hooks'",
    "python3 -c 'import basedpyright; basedpyright.main()'",
    "python3 -c 'import scripts.type_gate as g; g.main()'",
    "python3 -Ic 'from scripts import type_gate; type_gate.main()'",
    "python3 -c \"import subprocess; subprocess.run(['basedpyright', 'hooks'])\"",
    "python3 -c \"import runpy; runpy.run_module('scripts.type_gate')\"",
    "python3 - <<'EOF'\nfrom scripts.type_gate import main\nmain(['--tree'])\nEOF",
]


@pytest.mark.feature("local-guard-type-checker-runs")
@pytest.mark.parametrize("key", ["command", "cmd"])
@pytest.mark.parametrize("command", TYPE_CHECKS)
def test_a_direct_type_checker_run_is_blocked(
    command: str, key: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from hooks.context.local_test_guard import check_local_tests

    monkeypatch.delenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN", raising=False)
    with pytest.raises(BlockAction, match="run Proofs") as refusal:
        check_local_tests({"tool_name": "Bash", "tool_input": {key: command}, "cwd": str(tmp_path)})
    assert "gh workflow run proofs.yml --ref BRANCH -f proof=type-gate" in str(refusal.value)
    assert "Set AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN=true to opt in to local runs." in str(refusal.value)


@pytest.mark.feature("local-guard-type-checker-runs")
@pytest.mark.parametrize("command", TYPE_CHECKS)
def test_the_opt_in_allows_a_type_checker_run(command: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from hooks.context.local_test_guard import check_local_tests

    monkeypatch.setenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN", "true")
    check_local_tests({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(tmp_path)})


@pytest.mark.feature("local-guard-type-checker-runs")
@pytest.mark.parametrize(
    "command",
    [
        "python -m scripts.ci_prepush",
        "python -m scripts.ci_prepush --refresh-types",
        "gh workflow run proofs.yml --ref my-branch -f proof=type-gate",
        "rg basedpyright scripts",
        "grep -rn 'python -m scripts.type_gate' docs",
        "git log --oneline -5 -- scripts/type_gate.py",
        "git log --grep 'basedpyright hooks'",
        "git show origin/dev:scripts/type_gate.py | grep -n basedpyright",
        "sed -n 1,40p scripts/type_gate.py",
        "which basedpyright",
        "uv pip install basedpyright==1.40.2",
        "echo 'run python -m scripts.type_gate --tree in CI'",
        "python -m json.tool scripts/type_gate.py",
        "python -m ruff check scripts/type_gate.py",
        "python filter.py scripts/type_gate.py",
        "python -m scripts.type_gate_notes",
        "python scripts/type_gate_notes.py",
        "python -c 'print(1)' scripts/type_gate.py",
        "python3 -c \"print('basedpyright')\"",
        "python3 -c \"import pathlib; print(pathlib.Path('scripts/type_gate.py').read_text())\"",
        "python3 - <<'EOF'\nfrom pathlib import Path\nPath('notes.md').write_text('run basedpyright in CI')\nEOF",
        "python -W",
        "python -m",
    ],
)
def test_a_command_that_only_names_the_type_checker_passes(
    command: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from hooks.context.local_test_guard import check_local_tests

    monkeypatch.delenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN", raising=False)
    check_local_tests({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(tmp_path)})


PLANNER_WRAPPER = (
    "from pathlib import Path\nimport sys\nsys.path.insert(0, str(Path.cwd()))\n"
    "from scripts.ci_mutation import plan\nraise SystemExit(plan.main())\n"
)


@pytest.mark.parametrize(
    "command",
    [
        f"S=~/scratchpad/x; cat > \"$S/run_main.py\" <<'EOF'\n{PLANNER_WRAPPER}EOF\n"
        'cd /w && timeout 400 ~/.venv/bin/python "$S/run_main.py" --base abc > "$S/log" 2>&1',
        f"cat <<'EOF' > probe.py\n{PLANNER_WRAPPER}EOF\npython3 -X faulthandler probe.py",
        "tee profile2.py >/dev/null <<EOF\nimport pytest\npytest.main()\nEOF\npython profile2.py",
        f"cd /w\ncat > probe.py <<'EOF'\n{PLANNER_WRAPPER}EOF\npython probe.py",
        f"cat > notes.py <<-EOF\n\tprint(1)\n\tEOF\ncat > probe.py <<'EOF'\n{PLANNER_WRAPPER}EOF\npython probe.py",
    ],
)
def test_a_wrapper_script_written_by_a_heredoc_is_judged_by_its_source(command, monkeypatch):
    from hooks.context.local_test_guard import check_local_tests

    monkeypatch.delenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN", raising=False)
    with pytest.raises(BlockAction, match="run Proofs"):
        check_local_tests({"tool_name": "Bash", "tool_input": {"command": command}})


def test_a_wrapper_script_on_disk_is_judged_by_its_source(tmp_path, monkeypatch):
    from hooks.context.local_test_guard import check_local_tests

    monkeypatch.delenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN", raising=False)
    monkeypatch.setenv("PROBE_DIR", str(tmp_path))
    (tmp_path / "profile2.py").write_text(PLANNER_WRAPPER)
    (tmp_path / "report.py").write_text("print('scripts are fine')\n")
    for command in [
        f"python {tmp_path}/profile2.py",
        "python $PROBE_DIR/profile2.py",
        f"cd {tmp_path} && python profile2.py",
    ]:
        with pytest.raises(BlockAction, match="run Proofs"):
            check_local_tests({"tool_name": "Bash", "tool_input": {"command": command}})
    check_local_tests({"tool_name": "Bash", "tool_input": {"command": f"python {tmp_path}/report.py"}})


def test_a_wrapper_script_is_read_from_the_payload_folder(tmp_path, monkeypatch):
    from hooks.context import local_test_guard

    monkeypatch.delenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN", raising=False)
    monkeypatch.chdir(tmp_path)
    folder = tmp_path / "work"
    folder.mkdir()
    (folder / "profile2.py").write_text(PLANNER_WRAPPER)
    (folder / "notes.py").write_bytes(b"print('\xff')\n")
    for command in [
        "python profile2.py",
        "python3@3.12 profile2.py",
        "python profile2.py <<'EOF'\nEOF",
        "cat > /elsewhere/profile2.py <<'EOF'\nprint(1)\nEOF\npython profile2.py",
    ]:
        with pytest.raises(BlockAction, match="run Proofs"):
            local_test_guard.check_local_tests(
                {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(folder)}
            )
    local_test_guard.check_local_tests(
        {"tool_name": "Bash", "tool_input": {"command": "python notes.py"}, "cwd": str(folder)}
    )


@pytest.mark.parametrize(
    "command",
    [
        'cat > "$S/report.py" <<\'EOF\'\nimport json\nprint(json.dumps({}))\nEOF\npython "$S/report.py"',
        f"cat > notes.md <<'EOF'\n{PLANNER_WRAPPER}EOF\npython report.py",
        "python missing_script.py",
        "cat > read_runner.py <<'EOF'\nimport inspect\nimport mutmut.__main__ as runner\n"
        "print(inspect.getsource(runner))\nEOF\npython3 read_runner.py",
    ],
)
def test_wrapper_scripts_that_run_no_tests_pass(command, monkeypatch):
    from hooks.context.local_test_guard import check_local_tests

    monkeypatch.delenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN", raising=False)
    check_local_tests({"tool_name": "Bash", "tool_input": {"command": command}})


def test_later_commands_and_substitutions_are_checked(monkeypatch):
    from hooks.context.local_test_guard import check_local_tests

    monkeypatch.delenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN", raising=False)
    for command in [
        "echo ok && pytest",
        "echo $(pytest)",
        'echo "$(pytest)"',
        """echo "'$(pytest)'" """,
        """echo "$(env -S 'pytest -q')" """,
        "echo `pytest`",
        "if true; then pytest; fi",
    ]:
        with pytest.raises(BlockAction):
            check_local_tests({"tool_name": "Bash", "tool_input": {"command": command}})


def test_empty_shell_payloads_and_non_shell_tools_pass(monkeypatch):
    from hooks.context.local_test_guard import check_local_tests

    monkeypatch.delenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN", raising=False)
    for payload in [
        {"tool_name": "Bash"},
        {"tool_name": "Bash", "tool_input": {}},
        {"tool_name": "Read", "tool_input": {"command": "pytest"}},
    ]:
        check_local_tests(payload)


def test_invalid_shell_syntax_is_denied_with_ci_guidance(monkeypatch):
    from hooks.context.local_test_guard import check_local_tests

    monkeypatch.delenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN", raising=False)
    with pytest.raises(BlockAction, match="run Proofs so CI runs the tests"):
        check_local_tests({"tool_name": "Bash", "tool_input": {"command": 'echo "'}})


def test_pretool_preserves_the_commit_guard_payload(monkeypatch):
    from hooks import config, hook_manager
    from hooks.context import branch_guard

    monkeypatch.setattr(config, "SECRETS_MODE", "off")
    monkeypatch.setattr(config, "QUOTA_POLICY_ENABLED", False)
    monkeypatch.setattr(branch_guard, "check_branch_guard", lambda payload: None)
    payload = {"tool_name": "Bash", "tool_input": {"command": "git commit"}, "session_id": "commit-guard"}

    def commit_guard(received):
        assert received is payload
        raise BlockAction("protected commit")

    monkeypatch.setattr(branch_guard, "check_commit_on_main", commit_guard)
    with pytest.raises(BlockAction, match="protected commit"):
        hook_manager.on_pre_tool_use(payload)


def test_pretool_guard_failure_logs_and_flushes_its_warning(monkeypatch):
    import io
    from unittest.mock import Mock

    from hooks import config, hook_manager
    from hooks.context import branch_guard

    class Output(io.StringIO):
        def __init__(self):
            super().__init__()
            self.flushes = 0

        def flush(self):
            self.flushes += 1
            super().flush()

    for flag in (
        "QUOTA_POLICY_ENABLED",
        "BROADCAST_ENABLED",
        "ENFORCEMENT_INJECTION_ENABLED",
        "RETRY_BREAKER_ENABLED",
        "BRAIN_ENABLED",
    ):
        monkeypatch.setattr(config, flag, False)
    monkeypatch.setattr(config, "SECRETS_MODE", "off")
    log = Mock()
    monkeypatch.setattr(hook_manager, "log", log)
    stderr = Output()
    monkeypatch.setattr(hook_manager.sys, "stderr", stderr)

    def fail(payload):
        raise RuntimeError("offline")

    monkeypatch.setattr(branch_guard, "check_branch_guard", fail)
    hook_manager.on_pre_tool_use(
        {"tool_name": "Bash", "tool_input": {"command": "echo ready"}, "session_id": "guard-failure"}
    )
    log.assert_any_call("branch_guard check failed", {"error": "offline"})
    assert stderr.getvalue() == "WARNING: branch_guard check failed (offline) — guard bypassed\n"
    assert stderr.flushes == 1


SOURCE_INSPECTION = (
    "/home/iamroot/dev/tcc-ecosystem/.venv/bin/python - <<'PY'\n"
    "import inspect\n"
    "import mutmut.__main__ as runner\n"
    "print(inspect.getsource(runner.copy_also_copy_files))\n"
    "PY"
)

ISSUE_BODY_WRITER = (
    "python3 - <<'PY'\n"
    "import json\n"
    "from pathlib import Path\n"
    "folder = Path('/home/iamroot/.agentihooks/swarm/rig-grade-swarm-doctor/tasks/t402')\n"
    "body = '''Mutation preparation omits deployment fixtures and mutation clearance records read by selected tests, "
    "so clean baselines fail before grading. Seam: prepare_workspace and the copied mutmut fixture inventory. "
    "Discover supporting data from repository reads in selected tests, preserve existing copied support, and exclude "
    "unrelated new data. Include deployment templates and subprocess script inputs.\n\n"
    "Land compatibility inventory tests first, then the repair. Record red and green CI runs and the affected "
    "branches' next preparation results. Failing preparation evidence: Mutation preflight runs 39107649399 and "
    "39108488212. Run 39108017785 failed touched Sonar tests before preparation and is not evidence for this defect.\n"
    "'''\n"
    "(folder / 'issue-body.json').write_text(json.dumps({'body': body}))\n"
    "PY"
)


@pytest.mark.parametrize(
    "command",
    [
        SOURCE_INSPECTION,
        "python3 -c 'import inspect; from scripts.ci_mutation import selection; print(inspect.getsource(selection))'",
        "python3 -c 'import inspect, pytest; print(inspect.signature(pytest.main))'",
        "python3 -c 'from inspect import getsourcefile; from mutmut.__main__ import cli; print(getsourcefile(cli))'",
        "python3 -c 'import inspect, scripts.ci_mutation.selection; print(inspect.getsource(scripts.ci_mutation.selection))'",
        "python3 - <<'PY'\nimport inspect\nimport mutmut.__main__ as runner  # read only, no subprocess\n"
        "print(inspect.getsource(runner))\nPY",
        "python3 -c 'import inspect, pytest as XXXX; print(inspect.getsource(XXXX))'",
        ISSUE_BODY_WRITER,
    ],
)
def test_source_inspection_and_prose_naming_a_runner_pass(command, monkeypatch):
    from hooks.context.local_test_guard import check_local_tests
    from hooks.targets.normalizer import normalize_payload

    monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
    monkeypatch.delenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN", raising=False)
    check_local_tests(normalize_payload({"tool_name": "exec", "tool_input": {"cmd": command}}))


@pytest.mark.parametrize(
    "command",
    [
        SOURCE_INSPECTION.removesuffix("PY") + "runner.cli()\nPY",
        SOURCE_INSPECTION.removesuffix("PY") + "import subprocess\nsubprocess.run(['mutmut', 'run'])\nPY",
        SOURCE_INSPECTION.removesuffix("PY") + "print(inspect.getsource(runner.cli()))\nPY",
        "python3 -c 'import inspect; import mutmut.__main__ as runner'",
        "python3 -c 'import inspect, unittest.__main__ as m; print(inspect.getsource(m))'",
        "python3 -c 'import inspect; from unittest import __main__ as m; print(inspect.getsource(m))'",
        "python3 -c 'import inspect, pytest; print(inspect.getsource(pytest)); pytest.main()'",
        "python3 -c 'import inspect, pytest as p; inspect.getsource(p); p = p.main()'",
        "python3 -c \"import inspect, importlib; print(inspect.getsource(importlib.import_module('pytest')))\"",
        'python3 -c "f\'{__import__(\\"pytest\\").main()}\'"',
        ISSUE_BODY_WRITER.removesuffix("PY") + "import subprocess\nsubprocess.run(['mutmut', 'run'])\nPY",
        "python3 -c \"import inspect, pytest, sys; print(inspect.getsource(pytest)); sys.modules['pytest'].main()\"",
        "python3 -c \"import runpy; runpy._run_module_as_main('pytest'); print('launch via subprocess')\"",
        "python3 -c \"import runpy; runpy._run_module_as_main('pytest')\"",
        "python3 -c \"import inspect, pytest, sys; print(inspect.getsource(pytest)); sys.modules['pyt'+'est'].main()\"",
        "python3 -c \"import inspect, pytest, sys; print(inspect.getsource(pytest)); getattr(sys.modules['pytest'], 'main')()\"",
        "python3 -c 'import inspect, pytest, os; print(inspect.getsource(pytest)); os.getfile(pytest)'",
        "python3 -c 'import pytest; from doctest import getfile; print(getfile(pytest))'",
        "python3 -c 'import pytest; from inspect import cleandoc; print(cleandoc(pytest))'",
        "python3 -c 'import inspect, pytest; print(inspect.getsource(pytest)); pytest.main('",
        "python3 -c 'import inspect, mutmut.__main__ as runner; print(inspect.getsource(runner), pytest.main)'",
        "python3 -c \"import inspect, pytest, sys\n@sys.modules['pyt'+'est'].main\ndef f(): pass\n"
        'print(inspect.getsource(pytest))"',
    ],
)
def test_runner_use_beside_an_inspection_is_blocked(command, monkeypatch):
    from hooks.context.local_test_guard import check_local_tests
    from hooks.targets.normalizer import normalize_payload

    monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
    monkeypatch.delenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN", raising=False)
    with pytest.raises(BlockAction, match="run Proofs"):
        check_local_tests(normalize_payload({"tool_name": "exec", "tool_input": {"cmd": command}}))


GH_JOB_READER = (
    "import json\n"
    "import subprocess\n"
    "out = subprocess.run(['gh', 'api', 'repos/o/r/actions/runs/1/jobs'], capture_output=True, text=True).stdout\n"
    "wanted = ('unit pytest shard 1', 'Tests / unit (pytest 3.12)', 'mutation stats', 'pytest shard 1', 'pytest 3.12')\n"
    "print('Re-run locally with python -m pytest')\n"
    "for job in json.loads(out)['jobs']:\n"
    "    if job['name'] in wanted:\n"
    "        print(f\"{job['name']} pytest {job['conclusion']}\")\n"
)


def test_a_script_that_launches_gh_and_names_a_runner_in_data_passes(tmp_path, monkeypatch):
    from hooks.context.local_test_guard import check_local_tests

    monkeypatch.delenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN", raising=False)
    (tmp_path / "measure.py").write_text(GH_JOB_READER)
    check_local_tests({"tool_name": "Bash", "tool_input": {"command": "python3 measure.py"}, "cwd": str(tmp_path)})
    check_local_tests(
        {"tool_name": "Bash", "tool_input": {"command": f"cat > m.py <<'EOF'\n{GH_JOB_READER}EOF\npython3 m.py"}}
    )
    (tmp_path / "noted.py").write_text(f"{GH_JOB_READER}subprocess.run(['ls'])  # filters pytest jobs\n")
    check_local_tests({"tool_name": "Bash", "tool_input": {"command": "python3 noted.py"}, "cwd": str(tmp_path)})


@pytest.mark.parametrize(
    "launch",
    [
        "subprocess.run(['pytest', '-q'])",
        "subprocess.run([sys.executable, '-m', 'pytest'])",
        "subprocess.run(['python3', '-m', 'unittest', 'discover'])",
        "subprocess.run(['python', '-m', 'scripts.ci_mutation'])",
        "subprocess.run(['mutmut', 'run'])",
        "subprocess.run('cd tests && pytest -q', shell=True)",
        "subprocess.run('uv run pytest tests', shell=True)",
        "os.system('timeout 60 .venv/bin/pytest -x')",
        "subprocess.run(f'{sys.executable} -m pytest', shell=True)",
        "subprocess.run('{} -m pytest'.format(sys.executable), shell=True)",
        "subprocess.run(['python', '-mpytest', 'tests'])",
        "os.system('%s -m pytest' % sys.executable)",
        "os.system('$PY -m pytest')",
        "os.system('bash -c pytest')",
        "os.system('sh -lc pytest')",
        "os.system('$(which pytest) -q')",
        "os.system('uv run --extra dev pytest')",
        "os.system('pytest tests/context')",
        "os.system('pytest 2>&1')",
        "os.system('pytest > out.log')",
        "os.system('pytest>out.log')",
        "os.system('pytest .')",
        "os.system('pytest tests_unit')",
        "os.system('pytest testdir')",
        "os.system('python -W ignore -m pytest')",
        "os.system('python3 -X dev -B -m unittest discover')",
    ],
)
def test_a_gh_reader_that_also_launches_a_runner_is_blocked(launch, tmp_path, monkeypatch):
    from hooks.context.local_test_guard import check_local_tests

    monkeypatch.delenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN", raising=False)
    (tmp_path / "runs.py").write_text(f"import os\nimport sys\n{GH_JOB_READER}{launch}\n")
    with pytest.raises(BlockAction, match="run Proofs"):
        check_local_tests({"tool_name": "Bash", "tool_input": {"command": "python3 runs.py"}, "cwd": str(tmp_path)})


@pytest.mark.feature("local-tests-while-troubleshooting")
def test_troubleshooting_mode_does_not_open_local_tests(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from hooks.context import master_coding
    from hooks.context.local_test_guard import check_local_tests

    monkeypatch.delenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN", raising=False)
    monkeypatch.delenv("AGENTIHOOKS_SWARM", raising=False)
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    payload = {"tool_name": "Bash", "tool_input": {"command": "pytest -q tests/test_a.py"}, "session_id": "trouble"}
    master_coding.record_seat("trouble", "swarm", "master")
    assert master_coding.observe("trouble", "troubleshooting mode", typed=True) == ""
    assert master_coding.observe("trouble", "allow-master-coding", typed=True) == "open"
    with pytest.raises(BlockAction, match="run Proofs") as denied:
        check_local_tests(payload)
    assert "troubleshoot" not in str(denied.value).lower()
    monkeypatch.setenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN", "true")
    check_local_tests(payload)
    master_coding.close("trouble")


CRON_ORDER = (
    'agentihooks cron add --expr "0 3 * * *" --tz CET --seat master@rig "$(cat <<\'E\'\n'
    'DOC EMAIL, his words: "Every 6 hours, like the same order, but it\'s going to be again until all of it is done." '
    "Say what runs: pytest -q; `pytest`, $(pytest) and (pytest).\n"
    'E\n)" | cut -c1-400; agentihooks cron list 2>/dev/null | python3 -c "\n'
    "import sys,json\n"
    "s=sys.stdin.read(); s=s[:s.rfind(']')+1]\n"
    "for c in json.loads(s):\n"
    "    if 'EMAIL' in c['payload'][:30]: print(c['id'],c.get('expression'))\""
)


@pytest.mark.parametrize(
    "command",
    [
        CRON_ORDER,
        "agentihooks cron add \"$(cat <<'E'\nit's one\nE\n)\"",
        "agentihooks cron add $(cat <<'E'\nrun \"a\"; pytest -q; it's\nE\n)",
        "git commit -m \"$(cat <<'E'\nDon't run `pytest -q` here; pytest\nE\n)\" && git push",
        "agentihooks cron add ';' pytest",
        'agentihooks msg send a "run; pytest -q"',
        "agentihooks msg send a 'run `pytest -q` $(pytest) now; pytest'",
    ],
)
@pytest.mark.feature("local-test-guard-quoted-text")
def test_the_quoted_text_of_a_message_is_not_a_command(command: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks.context.local_test_guard import check_local_tests

    monkeypatch.delenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN", raising=False)
    check_local_tests({"tool_name": "Bash", "tool_input": {"command": command}})


@pytest.mark.parametrize(
    "command",
    [
        "pytest -q",
        "bash -c 'pytest -q'",
        "env bash -c 'pytest -q'",
        "env T=1 pytest -q",
        "T=1 pytest -q",
        "$VENV/bin/pytest -q",
        "cat x | pytest -q",
        "pytest -q | tail -5",
        "mutmut run | tail -5",
        "bash <<'E'\npytest -q\nE",
        'agentihooks cron add "$(pytest -q)"',
        'agentihooks cron add "$(echo "a b"; pytest -q)"',
        'agentihooks cron add "$(echo $(pytest -q))"',
        "python3 -c \"$(cat <<'E'\nimport pytest; pytest.main()\nE\n)\"",
        'D="$(dirname "$(readlink -f x)")" pytest -q',
        'D="$(dirname "$(readlink -f x)"\n)" pytest -q',
        "agentihooks cron add 'one; two'; pytest -q",
        "agentihooks cron add \"$(cat <<'E'\nplain words\nE\n)\"; pytest -q",
        "agentihooks cron add \"$(cat <<'E'\nplain words\nE\n)\" | mutmut run",
    ],
)
@pytest.mark.feature("local-test-guard-quoted-text")
def test_a_real_run_beside_or_behind_quoted_text_stays_blocked(command: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks.context.local_test_guard import check_local_tests

    monkeypatch.delenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN", raising=False)
    with pytest.raises(BlockAction, match="run Proofs"):
        check_local_tests({"tool_name": "Bash", "tool_input": {"command": command}})


@pytest.mark.parametrize(
    "command",
    [
        "bash -c \"$(cat <<'E'\npytest -q\nE\n)\"",
        'agentihooks cron add "$(cat <<E\nrun `pytest -q` now\nE\n)"',
        "cat <<E\nit's $(pytest -q)\nE",
    ],
)
@pytest.mark.feature("local-test-guard-quoted-text")
def test_a_run_a_heredoc_really_starts_is_blocked(command: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks.context.local_test_guard import check_local_tests

    monkeypatch.delenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN", raising=False)
    with pytest.raises(BlockAction, match="run Proofs"):
        check_local_tests({"tool_name": "Bash", "tool_input": {"command": command}})


@pytest.mark.parametrize(
    "command",
    [
        "eval pytest -q",
        "eval 'cd /w && pytest -q'",
        'eval -- "python3 -m pytest"',
        "bash -c 'eval pytest'",
        "ls tests | xargs pytest",
        "git ls-files tests | xargs -r -n 2 -P 8 python3 -m pytest -q",
        "ls tests | xargs -I {} sh -c 'pytest {}'",
        "ls tests | sudo xargs --max-args 1 uv run pytest",
        "R=pytest; $R -q",
        "export R='python3 -m pytest' && ${R} tests",
        "PY=~/.venv/bin/python\n$PY -m pytest",
        'V=/w/.venv; PY="$V/bin/python"; "$PY" -m pytest',
        "M=pytest; python3 -m $M",
        'C="cd /w && pytest -q"; bash -c "$C"',
        'C=\'pytest -k "not slow"\'; eval "$C"',
        "bash -c 'R=pytest; $R -q'",
        "R=ruff; $R check .; R=pytest; $R -q",
        "echo 'pytest -q' | bash",
        "cd /w && echo pytest -q | sudo bash -s 2>&1 | tail -5",
        "printf 'cd /w\\npytest -q\\n' | sh > out.log",
        "printf '%s -q\\n' pytest | bash",
        "bash -lc \"echo 'pytest -q' | sh\"",
        "X=\"$(echo 'pytest -q' | bash)\"",
        "coverage run -m pytest -q",
        "coverage run --branch --source hooks -pm pytest",
        "uv run coverage run --module unittest discover",
        "/w/.venv/bin/coverage run tests/test_a.py",
        "python3 -m coverage run tests/test_a.py",
        "python3 -u -m coverage run tests/test_a.py",
        "echo 'pytest -q' | tee run.sh | bash",
        "python3 \\\n  -m pytest -q",
        "python3 \\\n-m pytest -q",
        "pyt\\\nest -q",
        "npm \\\n  test",
        "bash -c 'python3 \\\n  -m pytest'",
        "# a note\\\npython3 \\\n  -m pytest",
    ],
)
@pytest.mark.feature("local-test-guard-hidden-forms")
def test_a_run_behind_a_hidden_form_is_blocked(command: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks.context.local_test_guard import check_local_tests

    monkeypatch.delenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN", raising=False)
    with pytest.raises(BlockAction, match="run Proofs"):
        check_local_tests({"tool_name": "Bash", "tool_input": {"command": command}})


@pytest.mark.parametrize(
    "command",
    [
        'eval "$(agentihooks accounts env)"',
        "eval \"$(ssh-agent -s | sed 's/^echo/#echo/')\"",
        "eval 'grep -rn pytest docs'",
        "ls tests | xargs cat",
        "ls tests | xargs grep -l pytest",
        "ls -t runs \\\n  | head -1 | xargs cat",
        'cut -f1 keys | xargs -r redis-cli -u "$URL" MGET \\\n  | wc -l',
        "xargs -r -n 2 -P 8 bash -c 'fetch \"$@\"' fetch < jobs.txt",
        "git ls-files -z tests | xargs -0 -I {} git add {}",
        "V=~/dev/tcc-ecosystem/.venv/bin; $V/ruff check . && $V/python -m scripts.ci_prepush",
        'PY="$(dirname "$(readlink -f x)")/python"; "$PY" -c \'print(1)\'',
        "R=pytest; grep -rn $R docs",
        "R=pytest; R=ruff; $R check .",
        "git commit -m 'set R=pytest; run it'; $R --version",
        "# R=pytest\n$R --version",
        "R=pytest; R=$(which ruff); $R check .",
        "M='run; pytest -q'; agentihooks msg send a \"$M\"; agentihooks msg send a $M",
        "T=tests/test_a.py; git show dev:$T | head -5",
        "awk -v R=pytest '{ print $R }' notes.txt",
        "curl -fsSL https://example.com/install.sh | sh",
        "echo pytest | tee notes.txt",
        "echo 'pytest -q'; bash build.sh",
        "echo 'pytest -q' | bash build.sh",
        "echo 'grep -c pytest notes.txt' | bash",
        "printf 'echo %s\\n' pytest | bash",
        'C="echo \'a; pytest\'"; bash -c "$C"',
        "agentihooks msg send a \"try: echo 'pytest -q' | bash; eval pytest\"",
        "agentihooks msg send a \"$(cat <<'E'\nIt's red: R=pytest; $R -q | xargs pytest; echo pytest | sh \\\nE\n)\"",
        "python3 -m coverage combine --keep \\\n  a.data b.data",
        "coverage report --include 'tests/*'",
        "coverage run --source tests -m scripts.report pytest",
        "coverage run filter.py tests/test_a.py",
        "gh workflow run proofs.yml --ref b \\\n  -f proof=tests \\\n  -f tests='tests/test_a.py tests/test_b.py'",
        "git log \\\n  --grep pytest",
        "cat > notes.md <<'E'\nrun it with \\\nE\ngrep pytest notes.md",
    ],
)
@pytest.mark.feature("local-test-guard-hidden-forms")
def test_a_command_that_looks_like_a_hidden_run_passes(command: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks.context.local_test_guard import check_local_tests

    monkeypatch.delenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN", raising=False)
    check_local_tests({"tool_name": "Bash", "tool_input": {"command": command}})
