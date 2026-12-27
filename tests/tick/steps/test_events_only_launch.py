"""Every swarm runs on the events engine: no tick step launches a task agent, no source under scripts brings the tick
launch back, a tick pass leaves a claimable task to the hub, and a new or unmarked config reads events."""

import ast
import re
import symtable
import unicodedata
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import patch

import pytest

from scripts.swarm.store import EVENTS_ENGINE, RedisStore, SwarmConfig, SwarmError
from scripts.tick import registry

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[3]
LAUNCH_STEPS = frozenset({"spawn", "spawn due", "preempt"})
STEP_TYPES = frozenset({"CallStep", "WriteStep"})
RETIRED_ACKS = frozenset({"hive_ack_later", "ACK_LATER", "ACKNOWLEDGING", "_acknowledging"})
SPAWN_HELPERS = frozenset(
    {
        ("scripts/hive/spoke.py", "Spoke._spawn"),
        ("scripts/swarm/controller.py", "FencedRuntime._spawn"),
        ("scripts/swarm/delivery_week.py", "_spawn"),
        ("scripts/swarm/hold_expiry.py", "_spawn"),
    }
)
REFUSAL = ("scripts/swarm/store.py", "SwarmConfig.__post_init__")
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
SCOPES = (*FUNCTIONS, ast.ClassDef)
ENGINE_LEGACY = re.compile(r"\bengine\s*=\s*legacy\b")
SCAN_WORDS = re.compile("|".join(sorted({"_spawn", "engine", *STEP_TYPES, *RETIRED_ACKS})))
REFUSED_LEGACY = (
    "class SwarmConfig:\n"
    "    def __post_init__(self):\n"
    "        if self.engine == 'legacy':\n"
    "            raise ValueError('engine must be events')\n"
)
STEP_FILE = "scripts/tick/steps/planted.py"
PLANTED = (
    (STEP_FILE, "def _spawn(tick, get):\n    return []\n", "def _spawn"),
    (STEP_FILE, "class Place:\n    async def _spawn(self):\n        return []\n", "def Place._spawn"),
    ("scripts/hive/spoke.py", "def _spawn(event):\n    return None\n", "def _spawn"),
    (STEP_FILE, "STEPS = (CallStep('spawn', PLACEMENT, run),)\n", "step spawn"),
    (STEP_FILE, "STEPS = (steps.WriteStep('spawn due', PLACEMENT, run),)\n", "step spawn due"),
    (STEP_FILE, "STEPS = (CallStep(name='preempt', site=PLACEMENT),)\n", "step preempt"),
    ("scripts/swarm/store.py", "engine: str = 'legacy'\n", "legacy engine"),
    ("scripts/swarm/store.py", "engine: str = 'leg' 'acy'\n", "legacy engine"),
    ("scripts/swarm/store.py", "\uff45ngine: str = 'legacy'\n", "legacy engine"),
    ("scripts/swarm/tick.py", "if config.engine == 'legacy':\n    pass\n", "legacy engine"),
    ("scripts/swarm/store.py", "raw.get('engine', 'legacy')\n", "legacy engine"),
    ("scripts/swarm/cli.py", "HELP = 'engine=legacy|events'\n", "legacy engine"),
    ("scripts/swarm/cli.py", "def boot(config, engine: str = 'legacy'):\n    return config\n", "legacy engine"),
    ("scripts/swarm/cli.py", "@launch(engine='legacy')\ndef boot():\n    return None\n", "legacy engine"),
    ("scripts/swarm/tick.py", "with engines(engine='legacy') as chosen:\n    pass\n", "legacy engine"),
    ("scripts/swarm/tick.py", "try:\n    pass\nexcept refused(engine='legacy'):\n    pass\n", "legacy engine"),
    ("scripts/swarm/cli.py", REFUSED_LEGACY, "legacy engine"),
    ("scripts/hive/launch.py", "late = request.task.get('hive_ack_later')\n", "launch acknowledgement"),
    ("scripts/hive/launch.py", "from scripts.swarm.tick import ACK_LATER\n", "launch acknowledgement"),
    ("scripts/doctor/detect.py", "waits = row['state'] == ACKNOWLEDGING\n", "launch acknowledgement"),
    (STEP_FILE, "def _acknowledging(slug, store, agent):\n    return False\n", "launch acknowledgement"),
    (STEP_FILE, "skipped = tick._acknowledging(slug, store, agent)\n", "launch acknowledgement"),
)
CLEAN = (
    (STEP_FILE, "def _reap(tick, get):\n    return []\n"),
    (STEP_FILE, "STEPS = (CallStep('rank pass', PLACEMENT, run), CallStep(PLACEMENT, name=NAME))\n"),
    ("scripts/hive/spoke.py", "class Spoke:\n    def _spawn(self, event):\n        return None\n"),
    ("scripts/swarm/engine_migration.py", "BUSY = 'skipped: live legacy agents'\n"),
    ("scripts/swarm/engine_migration.py", "COLLECTING = ('acknowledging', 'launching')\n"),
    ("scripts/swarm/store.py", "TRANSPORT = 'legacy'\n"),
    ("scripts/swarm/cli.py", "def refuse():\n    '''Refuses engine=legacy from an old config.'''\n"),
    ("scripts/swarm/store.py", REFUSED_LEGACY),
)


