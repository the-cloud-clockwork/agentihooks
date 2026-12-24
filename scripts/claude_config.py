import os
from collections.abc import Mapping
from pathlib import Path

SELECTORS = ("CLAUDE_CONFIG_DIR", "CLAUDE_SECURESTORAGE_CONFIG_DIR")
ROUTE_FOLDER = "claude-ai"
MASTER_FOLDER = "master-login"
TOKEN_FOLDER = "master-token"
NATIVE_FOLDER = "native-default-"


def claude_home(environ: Mapping[str, str] | None = None) -> Path:
    env = os.environ if environ is None else environ
    if env.get("CLAUDE_CONFIG_DIR"):
        return Path(env["CLAUDE_CONFIG_DIR"]).expanduser()
    if env.get("CLAUDE_CODE_HOME_DIR"):
        return Path(env["CLAUDE_CODE_HOME_DIR"]).expanduser() / ".claude"
    if env.get("AGENTIHOOKS_CLAUDE_HOME"):
        return Path(env["AGENTIHOOKS_CLAUDE_HOME"]).expanduser()
    return Path.home() / ".claude"


def claude_json(environ: Mapping[str, str] | None = None) -> Path:
    env = os.environ if environ is None else environ
    if env.get("CLAUDE_CONFIG_DIR"):
        return claude_home(env) / ".claude.json"
    home = env.get("HOME") if environ is not None else None
    return Path(env.get("CLAUDE_CODE_HOME_DIR") or home or Path.home()).expanduser() / ".claude.json"


def _login_folder(value: str) -> bool:
    from hooks import config

    try:
        parts = Path(value).expanduser().resolve().relative_to(Path(config.AGENTIHOOKS_HOME).resolve()).parts
    except ValueError:
        return False
    if parts[:2] == ("profiles", ".homes"):
        return "".join(parts[2:3]).startswith(NATIVE_FOLDER)
    return bool(parts) and (parts[0] == ROUTE_FOLDER or parts[0].startswith((MASTER_FOLDER, TOKEN_FOLDER)))


def outside_login(environ: Mapping[str, str]) -> dict[str, str]:
    """``environ`` without a config folder that belongs to a stored login: such a folder carries a login, never the
    instructions of the next session."""
    return {key: value for key, value in environ.items() if key not in SELECTORS or not _login_folder(value)}
