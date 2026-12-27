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

    path, home = Path(value).expanduser().absolute(), Path(config.AGENTIHOOKS_HOME).absolute()
    for found, base in ((path, home), (path.resolve(), home.resolve())):
        if not found.is_relative_to(base):
            continue
        parts = found.relative_to(base).parts
        if parts[:2] == ("profiles", ".homes"):
            return "".join(parts[2:3]).startswith(NATIVE_FOLDER)
        return bool(parts) and (parts[0] == ROUTE_FOLDER or parts[0].startswith((MASTER_FOLDER, TOKEN_FOLDER)))
    return False


def outside_login(environ: Mapping[str, str]) -> dict[str, str]:
    """``environ`` without a config folder that belongs to a stored login: such a folder carries a login, never the
    instructions of the next session."""
    return {key: value for key, value in environ.items() if key not in SELECTORS or not _login_folder(value)}


def login_slot(environ: Mapping[str, str]) -> int:
    """The stored login slot a session of the claude ai route runs on, read from its two folders; 0 for any other
    session, also one that sits in the folder of a stored login itself."""
    from hooks import config

    home = Path(config.AGENTIHOOKS_HOME).absolute()
    first: list[str] = []
    for name in ("CLAUDE_CONFIG_DIR", "CLAUDE_SECURESTORAGE_CONFIG_DIR"):
        folder = Path(environ.get(name, "")).expanduser().absolute()
        first.append(folder.relative_to(home).parts[0] if folder != home and folder.is_relative_to(home) else "")
    number = first[1].removeprefix(MASTER_FOLDER).removeprefix("-")
    if first[0] != ROUTE_FOLDER or not first[1].startswith(MASTER_FOLDER):
        return 0
    return 1 if not number else int(number) if number.isdecimal() else 0
