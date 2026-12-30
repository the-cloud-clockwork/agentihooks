# Contributing to agentihooks

Only maintainers and contributors added to this repository can open pull requests. Everyone else is welcome to report bugs and suggest features in an issue. The code is MIT licensed, so you may fork it for your own use.

## Getting Started

1. Clone the repo
2. Create a branch from `dev`
3. Install dependencies: `pip install mcp[cli] PyJWT requests httpx psycopg2-binary`
4. Make your changes
5. Run syntax checks: `python -c "import py_compile; py_compile.compile('your_file.py', doraise=True)"`
6. Push your branch and open a pull request into `dev`

## What to Contribute

- **New MCP tool categories** -- add a module to `hooks/mcp/tools/`, register it in `CATEGORY_MODULES`
- **New integrations** -- add a client to `hooks/integrations/`
- **New hook handlers** -- extend `hooks/hook_manager.py`
- **Bug fixes** -- always welcome
- **Documentation** -- improvements to README, docstrings, or inline comments

## Adding a New MCP Tool Category

1. Create `hooks/mcp/tools/yourcat.py` with module-level async tools, a `TOOLS` tuple and a `register(mcp)` function
2. Add the entry to `hooks/mcp/tools/__init__.py`
3. Test with: `MCP_PORT=8700 MCP_CATEGORIES=yourcat python -m hooks.mcp`, which serves `http://localhost:8700/mcp`

## Code Style

- Use type hints on all new or changed function signatures
- Use lazy imports inside tool bodies to keep MCP startup fast; offload blocking work through `anyio.to_thread.run_sync`
- Follow the existing JSON response pattern: `{"success": True/False, ...}`
- Log errors with `from hooks.common import log`

## Testing `scripts/install.py` — read before writing a harness

`install.py` writes to the developer's real machine. Several module-level
constants are bound to real paths **at import time**, so setting an environment
variable after import does nothing — the constant is already pinned. The only
override that works is attribute-patching the already-imported module.

The full list, all of which a harness must redirect before calling
`install_global`, `_install_global_inner`, `cmd_init_unified`, or
`uninstall_global`:

| Attribute | Real target |
|---|---|
| `CLAUDE_HOME` | `~/.claude` |
| `AGENTIHOOKS_STATE_DIR` | `~/.agentihooks` |
| `STATE_JSON` | `~/.agentihooks/state.json` |
| `_CLAUDE_JSON` | `~/.claude.json` |
| `_BASHRC` | `~/.bashrc` |
| `BASE_SETTINGS` | repo `profiles/_base/settings.base.json` |
| `PROFILES_DIR` | repo `profiles/` (needed for synthetic profiles) |
| `AGENTIHOOKS_ROOT` | the repo itself — used as `cwd` for `uv tool install/uninstall` |

`AGENTIHOOKS_ROOT` is the sharp one: **every** `init` shells a real
`uv tool install --editable --force .[nats]` gated only by it, and `uninstall_global`
shells a real `uv tool uninstall`. Neither is gated by `CLAUDE_HOME`, so a
harness that redirects only the CLAUDE paths still uninstalls the developer's
CLI for real.

Some call sites cannot be neutralised by attribute-patching at all —
`_migrate_profile_rename` builds `Path.home() / ".claude.json"` as a raw literal
inside the function body, and `cmd_init_unified` calls it unconditionally. Patch
`pathlib.Path.home` itself to cover those.

The suite-wide autouse fixture in `tests/conftest.py` already does all of this and
asserts nothing still resolves under the real home. Use it; don't hand-roll
per-file isolation — that is exactly how the gap reopened twice.

## Swarm task owners in tests

Use the [admission seat helper](docs/reference/test-seat-helper.md) when a test
needs an agent before exercising waits, pull request confirmation or another
feature. The guide covers fixture imports, direct calls, launch options and
the execution state supplied without starting the swarm or spawning a session.

## Environment variables in tests

Tests run in parallel xdist workers, and each worker keeps one process
environment for every test it runs. The shared setup in `tests/conftest.py`
copies the environment before each test and puts back every variable that
differs after it, also one the code under test wrote. A variable that a class,
module or session fixture leaves behind still changes every later test on that
worker.

Set and remove variables through `monkeypatch.setenv` and
`monkeypatch.delenv`. A fixture that also restores the whole environment wraps
its body in an empty `patch.dict(os.environ)` and still sets its values through
`monkeypatch` inside it. An excerpt, imports left out:

```python
@pytest.fixture
def tls_ledger(cert, monkeypatch):
    with patch.dict(os.environ):
        monkeypatch.setenv("LEDGER_CA_PEM", Path(cert[0]).read_text())
        yield
```

Never pass values to `patch.dict(os.environ, {...})` in a fixture whose tests
call `monkeypatch` on the same variable. The fixture's `patch.dict` exits
first and restores the environment, then the test's `monkeypatch` undo runs
and writes back the value it saw, which is the fixture's. The variable stays
set until the shared setup puts the environment back, or, from a fixture of a
wider scope, for the rest of the worker.

Example: the TLS ledger fixture once set `LEDGER_CA_PEM` that way, and a hive
join test removed it with `monkeypatch.delenv`. The certificate leaked, so later
hive refresh tests on the worker got a TLS context from the hive client, and
their fake `urlopen(request, timeout)` failed with
`unexpected keyword argument 'context'`. A test that fails only when it shares
a shard with other tests, with an error that reads an environment variable its
own body never sets, points at such a leak: run it after the suspected test in
one pytest process in CI to prove the order.

## Pull Request Process

1. Keep PRs focused -- one feature or fix per PR
2. Update the README if you add a new category or change the profile system
3. Add a changelog fragment named from your branch, `changelog.d/<branch>.md` (see `changelog.d/README.md`)
4. Ensure all Python files pass syntax checking

## Commit Messages

Use clear, descriptive commit messages:

```
Add Slack integration MCP tools

New hooks/mcp/tools/slack.py with 3 async tools: slack_send_message,
slack_list_channels, slack_upload_file. Registered in
CATEGORY_MODULES.
```

## Code of Conduct

This project follows the [Contributor Covenant](CODE_OF_CONDUCT.md). Please be respectful and constructive.

## Questions?

Open a [GitHub Discussion](https://github.com/The-Cloud-Clockwork/agentihooks/discussions) or file an issue.
