"""The swarm keeps its keys in NATS records alone, so nothing here loads the Redis client or its fake, or installs them."""

import ast
import re
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[1]
CLIENTS = ("redis", "fakeredis")
PLANTS_IMPORTS = {ROOT / "tests" / name for name in (Path(__file__).name, "test_hive_members_without_redis_check.py")}
IN_A_SCRIPT = re.compile(rf"(?m)(?:^|[;\n]|-c\s*['\"]?)\s*(?:import|from)\s+(?:{'|'.join(CLIENTS)})\b")
MAY_LOAD = re.compile(
    r"(?:import|from)(?:[\w\s.,\\()'\"]|#[^\n]*\n)*?(?:(?<![\w.])|(?<=\\[ntrfv])|(?<=\\x\w\w))"
    + rf"(?:{'|'.join(CLIENTS)})(?!\w)"
)
PINNED = re.compile(rf"(?mi)^\W*(?:{'|'.join(CLIENTS)})(?:\[[\w,]+\])?\s*(?:[=<>~!]=|[<>]|\\?$|[\"'],?$)")
INSTALLS = ("pyproject.toml", "*requirements*.lock", "*requirements*.txt", "*constraints*.txt", "uv.lock")


def _named(node: ast.AST) -> list[str]:
    """The modules a node loads, by a statement or by a call such as import_module."""
    if isinstance(node, ast.Import):
        return [name.name for name in node.names]
    if isinstance(node, ast.ImportFrom):
        return [] if node.level else [node.module or ""]
    if isinstance(node, ast.Call):
        called = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
        return [str(arg.value) for arg in node.args[:1] if "import" in called and isinstance(arg, ast.Constant)]
    return []


def loads_a_client(source: str) -> bool:
    """Whether a file loads a client itself or holds a script that does."""
    if not any(client in source for client in CLIENTS) or not MAY_LOAD.search(source):
        return False
    for node in ast.walk(ast.parse(source)):
        if any(name.partition(".")[0] in CLIENTS for name in _named(node)):
            return True
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and IN_A_SCRIPT.search(node.value):
            return True
    return False


def _files(*patterns: str) -> list[Path]:
    found = subprocess.run(["git", "ls-files", "-z", *patterns], cwd=ROOT, capture_output=True, text=True, check=True)
    return [ROOT / name for name in found.stdout.split("\0") if name and (ROOT / name).is_file()]


@pytest.mark.feature("no-redis-client")
def test_no_python_file_of_the_repository_loads_the_redis_client_or_its_fake() -> None:
    files = [path for path in _files("*.py") if path not in PLANTS_IMPORTS]
    assert ROOT / "scripts/inbox/record_client.py" in files
    loading = [str(path.relative_to(ROOT)) for path in files if loads_a_client(path.read_text(encoding="utf-8"))]
    assert loading == []


@pytest.mark.feature("no-redis-client")
def test_no_shell_script_or_workflow_runs_python_that_loads_the_redis_client() -> None:
    files = _files("*.sh", "*.yml", "*.yaml")
    assert ROOT / "scripts/packaging/hive-join-smoke.sh" in files
    assert [str(path.relative_to(ROOT)) for path in files if IN_A_SCRIPT.search(path.read_text(encoding="utf-8"))] == []


@pytest.mark.feature("no-redis-client")
def test_no_dependency_and_no_lock_names_the_redis_client() -> None:
    files = _files(*INSTALLS)
    assert {ROOT / "pyproject.toml", ROOT / "docker/swarm/requirements.lock"} <= {*files}
    assert [str(path.relative_to(ROOT)) for path in files if PINNED.search(path.read_text(encoding="utf-8"))] == []


@pytest.mark.feature("no-redis-client")
@pytest.mark.parametrize(
    "source",
    [
        "def test_one():\n    import fakeredis\n",
        "from redis import Redis\n",
        "from redis.exceptions import ConnectionError\n",
        "from fakeredis.aioredis import FakeRedis\n",
        "import importlib\nimportlib.import_module('redis.asyncio')\n",
        "SCRIPT = 'import sys; import redis'\n",
        "def script(name):\n    return f'import fakeredis\\nprint({name})'\n",
        "if TYPE_CHECKING:\n    from redis import Redis\n",
        "import json as text, \\\n    redis\n",
        "import importlib\nimportlib.import_module(\n    # the 'client', by name\n    'redis'\n)\n",
        "__import__(name='x') or __import__('fakeredis')\n",
        "SCRIPT = 'import ' 'redis'\n",
        "SCRIPT = 'pass\\nimport\\tredis'\n",
        "SCRIPT = 'import\\x20redis'\n",
    ],
)
def test_a_planted_import_is_found(source: str) -> None:
    assert loads_a_client(source)


@pytest.mark.feature("no-redis-client")
@pytest.mark.parametrize(
    "source",
    ["from scripts.events import redis_state\n", "from hooks import _redis\n", "TEXT = 'keys that come from redis'\n"],
)
def test_a_name_that_only_holds_the_word_is_left_alone(source: str) -> None:
    assert not loads_a_client(source)


@pytest.mark.feature("no-redis-client")
@pytest.mark.parametrize("line", ['    "redis>=5.0.0",', "redis==8.1.0 \\", '    "fakeredis[lua]>=2.0",', "redis"])
def test_a_planted_pin_is_found(line: str) -> None:
    assert PINNED.search(f"[project]\n{line}\n")
