"""Entry point: python -m hooks.mcp"""

import json
import os
import sys
from pathlib import Path

from hooks.mcp import serve


def caller_headers() -> dict[str, str]:
    from hooks.mcp._session import CALLER_VARIABLES, SESSION_VARIABLES, header
    from scripts import local_secret, mcp_daemon

    result = {"x-agentihooks-target": os.environ.get("AGENTIHOOKS_TARGET", "claude")}
    result.update({header(name): os.environ[name] for name in CALLER_VARIABLES if os.environ.get(name)})
    result[header("PWD")] = os.environ.get("AGENTIHOOKS_CALLER_CWD") or str(Path.cwd())
    result["x-agentihooks-helper-pwd"] = str(Path.cwd())
    if agent := os.environ.get("AGENTIHOOKS_AGENT_NAME"):
        result["x-agentihooks-agent"] = agent
    if session := next((os.environ[name] for name in SESSION_VARIABLES if os.environ.get(name)), ""):
        result["x-agentihooks-session"] = session
    result.update(local_secret.carried(mcp_daemon.configured_port()))
    return result


if __name__ == "__main__":
    if sys.argv[1:] == ["--headers"]:
        print(json.dumps(caller_headers()))
    else:
        serve()
