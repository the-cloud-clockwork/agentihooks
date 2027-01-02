"""Live checks over the dependency list of the loaded bundle: its checks end inside the loader's limit, and its gws
install leaves a machine alone whose image carries gws."""

import ast
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from scripts.deps_preflight import Dep

CLIENT_CALLS = {"run", "call", "check_call", "check_output", "Popen", "urlopen"}
IMAGE_GWS = "/usr/local/libexec/gws"
DOWNLOADS = 9
MACHINE = f"""
import pathlib, platform, sys, urllib.request
is_file = pathlib.Path.is_file
pathlib.Path.is_file = lambda path: sys.argv[1] == "image" if str(path) == "{IMAGE_GWS}" else is_file(path)
platform.system, platform.machine = lambda: "Linux", lambda: "x86_64"
def download(*asked, **options):
    raise SystemExit({DOWNLOADS})
urllib.request.urlopen = download
"""


def _declared() -> "list[Dep]":
    from hooks.context import profile_chain
    from scripts import deps_preflight

    chain = cast(Any, profile_chain)
    bundle = cast(Path | None, chain.bundle_path(chain.read_state(), os.environ))
    manifest = cast(Path, chain.layer_root(bundle)) / "deps.json" if bundle else None
    return deps_preflight.declared([manifest]) if manifest and manifest.is_file() else []


def _limits(code: str) -> list[Any]:
    """The time limit each client call of a script names, None for one that names no plain number."""
    calls = [node for node in ast.walk(ast.parse(code)) if isinstance(node, ast.Call)]
    clients = [call for call in calls if getattr(call.func, "attr", getattr(call.func, "id", "")) in CLIENT_CALLS]
    named = [next((word.value for word in call.keywords if word.arg == "timeout"), None) for call in clients]
    return [limit.value if isinstance(limit, ast.Constant) else None for limit in named]


def bounded() -> bool:
    """Whether the bundle's Python checks call a client and each call ends before the loader gives the check up."""
    from scripts import deps_preflight

    scripts = [dep.check[2] for dep in _declared() if dep.check[:2] == ("python3", "-c")]
    limits = [limit for script in scripts for limit in _limits(script)]
    return bool(limits) and all(
        isinstance(limit, int | float) and limit < deps_preflight.CHECK_TIMEOUT_SECONDS for limit in limits
    )


def _installed(script: str, place: str) -> tuple[int, str, bool]:
    """The exit code and last words of the gws install on a machine whose gws is too old, and whether it wrote to the
    home. The download it asks for ends it."""
    with TemporaryDirectory() as folder:
        home, programs = Path(folder, "home"), Path(folder, "programs")
        home.mkdir()
        programs.mkdir()
        older = programs / "gws"
        older.write_text("#!/bin/sh\necho gws 0.0.1\n")
        older.chmod(0o755)
        done = subprocess.run(
            (sys.executable, "-c", MACHINE + script, place),
            env={"HOME": str(home), "PATH": str(programs)},
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        return done.returncode, done.stderr.strip(), any(home.iterdir())


def gws_kept() -> bool:
    """Whether the install stops in one line that names the image where the image carries gws, with nothing written, and
    goes on to its download where it does not."""
    script = next((dep.install[2] for dep in _declared() if dep.id == "gws" and len(dep.install) == 3), "")
    if not script:
        return False
    code, said, wrote = _installed(script, "image")
    return (
        code == 1
        and "image" in said
        and len(said.splitlines()) == 1
        and not wrote
        and _installed(script, "plain") == (DOWNLOADS, "", False)
    )
