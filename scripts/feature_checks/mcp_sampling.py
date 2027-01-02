import asyncio
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts import tool_deps

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
IMPORTS = """
import importlib
import pkgutil
import sys

class WithoutKit:
    def find_spec(self, name: str, path: object = None, target: object = None) -> None:
        if name.split(".")[0] in ("mcp", "fastmcp"):
            raise ModuleNotFoundError(name)

sys.meta_path.insert(0, WithoutKit())
import hooks

for module in pkgutil.walk_packages(hooks.__path__, "hooks."):
    if not module.name.endswith("__main__") and not module.name.startswith("hooks.serena_router."):
        importlib.import_module(module.name)
import hooks.serena_router.binding
import scripts.swarm_v2.worker.start
import scripts.swarm_v2.worker_home
"""


async def _disabled() -> bool:
    from fastmcp import Client

    from hooks.mcp import build_server
    from scripts.mcp_serving import sampler

    if not isinstance(sampler.configured({}), sampler.NoSampler):
        return False
    settings = {name: "" for name in os.environ if name.startswith((sampler.PREFIX, "AGENTIHOOKS_SAMPLING_"))}
    with patch.dict(os.environ, settings):
        async with Client(build_server(["disclosure"])) as client:
            templates = {found.uri_template for found in await client.list_resource_templates()}
            return "doctrine://brief{?q}" not in templates


def probe() -> bool:
    done = subprocess.run([sys.executable, "-c", IMPORTS], cwd=ROOT, capture_output=True, timeout=SECONDS)
    return done.returncode == 0 and asyncio.run(_disabled())


def read() -> bool:
    with TemporaryDirectory() as folder:
        done = subprocess.run(
            [str(tool_deps.command_python() or sys.executable), "-m", "scripts.feature_checks.mcp_sampling"],
            cwd=ROOT,
            env={"HOME": folder, "AGENTIHOOKS_HOME": folder, "PATH": os.defpath},
            capture_output=True,
            timeout=SECONDS,
        )
    return done.returncode == 0


if __name__ == "__main__":
    sys.exit(0 if probe() else 1)
