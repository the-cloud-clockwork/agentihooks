import os
import shlex
import shutil
from collections.abc import Mapping
from pathlib import Path

SYSTEM_FOLDERS = ("/usr/local/sbin", "/usr/local/bin", "/usr/sbin", "/usr/bin", "/sbin", "/bin")
SERVICE_PROGRAMS = (
    "ssh",
    "herdr",
    "git",
    "gh",
    "node",
    "npm",
    "npx",
    "uv",
    "uvx",
    "claude",
    "codex",
    "copilot",
    "gws",
    "kubectl",
    "docker",
    "playwright-mcp",
    "google-chrome",
)


def executable_path(environ: Mapping[str, str] | None = None) -> str:
    from profiles.environment import clean_environment

    source = clean_environment(os.environ if environ is None else environ)
    paths = source.get("PATH", os.defpath).split(os.pathsep)
    paths.extend((str(Path.home() / ".local/bin"), str(Path.home() / ".cargo/bin"), "/usr/local/bin"))
    paths.extend(os.defpath.split(os.pathsep))
    node = shutil.which("node", path=os.pathsep.join(paths))
    if node:
        paths.append(str(Path(node).resolve().parent))
    return os.pathsep.join(dict.fromkeys(paths))


def _lasting(folder: str) -> bool:
    """Whether a service may name the folder: absolute, not below /mnt and not below a rendered profile home."""
    from scripts.profiles.homes import HOMES

    parts = Path(folder).parts
    return parts[:1] == ("/",) and parts[:2] != ("/", "mnt") and HOMES not in parts


def service_path(binary: str) -> str:
    """The PATH of a service of this machine: the folder of its binary, the operator's tool folders and the system's,
    then the real folder of each node and each folder of the caller's PATH where alone a needed program is found."""
    own = (str(Path(binary).parent), str(Path.home() / ".local/bin"), str(Path.home() / ".cargo/bin"))
    folders = [folder for folder in own if folder not in SYSTEM_FOLDERS and _lasting(folder)]
    folders.extend(SYSTEM_FOLDERS)
    offered = [folder for folder in os.environ.get("PATH", "").split(os.pathsep) if _lasting(folder)]
    nodes = [shutil.which("node", path=folder) for folder in folders + offered]
    real = [str(Path(node).resolve().parent) for node in nodes if node]
    folders.extend(folder for folder in real if _lasting(folder))
    for program in SERVICE_PROGRAMS:
        found = shutil.which(program, path=os.pathsep.join(folders + offered))
        if found:
            folders.append(str(Path(found).parent))
    return os.pathsep.join(dict.fromkeys(folders))


def environment() -> dict[str, str]:
    from profiles.environment import clean_environment

    result = clean_environment(os.environ)
    result["PATH"] = executable_path(result)
    return result


def install_environment() -> dict[str, str]:
    result = environment()
    gh = shutil.which("gh", path=result["PATH"])
    if gh:
        count = int(result.get("GIT_CONFIG_COUNT", "0"))
        result[f"GIT_CONFIG_KEY_{count}"] = "credential.https://github.com.helper"
        result[f"GIT_CONFIG_VALUE_{count}"] = f"!{shlex.quote(gh)} auth git-credential"
        result["GIT_CONFIG_COUNT"] = str(count + 1)
    result.setdefault("GIT_TERMINAL_PROMPT", "0")
    return result
