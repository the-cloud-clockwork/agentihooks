---
title: Extending
parent: Hook System
nav_order: 8
---

# Extending AgentiHooks
{: .no_toc }

AgentiHooks supports Claude Code and Codex. Shared hook handlers use target capabilities; native settings and installation behavior belong in each harness adapter. This page covers the main extension points: adding a new MCP tool category, adding a new hook handler, and adding custom skills/agents/commands/rules via the bundle system.

## Table of contents
{: .no_toc .text-delta }

1. TOC
{:toc}

---

## Adding a new MCP tool category

### 1. Create the module

Create `hooks/mcp/tools/<category>.py` with module-level async tools and a `TOOLS` tuple:

```python
import json
from typing import Any

from mcp.types import ToolAnnotations


async def my_new_tool(param1: str, param2: int = 0) -> str:
    """Return the supplied values as JSON."""
    return json.dumps({"success": True, "result": [param1, param2]})


TOOLS = (my_new_tool,)


def register(server: Any) -> None:
    for function in TOOLS:
        server.tool(function, output_schema=None, tags=None,
                    annotations=ToolAnnotations(read_only_hint=True), meta=None)
```

Tools return JSON strings. Parameter annotations define their input schemas and docstrings describe them to clients. Blocking work runs through `anyio.to_thread.run_sync`; keep it off the event loop. Registration preserves each tool's tags and metadata and marks readers with a read-only hint.

### 2. Register the category

Add the category to `CATEGORY_MODULES` in `hooks/mcp/tools/__init__.py`:

```python
CATEGORY_MODULES = {
    "mytools": "hooks.mcp.tools.mytools",
}
```

The key is used in `MCP_CATEGORIES`. The value is the Python module path. Keep the existing entries when adding yours.

### 3. Add an integration (optional)

For external services, add a client under `hooks/integrations/`:

```python
# hooks/integrations/myservice.py

import os

class MyServiceClient:
    def __init__(self):
        self.token = os.environ.get("MYSERVICE_TOKEN", "")
        if not self.token:
            raise ValueError("MYSERVICE_TOKEN is required")

    def do_thing(self, param: str) -> dict:
        return {"result": "..."}
```

### 4. Add documentation

Add a row to the [categories](reference/mcp-server.md#categories) of `docs/reference/mcp-server.md` and the name to its [valid values](reference/mcp-server.md#filtering-categories).

### 5. Test

Add tests in `tests/test_mcp_<category>.py`:

```python
import json

from fastmcp import Client

from hooks.mcp import build_server

async def test_my_new_tool():
    async with Client(build_server(["mytools"])) as client:
        reply = await client.call_tool("my_new_tool", {"param1": "x"})
    assert json.loads(reply.content[0].text)["success"] is True
```

---

## Adding a new hook handler

### 1. Add the handler in `hook_manager.py`

```python
def on_my_new_event(payload: dict) -> None:
    """Handle MyNewEvent."""
    session_id = payload.get("session_id", "unknown")
    log(f"MyNewEvent fired", session_id=session_id)
    # ... your logic ...
```

### 2. Register in the dispatcher

In `hook_manager.py`, add to the `HANDLERS` dict:

```python
HANDLERS = {
    "SessionStart": on_session_start,
    # ... existing handlers ...
    "MyNewEvent": on_my_new_event,
}
```

### 3. Wire in settings

Add the event to `profiles/_base/settings.base.json`:

```json
{
  "hooks": {
    "MyNewEvent": [
      {
        "hooks": [
          {"type": "command", "command": "python3 -m hooks"}
        ]
      }
    ]
  }
}
```

Re-run `agentihooks init` to apply the updated settings.

### 4. Exit code behavior

- Exit `0` (or no call to `sys.exit`) -- allow Claude Code to proceed
- Exit `2` -- block the action (Claude Code injects stdout as a warning)

Exit code `2` is only meaningful for `PreToolUse` and `UserPromptSubmit`.

---

## Adding custom assets via bundles

The 3-layer merge system lets you add custom skills, agents, commands, and rules without modifying the agentihooks repo.

### Creating, changing or importing a profile

Every profile must declare its own `otel.agent_class` in `profile.yml`, including
profiles that extend another. Agentihub packages declare it in `command.yml`:

```yaml
otel:
  agent_class: engineer
```

Use lowercase words joined by dashes, such as `tax-runner`. A manifest with
`kind: overlay` declares no class. Preserve the declaration when importing a hub
package or reviewing a profile change; the hub importer carries it into the
profile it writes. Run `agentihooks profile classes CHECKOUT` before shipping.
Only this check rejects a missing class: the agent still starts and counts under
its swarm lane, else as `unclassified`.
See [Agent classes](reference/agent-classes.md) for runtime selection.

### Bundle-global assets (layer 2)

Place assets in the bundle's `.claude/` directory. These are available to all profiles:

```
my-bundle/
└── .claude/
    ├── skills/
    │   └── my-skill/
    │       └── SKILL.md
    ├── agents/
    │   └── my-agent.md
    ├── commands/
    │   └── my-command/
    │       └── COMMAND.md
    └── rules/
        └── my-rules.md
```

### Profile-specific assets (layer 3)

Place assets in the profile's `.claude/` directory. These are only available when that profile is active:

```
my-bundle/
└── profiles/
    └── coding/
        └── .claude/
            ├── skills/
            │   └── coding-skill/
            │       └── SKILL.md
            └── rules/
                └── coding-rules.md
```

After adding assets, run `agentihooks init` to re-symlink.

---

## Architecture reference

The `register()` pattern keeps each category self-contained. `CATEGORY_MODULES` in `hooks/mcp/tools/__init__.py` maps string keys to module paths, and `build_server()` in `hooks/mcp/__init__.py` imports and calls `register()` for each active category at startup.

Hook handlers follow the same pattern: `hook_manager.py` dispatches by `hook_event_name` string, and each handler is a standalone function.

```mermaid
flowchart LR
    subgraph "MCP extension"
        R[CATEGORY_MODULES] -->|import| M[mytools.py]
        M -->|calls| I[integrations/myservice.py]
    end

    subgraph "Hook extension"
        HM[hook_manager.py] -->|dispatch| H[on_my_new_event]
    end
```
