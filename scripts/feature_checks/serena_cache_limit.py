"""Live check that the installed Serena router clears an oversized symbol cache before its server starts and keeps a
small one. The router's packages load in a child on the interpreter the router runs on."""

import asyncio
import subprocess
import sys
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts import tool_deps

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
OVERSIZED, SMALL = 700 * 2**20, 3 * 2**20
CACHE = ".serena/cache/python/document_symbols.pkl"
RECORD = (
    "import sys; from pathlib import Path; "
    "project = Path(sys.argv[sys.argv.index('--project') + 1]); "
    f"(project / 'kept').write_text(str((project / {CACHE!r}).exists()))"
)


async def kept(root: Path, size: int) -> bool:
    """Whether a stand in server finds a cache of `size` bytes in its checkout when the router starts it."""
    from hooks.serena_router.pool import BackendConfig, BackendError, Pool

    cache = root / CACHE
    cache.parent.mkdir(parents=True)
    with cache.open("wb") as handle:
        handle.truncate(size)
    pool = Pool(BackendConfig(command=(sys.executable, "-c", RECORD), start_timeout=SECONDS / 4))
    with suppress(BackendError):
        await pool.get(root)
    return (root / "kept").read_text() == "True"


async def limited() -> bool:
    with TemporaryDirectory() as oversized, TemporaryDirectory() as small:
        return not await kept(Path(oversized), OVERSIZED) and await kept(Path(small), SMALL)


def clears() -> bool:
    command = [str(tool_deps.command_python() or sys.executable), "-m", "scripts.feature_checks.serena_cache_limit"]
    try:
        child = subprocess.run(command, cwd=ROOT, capture_output=True, timeout=SECONDS, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return child.returncode == 0


if __name__ == "__main__":
    raise SystemExit(not asyncio.run(limited()))
