# Shared workspace Python resync, 29 December 2026

Task t1.11 of the plan of 19 October 2026, run on the operator's workstation. All times are UTC. The shared Python is `~/dev/tcc-ecosystem/.venv/bin/python`, which also runs the hooks.

Commit [d6204bd9fb](https://github.com/the-cloud-clockwork/agentihooks/commit/d6204bd9fb6b95e5bae6b878314589a93999cd4b) was in the primary checkout before the install. Until then the venv guard refused the install below, a rule of 24 December. Its tests were red in [run 52470853820](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/52470853820) (4 failed, 80 passed) and green in [run 52471519203](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/52471519203) (138 passed); the type proof was green in [run 52471523256](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/52471523256).

## The install, 07:23:55 to 07:24:05

```text
$ uv pip install --python ~/dev/tcc-ecosystem/.venv/bin/python -e ~/dev/tcc-ecosystem/agentihooks
Resolved 101 packages in 4.24s
Uninstalled 18 packages in 113ms
Installed 22 packages in 24ms
 - fastmcp==3.2.4
 + fastmcp==4.2.12
 - mcp==1.30.0
 + mcp==2.4.1
 (the other packages are listed under Side effects)
```

## The three commands

### 1. The versions

```text
$ ~/dev/tcc-ecosystem/.venv/bin/python -c "import mcp, fastmcp; print(mcp.__version__, fastmcp.__version__)"
AttributeError: module 'mcp' has no attribute '__version__'
exit 1
```

The literal command cannot pass, because MCP SDK 2 publishes no version attribute. The front door ruled on 29 December 2026 (task comment `c-209243107f`) that the proof is the version in each package's data with both imports working, shown beside the literal command and its failure:

```text
$ ~/dev/tcc-ecosystem/.venv/bin/python -c 'import mcp, fastmcp; from importlib.metadata import version as v; print("mcp", v("mcp"), "fastmcp", v("fastmcp"), "fastmcp.__version__", fastmcp.__version__)'
mcp 2.4.1 fastmcp 4.2.12 fastmcp.__version__ 4.2.12
exit 0
```

The versions read the same after the initializer had run.

### 2. The initializer, 07:26:00 to 07:27:28

`agentihooks init` ended with exit 0 for the operator's saved profile. It ran as the fleet's own sweep runs it, without the config folder variables of the agent session, so that it wrote to the operator's homes. It printed a warning for ten profiles whose disclosure setting is a list, and one failed git maintenance of a scratch folder that is not a repository.

### 3. The connection list, 07:27:54

```text
$ claude mcp list
agentihooks: http://localhost:8642/mcp (HTTP) - ✔ Connected
exit 0
```

Only the agentihooks line is kept here. A first list at 07:25:30 showed the same line; the server then restarted from 07:25:43 to 07:25:49, so the list was run again after the initializer. A tool call through the server answered after that.

## Each sentence of the plan

| Sentence | Where it was seen |
|---|---|
| The version command prints 2.x and 4.x | Command 1: 2.4.1 and 4.2.12 from package data, by the front door ruling; the literal command fails |
| `agentihooks init` re-run | Command 2 |
| `claude mcp list` shows agentihooks connected | Command 3 |
| After t1.10 merges | The pins `mcp>=2.4.1,<3` and `fastmcp>=4.2.11,<5` are on dev; the front door lifted the wait on the rest of t1.10 (task comment `c-87e86f9003`) |
| The editable install into the shared Python | The install above, word for word |
| agenticore and agentibridge stop importing by design | Importing `agenticore.server` and `agentibridge.server` ends in `ModuleNotFoundError: No module named 'mcp.server.fastmcp'` |
| No other editable repo imports `mcp.server.fastmcp` | A search of the tracked Python files finds none in agentibrain-kernel, in agentihooks and in the three private repositories with an editable install there. `agentibrain` and the two private libraries that can be imported do so on the new versions, one of them a FastMCP server |

Not read: the sources of three more private editables. The folders they point to do not exist on the workstation, so they imported nothing before the install either.

## Open finding

The install broke a declared cap: `oci-cli` 3.95.0 in the shared Python wants `certifi<2026`, and FastMCP 4 needs `certifi>=2026.10.19`. `uv pip check` names the conflict, and no version of `certifi` serves both. `oci --version` there still answers; no other `oci` command was tried. The `oci` on the command path has an environment of its own and is not touched.

## Side effects

- The conflict of `cfn-lint` with `pyyaml` was there before.
- Moved: aiofile 3.14.0, anthropic 0.125.0, caio 1.0.1, certifi 2026.11.20, joserfc 1.8.0, openapi-pydantic 0.6.0, the OpenTelemetry packages 1.46.2 and 0.67b2, py-key-value-aio 0.5.0, uncalled-for 0.8.0. New: fastmcp-slim 4.2.12, mcp-types 2.4.1 and two OpenTelemetry exporter packages.
- The MCP servers still run from the environment of the installed `agentihooks` command.
- A later install of agenticore or agentibridge into this Python could move `mcp` back below 2, because both pin it there.
