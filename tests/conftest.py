"""Shared test fixtures for agentihooks."""

import errno
import json
import os
import re
import socket
import sys
import tempfile
import time
import zlib
from collections.abc import Generator, Iterator, MutableMapping
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest.mock import Mock, patch

import pytest

for _redis_name in list(os.environ):
    if "REDIS" in _redis_name.upper():
        os.environ.pop(_redis_name)

from tests import swarm_v2_isolation
from tests.features import database_guard

database_guard.drop_session_settings()
database_guard.install()

from scripts.ci_cpu_quota import request_workers, requested_cpus
from scripts.ci_test_ids import plain, refuse
from scripts.shard_sizing import FIRST_SHARD_FILES, SECONDS_PER_SOURCE_BYTE, source_sizes
from tests import installer_isolation, ledger_guard, mutation_trace, redis_key_guard
from tests.browser_marker import pytest_runtest_makereport as pytest_runtest_makereport
from tests.flake_ledger import WORKER_FILES
from tests.records_limit import RECORDS_LIMIT_S, on_records
from tests.shards import (
    OWNER_COPIES,
    assign_nodes,
    assign_owners,
    discover_test_files,
    grouped_files,
    setup_nodes_in_parallel,
    slowest_first,
    warm_imports,
)
from tests.workflow_commands import short_id

sys.path.append(str(Path(__file__).parent.parent / "scripts"))

REDIS_PORT = 6379
_real_connect = socket.socket.connect
_real_connect_ex = socket.socket.connect_ex


def _is_redis(address):
    return isinstance(address, tuple) and address[1:2] == (REDIS_PORT,)


def _store_client(environ: MutableMapping[str, str] | None = None) -> Any:
    """Reach the swarm Redis through the store client that tests patch, in place of the hook process client."""
    from scripts.swarm import store

    return store.redis_client(environ)


def forget_store_client() -> None:
    """Drop the one store client a process keeps, which else leads the next test to the stopped server of this one."""
    from scripts.swarm import store

    store._pooled_client.cache_clear()  # pyright: ignore[reportPrivateUsage]


def patch_swarm_store_connect(monkeypatch: pytest.MonkeyPatch, store: Any) -> None:
    """Point scripts.swarm.store.connect at the given fake store, the port ledger_authority.fence reads through
    ports.swarm().store.connect regardless of any swarm_cli.connect patch, which only rebinds that one name."""
    from scripts.swarm import store as swarm_store

    monkeypatch.setattr(swarm_store, "connect", lambda environ=None: store)


def _refuse_redis_connect(sock, address):
    if _is_redis(address):
        raise ConnectionRefusedError(errno.ECONNREFUSED, f"the test suite refuses Redis at {address[0]}:{REDIS_PORT}")
    return _real_connect(sock, address)


def _refuse_redis_connect_ex(sock, address):
    return errno.ECONNREFUSED if _is_redis(address) else _real_connect_ex(sock, address)


COLLECTED_NODEIDS = pytest.StashKey[list[str]]()
REFUSED_ID = pytest.StashKey[bool]()
SHARD_FILES = pytest.StashKey[frozenset[str]]()
NODE_SHARDS = pytest.StashKey[dict[str, int]]()
FILE_SHARDS = pytest.StashKey[dict[str, list[int]]]()
WARM_PIDS = pytest.StashKey[list[int]]()
REUSED = pytest.StashKey[tuple[frozenset[str], frozenset[str]]]()
REUSED_SOURCE = pytest.StashKey[str]()


def _reused(config) -> tuple[frozenset[str], frozenset[str]]:
    if REUSED not in config.stash:
        # Nested pytest runs that tests start must collect their own targets, so the plan never stays in the environment.
        source = getattr(config, "workerinput", {}).get("ci_reused") or os.environ.pop("CI_REUSED", "")
        config.stash[REUSED_SOURCE] = source
        path = Path(source or os.devnull)
        plan = json.loads(path.read_text()) if path.is_file() else {}
        config.stash[REUSED] = (frozenset(plan.get("tests", ())), frozenset(plan.get("files", ())))
    return config.stash[REUSED]


@pytest.hookimpl(optionalhook=True)
def pytest_configure_node(node: Any) -> None:
    node.workerinput["ci_reused"] = node.config.stash[REUSED_SOURCE]
    # A replacement worker gets a new id and no share, so it collects the whole shard and can run any test.
    shares = node.config.stash.get(WORKER_FILES, None)
    if shares and node.gateway.id in shares:
        node.workerinput["owned_files"] = shares[node.gateway.id]
    if SHARD_FILES in node.config.stash:
        files = node.config.stash[SHARD_FILES]
        node.workerinput["shard_plan"] = {
            "files": sorted(files),
            "nodes": {
                nodeid: shard
                for nodeid, shard in node.config.stash[NODE_SHARDS].items()
                if nodeid.split("::", 1)[0] in files
            },
            "owners": {path: owners for path, owners in node.config.stash[FILE_SHARDS].items() if path in files},
        }


def pytest_make_parametrize_id(val: object, argname: str) -> str | None:
    return short_id(val, argname)


def pytest_itemcollected(item: pytest.Item) -> None:
    if on_records(item.path) and item.get_closest_marker("timeout") is None:
        item.add_marker(pytest.mark.timeout(RECORDS_LIMIT_S))


@pytest.hookimpl(wrapper=True)
def pytest_collection(session: pytest.Session) -> Generator[None, object, object]:
    try:
        return (yield)
    except pytest.UsageError as error:
        session.shouldfail = plain("\n".join(map(str, error.args)))
        raise pytest.UsageError(session.shouldfail) from error


