import ast
import importlib
import inspect
import re
from collections.abc import Iterator
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

MOVED = (
    "scripts.swarm.metrics",
    "scripts.swarm.metrics_fleet",
    "scripts.swarm.fencing",
    "scripts.swarm.lease",
    "scripts.swarm.execution",
    "scripts.swarm_v2.authority",
    "scripts.swarm_v2.controller",
    "scripts.swarm_v2.runtime.operations",
    "scripts.swarm.name_state",
    "scripts.swarm.naming",
    "scripts.inbox.store",
)
ROOT = Path(__file__).resolve().parents[2]
HOOKS_ON_REDIS = {
    "hooks/_redis.py": "the client the swarm's shared_client takes at REDIS_URL while the records are off",
}
OFF_REDIS = ("hooks", "scripts/host_guard", "scripts/instruction_register")
CLIENT = re.compile(r"hooks\._redis|\bimport _redis\b|get_redis|import_module\(.redis\b")


def _imported(module):
    yield from _names(inspect.getsource(importlib.import_module(module)))


def _names(source: str) -> Iterator[str]:
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            yield node.module


@pytest.mark.parametrize("module", MOVED)
def test_a_module_on_the_storage_protocol_imports_no_redis_client(module):
    assert [name for name in _imported(module) if name.split(".")[0] == "redis"] == []


@pytest.mark.feature("hook-state-without-redis")
def test_only_the_named_hook_files_import_the_redis_client() -> None:
    found = {
        str(path.relative_to(ROOT))
        for path in (ROOT / "hooks").rglob("*.py")
        if any(name.split(".")[0] == "redis" for name in _names(path.read_text(encoding="utf-8")))
    }
    assert found == {*HOOKS_ON_REDIS}


@pytest.mark.feature("hook-state-without-redis")
@pytest.mark.parametrize("folder", OFF_REDIS)
def test_no_hook_and_no_register_or_host_guard_module_takes_a_redis_client(folder: str) -> None:
    found: set[str] = set()
    for path in (ROOT / folder).rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        if CLIENT.search(source) or any(name.split(".")[0] == "redis" for name in _names(source)):
            found.add(str(path.relative_to(ROOT)))
    assert found == {name for name in HOOKS_ON_REDIS if name.startswith(f"{folder}/")}


def _client_names(module):
    tree = ast.parse(inspect.getsource(importlib.import_module(module)))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (
                alias.name
                for alias in node.names
                if alias.name.split(".")[0] == "redis" or alias.name == "hooks._redis"
            )
        elif isinstance(node, ast.ImportFrom) and node.module:
            if node.module.split(".")[0] == "redis" or node.module == "hooks._redis":
                yield node.module
            yield from (alias.name for alias in node.names if alias.name in ("redis_client", "get_redis", "_redis"))


@pytest.mark.parametrize("module", ("scripts.swarm.timer", "hooks.context.operator_words"))
def test_the_timer_and_operator_words_import_no_redis_client(module):
    assert list(_client_names(module)) == []