def _scoped(node: ast.AST, scope: str) -> Iterator[tuple[ast.AST, str]]:
    """Every node below ``node`` with the dotted name of the function or class it sits in, its own name for a def."""
    for child in ast.iter_child_nodes(node):
        inner = f"{scope}.{child.name}".lstrip(".") if isinstance(child, SCOPES) else scope
        yield child, inner
        yield from _scoped(child, inner)


def _docstrings(tree: ast.Module) -> set[int]:
    """The ids of the docstring constants in ``tree``: prose, never a value the code runs on."""
    holders = [tree, *(node for node in ast.walk(tree) if isinstance(node, SCOPES))]
    firsts = [holder.body[0] for holder in holders if holder.body]
    return {
        id(first.value) for first in firsts if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
    }


def _step_name(node: ast.AST) -> str:
    """The name a ``CallStep`` or ``WriteStep`` call declares, positional or by keyword, else empty."""
    if not isinstance(node, ast.Call):
        return ""
    func = node.func
    called = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
    named = [*node.args[:1], *(keyword.value for keyword in node.keywords if keyword.arg == "name")]
    names = [value.value for value in named if isinstance(value, ast.Constant) and isinstance(value.value, str)]
    return names[0] if called in STEP_TYPES and names else ""


def _own_parts(node: ast.AST) -> list[ast.AST]:
    """The code a statement or except clause runs itself: a simple statement whole, a block's header such as a test,
    the items of a with, an except clause's type, or a def's arguments and decorators, never the statements nested in
    it."""
    if not isinstance(node, (ast.stmt, ast.excepthandler)):
        return []
    nested = (ast.stmt, ast.excepthandler, ast.match_case)
    return [child for child in ast.iter_child_nodes(node) if not isinstance(child, nested)]


def _words(part: ast.AST) -> Iterator[str]:
    """The names, attributes, parameters, keywords and string values one expression spells."""
    for node in ast.walk(part):
        if isinstance(node, ast.Name):
            yield node.id
        elif isinstance(node, ast.Attribute):
            yield node.attr
        elif isinstance(node, (ast.arg, ast.keyword)) and node.arg:
            yield node.arg


def _legacy_engine(node: ast.AST, docs: set[int]) -> bool:
    """Whether a statement names the legacy engine: a ``legacy`` value beside ``engine``, or ``engine=legacy`` text."""
    parts = _own_parts(node)
    values = [
        found.value
        for part in parts
        for found in ast.walk(part)
        if isinstance(found, ast.Constant) and isinstance(found.value, str) and id(found) not in docs
    ]
    spelled = {*values, *(word for part in parts for word in _words(part))}
    return ("legacy" in values and "engine" in spelled) or any(ENGINE_LEGACY.search(value) for value in values)