def pytest_collection_modifyitems(config, items):
    reused = _reused(config)[0]
    if reused:
        kept = [item for item in items if re.sub(r"@[^\[\]]*$", "", item.nodeid) not in reused]
        if len(kept) != len(items):
            ids = {id(item) for item in kept}
            config.hook.pytest_deselected(items=[item for item in items if id(item) not in ids])
            items[:] = kept
    if config.getoption("shard") and NODE_SHARDS in config.stash:
        index, shards = (int(part) for part in config.getoption("shard").split("/"))
        selected = []
        for item in items:
            node = re.sub(r"@[^\[\]]*$", "", item.nodeid)
            owners = config.stash[FILE_SHARDS].get(node.split("::", 1)[0], range(shards))
            fallback = owners[zlib.crc32(node.encode()) % len(owners)]
            shard = config.stash[NODE_SHARDS].get(node, fallback)
            if shard == index - 1:
                selected.append(item)
        items[:] = selected
    if hasattr(config, "workerinput"):
        durations = json.loads((config.rootpath / ".test_durations").read_text())
        order = {nodeid: i for i, nodeid in enumerate(slowest_first([item.nodeid for item in items], durations, 0.1))}
        items.sort(key=lambda item: order[item.nodeid])
    for item in refuse(items):
        item.stash[REFUSED_ID] = True
    config.stash[COLLECTED_NODEIDS] = [item.nodeid for item in items]


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_call(item: pytest.Item) -> None:
    if REFUSED_ID in item.stash:
        pytest.fail("this test id carries a GitHub workflow command; give it a plain parametrize id", pytrace=False)


def pytest_addoption(parser):
    parser.addoption("--shard", default=None, metavar="N/M", help="collect only the test files of shard N of M")


def _shard_files(config: Any) -> frozenset[str]:
    if SHARD_FILES not in config.stash and (plan := getattr(config, "workerinput", {}).get("shard_plan")) is not None:
        config.stash[SHARD_FILES] = frozenset(plan["files"])
        config.stash[NODE_SHARDS] = plan["nodes"]
        config.stash[FILE_SHARDS] = plan["owners"]
    if SHARD_FILES not in config.stash:
        index, shards = (int(part) for part in config.getoption("shard").split("/"))
        durations = json.loads((config.rootpath / ".test_durations").read_text())
        reused, skipped = _reused(config)
        discovered = [path for path in discover_test_files(config.rootpath) if path not in skipped]
        pinned = FIRST_SHARD_FILES.intersection(discovered)
        files = [path for path in discovered if path not in pinned]
        measured = {
            node: seconds
            for node, seconds in durations.items()
            if node.split("::", 1)[0] in files and re.sub(r"@[^\[\]]*$", "", node) not in reused
        }
        sizes = source_sizes(config.rootpath, files)
        workers = request_workers(requested_cpus()) if os.environ.pop("QUEUE_SHARDS", "") else 4
        parts = assign_nodes(measured, shards, grouped_files(config.rootpath, files), workers, sizes=sizes)
        config.stash[NODE_SHARDS] = {node: shard for shard, part in enumerate(parts) for node in part}
        owners = {}
        for node, shard in config.stash[NODE_SHARDS].items():
            owners.setdefault(node.split("::", 1)[0], set()).add(shard)
        config.stash[FILE_SHARDS] = {path: sorted(shards) for path, shards in owners.items()}
        known = {node.split("::", 1)[0] for node in measured}
        config.stash[FILE_SHARDS].update({path: [zlib.crc32(path.encode()) % shards] for path in set(files) - known})
        config.stash[FILE_SHARDS].update({path: [0] for path in pinned})
        files = {path for path in files if index - 1 in config.stash[FILE_SHARDS].get(path, ())}
        config.stash[SHARD_FILES] = frozenset(files) | (pinned if index == 1 else frozenset())
    return config.stash[SHARD_FILES]


def pytest_configure(config):
    _reused(config)
    config.args.sort(key=lambda arg: (Path(arg.split("::", 1)[0]).parent.parts, arg))
    workers = getattr(config.option, "numprocesses", None)
    if not config.getoption("shard") or not workers or hasattr(config, "workerinput") or not hasattr(os, "fork"):
        return
    from xdist.workermanage import NodeManager

    NodeManager.setup_nodes = setup_nodes_in_parallel
    modules = [path.removesuffix(".py").replace("/", ".") for path in sorted(_shard_files(config))]
    config.stash[WARM_PIDS] = warm_imports(modules, workers)
    config.stash[WORKER_FILES] = _worker_files(config, workers)


def _worker_files(config, workers: int) -> dict[str, list[str]]:
    index = int(config.getoption("shard").split("/")[0]) - 1
    files = sorted(_shard_files(config))
    durations = json.loads((config.rootpath / ".test_durations").read_text())
    seconds = {path: size * SECONDS_PER_SOURCE_BYTE for path, size in source_sizes(config.rootpath, files).items()}
    for node, shard in config.stash[NODE_SHARDS].items():
        path = node.split("::", 1)[0]
        if shard == index and path in seconds:
            seconds[path] += durations.get(node, 0.0)
    owned = assign_owners(seconds, set(grouped_files(config.rootpath, files)), workers, OWNER_COPIES)
    return {f"gw{worker}": sorted(paths) for worker, paths in enumerate(owned)}


# Importing Playwright here would put it in every test's import closure, so the browser check would turn on greenlet
# tracing for the whole coverage run. Deadlines are traced after each fixture once Playwright is loaded, so a fixture
# that imports it lazily is covered before the next fixture opens a page; a fixture or test that imports it and sets a
# deadline in its own body sets that deadline unscaled.
@pytest.hookimpl(hookwrapper=True)
def pytest_fixture_setup(fixturedef, request):
    yield
    if "playwright.sync_api" in sys.modules:
        mutation_trace.trace_browser_deadlines(sys.modules["playwright.sync_api"])


