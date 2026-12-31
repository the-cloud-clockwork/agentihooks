import os
import shlex
import shutil
from collections.abc import Mapping
from pathlib import Path


def executable_path(environ: Mapping[str, str] | None = None) -> str:
    from agentihooks_environment import clean_environment

    source = clean_environment(os.environ if environ is None else environ)
    paths = source.get("PATH", os.defpath).split(os.pathsep)
    paths.extend((str(Path.home() / ".local/bin"), str(Path.home() / ".cargo/bin"), "/usr/local/bin"))
    paths.extend(os.defpath.split(os.pathsep))
    node = shutil.which("node", path=os.pathsep.join(paths))
    if node:
        paths.append(str(Path(node).resolve().parent))
    return os.pathsep.join(dict.fromkeys(paths))


def environment() -> dict[str, str]:
    from agentihooks_environment import clean_environment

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