def _findings(rel: str, text: str) -> Iterator[str]:
    """What in one source file brings the tick launch back, each as ``path:line: what``."""
    tree = ast.parse(text)
    docs = _docstrings(tree)
    for node, scope in _scoped(tree, ""):
        line = getattr(node, "lineno", 0)
        if isinstance(node, FUNCTIONS) and node.name == "_spawn" and (rel, scope) not in SPAWN_HELPERS:
            yield f"{rel}:{line}: def {scope}"
        if _step_name(node) in LAUNCH_STEPS:
            yield f"{rel}:{line}: step {_step_name(node)}"
        if (rel, scope) != REFUSAL and _legacy_engine(node, docs):
            yield f"{rel}:{line}: legacy engine"
        if RETIRED_ACKS & {getattr(node, field, None) for field in ("id", "attr", "name", "value")}:
            yield f"{rel}:{line}: launch acknowledgement"


def launch_findings(root: Path) -> list[str]:
    """Every place in the scripts tree under ``root`` that brings the tick launch back, and every file that does not
    compile. Only a file whose text holds a scan word, lookalike letters folded as Python folds them in names, is read
    into a tree, the costly part; any other gets a syntax check."""
    found: list[str] = []
    for path in sorted((root / "scripts").rglob("*.py")):
        rel, text = path.relative_to(root).as_posix(), path.read_text(encoding="utf-8")
        try:
            if SCAN_WORDS.search(unicodedata.normalize("NFKC", text)):
                found += _findings(rel, text)
            else:
                symtable.symtable(text, rel, "exec")
        except SyntaxError as broken:
            found.append(f"{rel}: does not compile: {broken}")
    return found