def pytest_unconfigure(config):
    for pid in config.stash.get(WARM_PIDS, []):
        os.waitpid(pid, 0)


def pytest_sessionfinish(session, exitstatus):
    if exitstatus == pytest.ExitCode.NO_TESTS_COLLECTED and _reused(session.config)[0]:
        session.exitstatus = pytest.ExitCode.OK


def pytest_ignore_collect(collection_path, config):
    spec = config.getoption("shard")
    if not spec or collection_path.suffix != ".py" or not collection_path.name.startswith("test_"):
        return None
    path = collection_path.relative_to(config.rootpath).as_posix()
    if path not in _shard_files(config):
        return True
    owned = getattr(config, "workerinput", {}).get("owned_files")
    if owned is not None and path not in owned:
        return True
    return None


@pytest.fixture
def _environment_put_back() -> Iterator[None]:
    """Put back every setting that differs after the test, except the one pytest rewrites itself in each phase."""
    before = dict(os.environ)
    yield
    for name in {name for name, _ in before.items() ^ dict(os.environ).items()} - {"PYTEST_CURRENT_TEST"}:
        if name in before:
            os.environ[name] = before[name]
        else:
            del os.environ[name]


@pytest.fixture
def _store_client_dropped() -> Iterator[None]:
    """Drop the kept store client when the test ends too: a module scoped fixture is set up before the next test's."""
    yield
    forget_store_client()


@pytest.fixture
def monkeypatch(
    _environment_put_back: None, _store_client_dropped: None, monkeypatch: pytest.MonkeyPatch
) -> pytest.MonkeyPatch:
    """pytest's own, set up after the copy: its undo writes back what setenv found, so the copy is restored last."""
    return monkeypatch


def _forget_brain_answers(config: ModuleType) -> None:
    """Undoing a patch of a setting the module only answers on request leaves the old answer standing in it, and a
    connector made for one test remembers the settings it last read there."""
    from hooks.connectors import discovery

    discovery.load.cache_clear()
    for name in [name for name in vars(config) if name.startswith("BRAIN_")]:
        delattr(config, name)


@pytest.fixture(autouse=True)
def _isolate_real_user_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> Iterator[None]:
    """Redirect every real-home path away from the developer's machine.

    `install.py` reaches the real home through more routes than the obvious
    globals, and they are hit transitively — `_install_system_prompt` →
    `_record_managed_claude_md` → `_save_state` — so a test that never mentions
    any of them still writes real files. This has already destroyed a real
    `~/.claude/CLAUDE.md` and uninstalled the real CLI once each.

    `Path.home` itself is patched, not just the derived symbols. That is the only
    thing that closes call sites which build the path inline — notably
    `_migrate_profile_rename`, which does `Path.home() / ".claude.json"` as a raw
    literal and so cannot be neutralised by patching module attributes. The
    derived globals are then re-pointed for the modules that bound them at import.

    Autouse and suite-wide on purpose: opting in per file is how the gap
    reappeared last time.
    """
    real_home = Path.home()
    fake_home = tmp_path / "_home"
    (fake_home / ".claude").mkdir(parents=True)
    (fake_home / ".agentihooks").mkdir(parents=True)
    (fake_home / ".codex").mkdir(parents=True)
    (fake_home / ".copilot").mkdir(parents=True)
    (fake_home / ".agents" / "skills").mkdir(parents=True)

    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("LIFECYCLE_GC_ENABLED", "false")
    monkeypatch.setenv("MASTER_INBOX_CLASSIFIER_WITH_FALLBACKS", "false")
    # Every swarm tick sweeps the launch run folder and the herdr server.
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "_run"))
    monkeypatch.setenv("HERDR_SOCKET_PATH", str(tmp_path / "_run" / "herdr.sock"))
    monkeypatch.delenv("HERDR_CONFIG_PATH", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(fake_home / ".config"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(fake_home / ".cache"))
    monkeypatch.setenv("KUBECONFIG", str(tmp_path / "_kube" / "config"))
    monkeypatch.delenv("VAULT_ROOT", raising=False)
    monkeypatch.setattr(swarm_v2_isolation, "FIXTURE_ROOT", tmp_path.resolve())
    # CI has no herdr; a test that needs one installs a fake.
    monkeypatch.setattr("scripts.herdr_host.binary", lambda: None)
    monkeypatch.setattr("scripts.herdr_setup.binary", lambda: None)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.setattr("scripts.scheduler.service.real_home", lambda: fake_home)
    # CODEX_HOME is read BEFORE Path.home() by targets.codex_target.codex_home,
    # so patching Path.home does not cover it. Unset today on the developer's
    # machine, which is luck, not isolation — an operator who exports it (the
    # installer supports a comma list) would have the whole suite writing into
    # their real codex install.
    for name in (
        "CLAUDE_CONFIG_DIR",
        "CLAUDE_CODE_HOME_DIR",
        "AGENTIHOOKS_CLAUDE_HOME",
        "AGENTIHOOKS_PROFILE",
        "AGENTIHOOKS_PROFILE_REPORT",
        *database_guard.LEDGER_SERVERS,
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    # Same for COPILOT_HOME, read first by targets.copilot_target.copilot_home.
    monkeypatch.delenv("COPILOT_HOME", raising=False)
    # AGENTIHOOKS_HOME drives the state dir, which the copilot adapter's managed
    # env file lives in — and that path is resolved INDEPENDENTLY of COPILOT_HOME.
    # Isolating only the target home therefore still writes, and on the
    # no-directives branch DELETES, the operator's real ~/.agentihooks/copilot.env.
    # That has already happened once.
    monkeypatch.delenv("AGENTIHOOKS_HOME", raising=False)
    # A suite run from a swarm agent's shell inherits its swarm, seat, task and routed account.
    for _inherited in [name for name in os.environ if name.startswith("AGENTIHOOKS_")]:
        monkeypatch.delenv(_inherited)
    monkeypatch.setenv("AGENTIHOOKS_OWNED_REGISTRY_HOME", str(fake_home / ".agentihooks"))
    monkeypatch.setenv("AGENTIHOOKS_MCP_SUPERVISOR", "none")
    monkeypatch.setenv("AGENTIHOOKS_HIVE_POD_IDENTITY", "false")
    # Mutation stats collection runs this suite with its cache set; nested gate runs must not share it.
    monkeypatch.delenv("MUTATION_STATS_CACHE", raising=False)
    monkeypatch.delenv("MUTATION_STATS_ROOT", raising=False)
    # AGENTIBRAIN_HOME — and its Path.home()-derived default — is where the brain
    # keeps its own .env. hooks.config adopts BRAIN_URL / KB_ROUTER_TOKEN from that
    # file, and it does so at IMPORT, which happens at collection before any fixture
    # runs. An unisolated suite therefore reads the operator's live bearer into
    # os.environ once and keeps it for the whole session, where a single mismatched
    # assertion renders it into the diff. Patching Path.home afterwards is too late,
    # so the keys are cleared per test as well.
    monkeypatch.setenv("AGENTIBRAIN_HOME", str(fake_home / ".agentibrain"))
    for _adopted in ("KB_ROUTER_TOKEN", "BRAIN_URL", "BRAIN_HTTP_TOKEN"):
        monkeypatch.delenv(_adopted, raising=False)
    monkeypatch.setenv("AGENTIHOOKS_SWARM_STORE_CREATE", "1")
    monkeypatch.setattr(socket.socket, "connect", _refuse_redis_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", _refuse_redis_connect_ex)
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.setattr("hooks.context.operator_words._SHARED", [])
    monkeypatch.setattr("scripts.swarm.hook_redis.client", _store_client)
    forget_store_client()
    monkeypatch.setattr("scripts.gates.modes.CACHE_S", 0)
    monkeypatch.setenv("REDIS_KEY_PREFIX", swarm_v2_isolation.RUN_PREFIX)
    monkeypatch.setattr("hooks._redis._KEY_PREFIX", swarm_v2_isolation.RUN_PREFIX)
    monkeypatch.setattr("hooks.observability.event_relay.STREAM_KEY_PREFIX", swarm_v2_isolation.RUN_PREFIX)
    # The workbench shell and ~/.agentihooks/*.env carry the live collector and
    # Langfuse settings; only real sessions may report to them.
    for _telemetry in (
        "AGENTIHOOKS_OTLP_ENDPOINT",
        "AGENTIHOOKS_OTLP_PROTOCOL",
        "OTEL_EXPORTER_OTLP_ENDPOINT",
        "OTEL_EXPORTER_OTLP_PROTOCOL",
        "AGENTIHOOKS_OTEL_COLLECTOR",
        "AGENTIHOOKS_LANGFUSE_ENABLED",
        "OTEL_LANGFUSE_ENABLED",
        "OTEL_LANGFUSE_ENDPOINT",
        "OTEL_LANGFUSE_HOST_HEADER",
        "OTEL_LANGFUSE_PUBLIC_KEY",
        "OTEL_LANGFUSE_SECRET_KEY",
        "LANGFUSE_PUBLIC_KEY",
        "LANGFUSE_SECRET_KEY",
        "LANGFUSE_HOST",
    ):
        monkeypatch.delenv(_telemetry, raising=False)
    from hooks import config as bound_config
    from hooks.context import enforcement

    monkeypatch.setattr(bound_config, "OTEL_LANGFUSE_ENABLED", False)
    for _bound in (
        "OTEL_LANGFUSE_ENDPOINT",
        "OTEL_LANGFUSE_HOST_HEADER",
        "OTEL_LANGFUSE_PUBLIC_KEY",
        "OTEL_LANGFUSE_SECRET_KEY",
    ):
        monkeypatch.setattr(bound_config, _bound, "")
    _forget_brain_answers(bound_config)

    # hooks.config binds AGENTIHOOKS_HOME at import, so these would otherwise run
    # the operator's real condition scripts and write the real cache and counters.
    fake_state_dir = fake_home / ".agentihooks"
    monkeypatch.setattr("hooks.config.AGENTIHOOKS_HOME", fake_state_dir)
    monkeypatch.setattr("scripts.swarm.runtime.SWARM_HOME", fake_state_dir / "swarm")
    monkeypatch.setattr("scripts.swarm.checkpoints.SWARM_HOME", fake_state_dir / "swarm")
    monkeypatch.setattr("hooks.context.voice_output._FLAG_DIR", fake_state_dir / "voice_flags")
    monkeypatch.setattr("hooks.context.voice_output._QUOTA_FLAG", fake_state_dir / "voice_flags" / "quota_exhausted")
    monkeypatch.setattr("hooks.context.voice_output._LAST_SPOKE_FLAG", fake_state_dir / "voice_flags" / "last_spoke_ts")
    # A stale stamp makes SessionStart spawn a detached `agentihooks deps ensure` that mutmut's runner then reaps.
    (fake_state_dir / "deps.stamp").write_text(json.dumps({"ok_at": time.time()}))
    monkeypatch.setattr("hooks.config.LOG_FILE", str(fake_state_dir / "logs" / "hooks.log"))
    monkeypatch.setattr("hooks.common.LOG_FILE", str(fake_state_dir / "logs" / "hooks.log"))
    monkeypatch.setattr("hooks._async._LOG_FILE", fake_state_dir / "logs" / "async-hooks.log")
    monkeypatch.setattr("hooks.lifecycle.login_warning_kick.fork_and_call", lambda *args, **kwargs: None)
    monkeypatch.setattr("hooks.context.documentation_session.HOME", fake_state_dir)
    monkeypatch.setattr("hooks.config.BROADCAST_FILE", str(fake_state_dir / "broadcast.json"))
    monkeypatch.setattr("hooks.context.broadcast.BROADCAST_FILE", str(fake_state_dir / "broadcast.json"))
    monkeypatch.setattr("hooks.context.context_recycle.AGENTIHOOKS_HOME", fake_state_dir)
    monkeypatch.setattr("hooks.context.quota_policy.AGENTIHOOKS_HOME", fake_state_dir)
    monkeypatch.setattr("hooks.context.quota_usage.AGENTIHOOKS_HOME", fake_state_dir)
    monkeypatch.setattr("hooks.context.swarm_refocus.STATE_DIR", fake_state_dir / "swarm-refocus")
    monkeypatch.setattr("hooks.context.branch_guard.AGENTIHOOKS_HOME", fake_state_dir)
    monkeypatch.setattr("hooks.context.prod_lockdown.AGENTIHOOKS_HOME", fake_state_dir)
    monkeypatch.setattr("hooks.context.claude_md_sanity._LIMIT_DIR", fake_state_dir / "claude_md_limits")
    monkeypatch.setattr("hooks.context.controls_toggle._FLAG_DIR", fake_state_dir / "controls_flags")
    monkeypatch.setattr("hooks.context.controls_toggle._GLOBAL_FLAG", fake_state_dir / "controls_flags" / "active.flag")
    monkeypatch.setattr("hooks.context.voice_output._FLAG_DIR", fake_state_dir / "voice_flags")
    monkeypatch.setattr("hooks.context.voice_output._QUOTA_FLAG", fake_state_dir / "voice_flags" / "quota_exhausted")
    monkeypatch.setattr("hooks.context.voice_output._LAST_SPOKE_FLAG", fake_state_dir / "voice_flags" / "last_spoke_ts")
    monkeypatch.setattr("hooks.observability.agent_trace.CURSOR_DIR", fake_state_dir / "agent_trace")
    monkeypatch.setattr("hooks.context.brain_adapter._HASH_CACHE_FILE", fake_state_dir / "brain_feed_hash")
    monkeypatch.setattr("hooks.context.profile_chain.state_path", lambda: fake_state_dir / "state.json")
    monkeypatch.setattr("hooks.context.conditions._cache_path", lambda *a: fake_state_dir / "cache" / "conditions.json")
    monkeypatch.setattr("hooks.context.conditions.runtime_dir", lambda: fake_state_dir / "conditions")
    for _name, _file in (
        ("_delivery_path", "enforcement_delivery_state.json"),
        ("_store_path", "enforcements.json"),
    ):
        monkeypatch.setattr(enforcement, _name, lambda f=_file: fake_state_dir / f)
    from scripts import ttl

    monkeypatch.setattr("hooks.context.enforcement._now_ms", lambda: ttl.SHIPPED_AT_MS + ttl.DAY_MS)
    monkeypatch.setattr("hooks.config.CONDITIONS_ENABLED", False)
    from hooks.targets import emitter

    monkeypatch.setattr(emitter, "_forced", False)
    monkeypatch.setattr(emitter, "_plain", False)
    monkeypatch.setattr(emitter, "_buffer", [])
    monkeypatch.setattr(emitter, "_hook_fields", {})
    monkeypatch.setattr(emitter, "_top_fields", {})

    import install

    import scripts.install as package_install

    installer_paths = {
        "CLAUDE_HOME": fake_home / ".claude",
        "AGENTIHOOKS_STATE_DIR": fake_state_dir,
        "STATE_JSON": fake_state_dir / "state.json",
        "_CLAUDE_JSON": fake_home / ".claude.json",
        "_BASHRC": fake_home / ".bashrc",
        "_ENV_FILE_DST": fake_state_dir / ".env",
        "_SYNC_LOCK_FILE": fake_state_dir / "sync.lock",
        "AGENTIHOOKS_ROOT": tmp_path / "_repo",
    }
    for module in (install, package_install):
        for name, value in installer_paths.items():
            monkeypatch.setattr(module, name, value)
            assert Path(getattr(module, name)).resolve().is_relative_to(tmp_path.resolve()), (
                f"{module.__name__}.{name} escapes the test directory — refusing to run"
            )
    monkeypatch.setattr(installer_isolation, "WRITE_ROOT", tmp_path.resolve())
    monkeypatch.setattr(installer_isolation, "PROTECTED_PATHS", swarm_v2_isolation.LIVE_ROOTS)
    monkeypatch.setattr("scripts.deps_preflight.manifest_path", lambda: None)
    # Same reasoning for the env-var bundle: `_managed_roots()` takes it verbatim,
    # so a developer with it exported would run a different suite than CI.
    monkeypatch.delenv("AGENTIHOOKS_BUNDLE_PATH", raising=False)

    assert Path.home() != real_home, "Path.home() still returns the real home — refusing to run"

    # Codex and copilot write through their own resolvers, not install.py
    # globals, so the loop above cannot see them. Assert the same refusal bar.
    from targets._common import agents_skills_home
    from targets.codex_target import codex_home
    from targets.copilot_target import CopilotAdapter, copilot_home

    from hooks import config as hooks_config
    from hooks.context import context_recycle
    from scripts import owned_launches
    from scripts.claude_config import claude_home, claude_json
    from scripts.herdr_setup import config_path as herdr_config_path

    for label, value in (
        ("claude_home", claude_home()),
        ("claude_json", claude_json()),
        ("agentihooks home", hooks_config.AGENTIHOOKS_HOME),
        ("context recycling home", context_recycle.AGENTIHOOKS_HOME),
        ("codex_home", codex_home()),
        ("copilot_home", copilot_home()),
        ("agents_skills_home", agents_skills_home()),
        ("copilot managed env file", CopilotAdapter._bypass_env_file()),
        ("brain home", swarm_v2_isolation.brain_home()),
        ("herdr config", herdr_config_path()),
        ("ownership registry", owned_launches.state_home()),
        ("kubeconfig", Path(os.environ["KUBECONFIG"])),
    ):
        resolved = Path(value).resolve()
        assert not any(resolved.is_relative_to(root) for root in installer_isolation.PROTECTED_PATHS), (
            f"{label}() still resolves to a live install path ({value}) — refusing to run"
        )
        swarm_v2_isolation.confine_resolved(tmp_path, label, resolved)
    before = swarm_v2_isolation.REJECTIONS.copy()
    yield
    delta = swarm_v2_isolation.REJECTIONS - before
    if delta:
        request.node.user_properties.append((swarm_v2_isolation.METRIC, json.dumps(dict(sorted(delta.items())))))


@pytest.fixture(autouse=True)
def _beats_name_no_machine(monkeypatch: pytest.MonkeyPatch) -> None:
    """A hive's beat names no machine unless a test asks for it: the name and the boot differ on every runner."""
    from scripts.hive import presence

    monkeypatch.setattr(presence, "machine_fields", lambda: {})


@pytest.fixture(autouse=True)
def _real_ledger_folder_guard():
    before = len(ledger_guard.touched)
    yield
    assert ledger_guard.touched[before:] == [], "this test reached the operator's real ledger folder"


@pytest.fixture(autouse=True)
def _remote_database_guard() -> Iterator[None]:
    before = len(database_guard.refused)
    yield
    assert database_guard.refused[before:] == [], database_guard.REFUSAL


@pytest.fixture(autouse=True)
def _no_runner_git_config(monkeypatch):
    # CI jobs export maintenance.auto through these; tests that build git config environments start from none.
    for name in ("GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _is_no_hook_process(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import hook_process

    monkeypatch.setattr(hook_process, "active", False)


@pytest.fixture(autouse=True)
def _restore_item_node_id():
    # The mutation worker's pytest 9.2 node id alias is process wide; a test that runs it in process takes it back.
    added = "_nodeid" not in vars(pytest.Item)
    yield
    if added and "_nodeid" in vars(pytest.Item):
        del pytest.Item._nodeid


@pytest.fixture(autouse=True)
def _production_redis_key_guard(monkeypatch):
    # The isolation fixture above drops every AGENTIHOOKS_ variable; subprocesses need the prefix back.
    monkeypatch.setenv(redis_key_guard.keyspace.ENV, redis_key_guard.keyspace.ROOT)
    before = len(redis_key_guard.written)
    yield
    assert redis_key_guard.written[before:] == [], "this test wrote a production swarm Redis key"


@pytest.fixture(autouse=True)
def _no_package_manifestos(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Hold the package manifesto layer empty, so a fixture bundle's manifestos are the whole list; a test of the
    package layer points it back at the shipped folder."""
    from hooks import config

    monkeypatch.setattr(config, "PACKAGE_MANIFESTOS", tmp_path / "_package_manifestos")


@pytest.fixture
def ledger_port():
    with ledger_guard.reserve_port() as hold:
        yield hold.getsockname()[1]


@contextmanager
def memory_folder(settle_s=5.0):
    folder = tempfile.TemporaryDirectory(dir="/dev/shm")
    try:
        yield Path(folder.name)
    finally:
        # Children a test started can still write into its home while the folder is removed.
        deadline = time.monotonic() + settle_s
        while True:
            try:
                folder.cleanup()
                break
            except OSError as error:
                if error.errno != errno.ENOTEMPTY or time.monotonic() > deadline:
                    raise
                time.sleep(0.05)


@pytest.fixture
def memory_path():
    """A scratch folder on tmpfs, so a ledger database there commits without waiting on runner disk fsync."""
    with memory_folder() as path:
        yield path


@pytest.fixture(autouse=True)
def _swarm_codes_in_order(monkeypatch):
    """Each test's swarms get codes a1b2c3, a1b2c4, ... in creation order, so agent names are known in advance."""
    from itertools import count

    from scripts.swarm import naming

    codes = count(0xA1B2C3)
    monkeypatch.setattr(naming, "_mint", lambda: f"{next(codes):06x}")


@pytest.fixture(autouse=True)
def _intent_judged_in_the_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tick passes judge intent inside the pass, so a test reads the verdict its pass made and no judgment outlives
    its test; tests of judging off the pass hand their check a Judging of their own."""
    from scripts.gates import intent

    monkeypatch.setattr(intent, "TICK_JUDGING", None)


@pytest.fixture(autouse=True)
def _swarm_runs_as_installed(monkeypatch):
    from scripts.swarm import timer

    monkeypatch.setattr(timer, "_roots", lambda: (Path("/installed"), Path("/installed")))


@pytest.fixture(autouse=True)
def _swarm_tick_leaves_user_units_alone(monkeypatch):
    from scripts.swarm import timer

    monkeypatch.setattr(timer, "reconcile", lambda binary: True)
    monkeypatch.setattr(timer, "schedule", lambda caller: True)
    monkeypatch.setattr(timer, "undelivered", lambda: "")
    monkeypatch.setattr(timer, "guard", lambda binary: True)
    monkeypatch.setattr(timer, "hosts_work", lambda: True)


@pytest.fixture(autouse=True)
def _seat_crons_stay_off_the_host_scheduler(monkeypatch: pytest.MonkeyPatch) -> None:
    """Swarm start, stop and master joins touch no scheduler in tests; tests/swarm/test_seat_crons.py turns the seat
    crons back on over a fake scheduler."""
    from scripts.swarm import seat_crons

    for hook in ("on_start", "on_stop", "on_join"):
        monkeypatch.setattr(seat_crons, hook, lambda *args: None)


@pytest.fixture(autouse=True)
def _cpu_worker_reopened() -> Iterator[None]:
    """A test that runs the controller main closes the process wide CPU worker; the next test finds it open."""
    from scripts.tick import cpu_worker

    worker = cpu_worker.WORKER
    yield
    worker.open()


@pytest.fixture(autouse=True)
def _switch_interval_restored():
    before = sys.getswitchinterval()
    yield
    sys.setswitchinterval(before)


@pytest.fixture(autouse=True)
def _fresh_config_probes(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.hive import config_probes

    monkeypatch.setattr(config_probes, "RUNNING", {})


@pytest.fixture(autouse=True)
def _reap_starts_with_no_agent_left_over(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.tick.steps import agents

    monkeypatch.setattr(agents, "_LEFT", {})


@pytest.fixture(autouse=True)
def _swarm_tick_reaps_no_real_process(tmp_path, monkeypatch):
    from scripts.swarm import tick_reaper

    monkeypatch.setattr(tick_reaper, "PROC", tmp_path / "no-proc")


@pytest.fixture(autouse=True)
def _native_login_probe_runs_no_model(monkeypatch):
    """The provider probe of a native login starts a real model turn; tests read it as accepted. Its own tests import
    the real function at collection, before this stub applies."""
    from scripts.routing import native_login

    monkeypatch.setattr(native_login, "rejected", lambda environ, account, run=None: False)


@pytest.fixture(autouse=True)
def _workstation_headroom_is_roomy(monkeypatch):
    """Workstation admission reads a roomy fixed machine instead of the test runner's own load."""
    from scripts.hive import headroom

    measure = headroom.measure

    def roomy(now_ms, proc=None, previous=None):
        if proc is not None:
            return measure(now_ms, proc, previous)
        return {
            "cpus": 1000,
            "load5": 0.0,
            "available_mb": 10**7,
            "total_mb": 10**7,
            "measured_at": now_ms,
        }

    monkeypatch.setattr(headroom, "measure", roomy)


@pytest.fixture(autouse=True)
def _event_offers_read_free_account_seats(monkeypatch: pytest.MonkeyPatch) -> None:
    """Event offer seat checks read one free Claude and one free Codex seat instead of the runner's empty quota; the
    offer quota tests import the real reader at collection, before this stub applies, and set their own rows."""
    from scripts.swarm import capacity, offer_quota

    rows = (
        capacity.Account("claude", "claude-free", "OPEN", 0, None, 90, 6),
        capacity.Account("codex", "codex-free", "OPEN", 0, None, 90, 6),
    )

    def free(environ: dict[str, str], now: float, refresh: bool = False, redis: Any = None) -> list[capacity.Account]:
        return list(rows)

    monkeypatch.setattr(offer_quota, "accounts", free)


@pytest.fixture(autouse=True)
def _codex_resumes_find_their_rollout(request, monkeypatch):
    """A fake Codex resume finds its rollout unless the test is marked codex_rollouts."""
    if request.node.get_closest_marker("codex_rollouts"):
        return
    from scripts.profiles import render

    monkeypatch.setattr(render, "has_codex_rollout", lambda name, overlays, conversation_id: True)


@pytest.fixture(autouse=True)
def _tool_deps_never_read_the_real_checkout(tmp_path, monkeypatch):
    from scripts import tool_deps

    monkeypatch.setattr(tool_deps, "SOURCE", tmp_path / "tool-source")


@pytest.fixture(autouse=True)
def _swarm_snapshot_job_runs_inline(request, monkeypatch):
    from scripts.swarm import snapshot_job

    if not getattr(request.module, "SNAPSHOT_SPAWN", False):
        run = snapshot_job.run
        monkeypatch.setattr(
            snapshot_job, "start", lambda store, slug, now, environ: bool(run(store, slug, now, environ))
        )


@pytest.fixture(autouse=True)
def _swarm_master_launch_runs_inline(request: Any, monkeypatch: Any) -> None:
    from scripts.swarm import master_tick_launch, tick

    if not getattr(request.module, "MASTER_TICK_SPAWN", False):
        monkeypatch.setattr(master_tick_launch, "start", lambda *args, **force: tick._master(*args, **force))


@pytest.fixture(autouse=True)
def _swarm_seat_launch_runs_inline(request: Any, monkeypatch: Any) -> None:
    from scripts.swarm import seat_launch

    if not getattr(request.module, "SEAT_LAUNCH_SPAWN", False):
        monkeypatch.setattr(seat_launch, "start", lambda *args: [seat_launch.place(*args)])


@pytest.fixture(autouse=True)
def _swarm_refresh_job_never_spawns(request, monkeypatch):
    from scripts.swarm import refresh_job

    if not getattr(request.module, "REFRESH_SPAWN", False):
        monkeypatch.setattr(refresh_job, "spawn", lambda slug: None)


@pytest.fixture(autouse=True)
def _delivery_jobs_never_spawn(request: Any, monkeypatch: Any) -> None:
    from scripts.swarm import delivery_week, hold_expiry

    if not getattr(request.module, "DELIVERY_SPAWN", False):
        monkeypatch.setattr(delivery_week, "_spawn", lambda repo: None)
        monkeypatch.setattr(hold_expiry, "_spawn", lambda repo: None)


@pytest.fixture(autouse=True)
def _knowledge_warm_job_never_starts(request, monkeypatch):
    from scripts.ledger_knowledge import warm_job

    if not getattr(request.module, "KNOWLEDGE_WARM_JOB", False):
        monkeypatch.setattr(warm_job, "start", lambda slug, environ: False)


@pytest.fixture(autouse=True)
def _ci_speed_offline(request, monkeypatch):
    from scripts.swarm import ci_speed

    if not getattr(request.module, "CI_SPEED_READ", False):
        monkeypatch.setattr(ci_speed, "read_runs", lambda *args, **kwargs: [])


@pytest.fixture(autouse=True)
def _github_status_offline(request, monkeypatch):
    from scripts.doctor import github_status

    if not getattr(request.module, "GITHUB_STATUS_READ", False):
        monkeypatch.setattr(github_status, "_fetch", lambda url: b'{"incidents": []}')


@pytest.fixture
def tick_github() -> Iterator[Mock]:
    from contextlib import ExitStack

    from scripts.swarm import github_reads

    fake = Mock()
    with ExitStack() as stack:
        for name in ("rest", "snapshot", "conditional_pages", "job_log", "run"):
            boundary = stack.enter_context(
                patch.object(github_reads, name, side_effect=FileNotFoundError("GitHub is offline in tick tests"))
            )
            fake.attach_mock(boundary, name)
        yield fake


@pytest.fixture(autouse=True)
def _task_sizing_offline(monkeypatch):
    from hooks.classifier import ClassifierUnavailable
    from scripts.swarm import difficulty

    def unavailable(*args, **kwargs):
        raise ClassifierUnavailable("classifier disabled in unit tests")

    monkeypatch.setattr(difficulty, "decide", unavailable)


@pytest.fixture(autouse=True)
def _profile_pick_offline(monkeypatch):
    from hooks.classifier import Answer, DecisionResult
    from scripts.swarm import profile_choice

    def engineer(*args, **kwargs):
        return DecisionResult({"responsibility": Answer("choice", choice="engineer", confidence=1.0)}, "unit-test")

    monkeypatch.setattr(profile_choice, "decide", engineer)


@pytest.fixture(autouse=True)
def _ledger_duplicates_offline(monkeypatch):
    from hooks.classifier import ClassifierUnavailable
    from scripts.swarm_ledger import ledger_duplicates, ledger_task_duplicates

    def unavailable(*args, **kwargs):
        raise ClassifierUnavailable("classifier disabled in unit tests")

    monkeypatch.setattr(ledger_duplicates, "decide", unavailable)
    child = (sys.executable, "-m", "tests.swarm_ledger.duplicate_child", '[[], "unavailable", 0]')
    monkeypatch.setattr(ledger_task_duplicates, "CHILD", child)


@pytest.fixture
def mock_env():
    """Provide a clean environment for tests."""
    env = {
        "CLAUDE_HOOK_LOG_ENABLED": "true",
        "CLAUDE_HOOK_LOG_FILE": "/tmp/test-hooks.log",
    }
    with patch.dict(os.environ, env, clear=False):
        yield env


@pytest.fixture
def tmp_log_file(tmp_path):
    """Provide a temporary log file path."""
    return tmp_path / "test.log"


@pytest.fixture
def sample_transcript_entry():
    """A sample transcript JSONL entry."""
    return {
        "type": "user",
        "message": {"content": [{"type": "text", "text": "Hello Claude"}]},
        "timestamp": "2026-01-15T10:00:00Z",
        "uuid": "test-uuid-001",
    }


@pytest.fixture
def sample_tool_use_event():
    """A sample PreToolUse hook event."""
    return {
        "session_id": "test-session",
        "tool_name": "Write",
        "tool_input": {"file_path": "/tmp/test.txt", "content": "hello"},
    }


@pytest.fixture(autouse=True)
def _first_read_gate_offline(
    _isolate_real_user_paths: None, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    if request.path.parent == Path(__file__).parent / "gates":
        monkeypatch.setenv("AGENTIHOOKS_GATE_FIRST_READ", "off")


@pytest.fixture(autouse=True)
def _standing_entries_never_end_with_the_calendar(monkeypatch: pytest.MonkeyPatch) -> None:
    """Count the end of canon notes, register rules and shipped conditions from the year 2100, so a test turns red on
    no calendar day; a test of the end sets the real ship day back."""
    from scripts import ttl

    monkeypatch.setattr(ttl, "STANDING_SHIPPED_AT_MS", 4_102_444_800_000)


@pytest.fixture(autouse=True)
def _package_conditions_offline(tmp_path, monkeypatch):
    from hooks.context import conditions

    real_layers = conditions.layer_dirs

    def isolated_layers(state, cwd=None):
        layers, probed = real_layers(state, cwd)
        return [
            (source, tmp_path / "package-conditions" if source == "package" else path) for source, path in layers
        ], probed

    monkeypatch.setattr(conditions, "layer_dirs", isolated_layers)


@pytest.fixture(autouse=True)
def _real_daemon_hive_id() -> None:
    """Rebind the hive daemon's hive_id to the real one, which a first import under a stub may have captured."""
    if "scripts.hive.daemon" in sys.modules:
        from scripts.hive import daemon
        from scripts.swarm import commands

        daemon.hive_id = commands.hive_id