def _spawn_scopes(path: Path) -> set[str]:
    """The dotted names of every ``_spawn`` defined in ``path``."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return {scope for node, scope in _scoped(tree, "") if isinstance(node, FUNCTIONS) and node.name == "_spawn"}


def _plant(root: Path, rel: str, source: str) -> None:
    """Writes ``source`` at ``rel`` under ``root`` as one planted scripts module."""
    planted = root / rel
    planted.parent.mkdir(parents=True, exist_ok=True)
    planted.write_text(source, encoding="utf-8")


@pytest.mark.feature("swarm-events-only-launch")
def test_no_source_under_scripts_brings_the_tick_launch_back() -> None:
    assert launch_findings(ROOT) == []


@pytest.mark.feature("swarm-events-only-launch")
def test_each_spawn_helper_the_scan_spares_is_still_defined() -> None:
    missing = sorted(
        (rel, scope)
        for rel, scope in SPAWN_HELPERS
        if not (ROOT / rel).is_file() or scope not in _spawn_scopes(ROOT / rel)
    )
    assert missing == []


@pytest.mark.feature("swarm-events-only-launch")
@pytest.mark.parametrize(("rel", "source", "found"), PLANTED)
def test_the_scan_finds_a_planted_tick_launch(tmp_path: Path, rel: str, source: str, found: str) -> None:
    _plant(tmp_path, rel, source)
    assert [finding.split(": ", 1)[1] for finding in launch_findings(tmp_path)] == [found]


@pytest.mark.feature("swarm-events-only-launch")
@pytest.mark.parametrize(("rel", "source"), CLEAN)
def test_the_scan_spares_code_that_never_launches_from_the_tick(tmp_path: Path, rel: str, source: str) -> None:
    _plant(tmp_path, rel, source)
    assert launch_findings(tmp_path) == []


@pytest.mark.feature("swarm-events-only-launch")
@pytest.mark.parametrize("source", ["def broken(:\n", "def _spawn(:\n", "NAME = '\0'\n"])
def test_the_scan_names_a_file_that_does_not_parse(tmp_path: Path, source: str) -> None:
    _plant(tmp_path, STEP_FILE, source)
    assert [finding.split(": ", 1)[0] for finding in launch_findings(tmp_path)] == [STEP_FILE]


@pytest.mark.feature("swarm-events-only-launch")
def test_the_scan_builds_a_tree_only_for_a_file_that_holds_a_scan_word(tmp_path: Path) -> None:
    sources = {"scripts/plain.py": "NAME = 1\n", STEP_FILE: "STEPS = (CallStep('spawn', PLACEMENT, run),)\n"}
    for rel, source in sources.items():
        _plant(tmp_path, rel, source)
    with patch.object(ast, "parse", wraps=ast.parse) as parse:
        found = launch_findings(tmp_path)
    assert found == [f"{STEP_FILE}:1: step spawn"]
    assert [call.args[0] for call in parse.call_args_list] == [sources[STEP_FILE]]


@pytest.mark.feature("swarm-events-only-launch")
def test_no_registered_tick_step_launches_an_agent() -> None:
    names = {step.name for step in registry.steps()}
    assert sorted(names & LAUNCH_STEPS) == []


@pytest.mark.feature("swarm-events-only-launch")
def test_a_tick_pass_over_an_open_claimable_task_spawns_no_agent_and_writes_no_claim() -> None:
    from scripts.swarm import capacity
    from scripts.swarm.tick import tick
    from tests.store_double import StoreDouble
    from tests.swarm.test_tick import FakeRuntime, tasks

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig("sw", "/repo", max_eng=2, max_ci=1))
    ledger, runtime = tasks(("t1", "eng")), FakeRuntime()
    tick("sw", store, ledger, runtime, now_ms=1_000)
    seated = [name for name, _ in runtime.masters]
    tick("sw", store, ledger, runtime, now_ms=2_000)
    _, ready = capacity.ready_work("sw", store, ledger.state("sw"))
    row = ledger.rows["t1"]
    assert ([name for name, _ in runtime.masters], runtime.spawned, runtime.tasks) == (seated, [], [])
    assert (store.claimant("sw", "t1"), row["state"], row["claimed_by"]) == (None, "open", "")
    assert [task["id"] for task in ready["eng"]] == ["t1"]


@pytest.mark.feature("swarm-events-only-launch")
def test_a_config_built_without_an_engine_runs_on_events() -> None:
    assert SwarmConfig("sw", "/repo", 1, 1).engine == EVENTS_ENGINE


@pytest.mark.feature("swarm-events-only-launch")
def test_a_stored_config_without_an_engine_field_reads_as_events() -> None:
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig("sw", "/repo", 1, 1))
    store.redis.hdel(store.key("sw", "config"), "engine")
    assert store.config("sw").engine == EVENTS_ENGINE


@pytest.mark.feature("swarm-events-only-launch")
def test_a_config_naming_the_legacy_engine_is_refused() -> None:
    with pytest.raises(SwarmError) as refused:
        SwarmConfig("sw", "/repo", 1, 1, engine="legacy")
    assert str(refused.value) == "engine must be events"


@pytest.mark.feature("swarm-events-only-launch")
def test_a_stored_legacy_engine_reads_as_events() -> None:
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig("sw", "/repo", 1, 1))
    store.redis.hset(store.key("sw", "config"), "engine", "legacy")
    assert store.config("sw").engine == EVENTS_ENGINE


@pytest.mark.feature("swarm-events-only-launch")
def test_the_hub_reads_a_swarm_stored_with_the_legacy_engine_as_events() -> None:
    from scripts.hub import reconciler
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig("sw", "/repo", 1, 1))
    store.redis.hset(store.key("sw", "config"), "engine", "legacy")
    assert reconciler.event_slugs(store) == ["sw"]
