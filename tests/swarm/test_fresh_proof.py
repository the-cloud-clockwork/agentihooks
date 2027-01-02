"""A fix is done only when a session started after its release shows its registered check, recorded by code."""

import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager, nullcontext
from importlib import import_module
from io import BytesIO
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest.mock import Mock, patch

import pytest

from scripts.feature_checks import loaded_modules
from scripts.feature_checks.register import Register
from scripts.swarm import fresh_proof, lab_start_check, ledger_events
from scripts.swarm_ledger import ledger_tasks
from scripts.tick import registry as tick_registry
from tests.swarm.hold_discovery import tracked
from tests.swarm.test_hive_image_commit import clone as clone

READ_PULL = ledger_events.view
READ_PULLS = ledger_events.views
SEAT_LAUNCH_SPAWN = True
FEATURE = "swarm-fix-fresh-session-proof"
TEST_PACKAGES = {"pytest", "mutmut", "libcst", "coverage"}
ON_TEST_PACKAGES = ("scripts.ci_mutation.", "scripts.ci_lab.", "scripts.ci_leg_evidence")
ASK_FOR_COVERAGE = {"coverage-loss-named", "coverage-beside-red-shard"}
PR = "https://github.com/o/r/pull/12"


def git(root: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True)
    return done.stdout.strip()


@pytest.fixture
def source(tmp_path: Path) -> Path:
    root = tmp_path / "src"
    root.mkdir()
    git(root, "init", "-q", "-b", "dev")
    git(root, "config", "user.email", "t@example.com")
    git(root, "config", "user.name", "t")
    git(root, "remote", "add", "origin", "https://github.com/O/r.git")
    (root / "f").write_text("x")
    git(root, "add", "f")
    git(root, "commit", "-q", "-m", "Repair the receipt rule (#12)")
    return root


def redis() -> Any:
    from tests.store_double import StoreDouble

    return StoreDouble()


def fix(**fields: Any) -> dict[str, Any]:
    return {"id": "t1", "change": "fix", "repairs": "x", "fresh_check": "fresh-receipt-rule", "pr_url": PR, **fields}


def published(root: Path) -> int:
    found = fresh_proof.runtime(root)
    assert found is not None
    return found.published_ms


def failing(checks: Mapping[str, Callable[[], bool]]) -> dict[str, str]:
    found = {}
    for name, check in checks.items():
        try:
            answer = repr(check())
        except Exception as error:
            answer = repr(error)
        if answer != "True":
            found[name] = answer
    return found


@pytest.mark.feature("swarm-fix-fresh-session-proof")
def test_every_failing_check_is_named_past_one_that_raises() -> None:
    checks = {"raises": Mock(side_effect=KeyError("gone")), "passes": lambda: True, "refuses": lambda: False}
    assert failing(checks) == {"raises": "KeyError('gone')", "refuses": "False"}
    assert fresh_proof.CHECKS


def with_delivery_sections(
    home: Path, bundle: Path, told: dict[str, Any] | None = None, declared: tuple[str, ...] = ("0", "2")
) -> Path:
    from tests.feature_checks.test_landed_change_checks import with_development_sections

    return with_development_sections(
        home,
        bundle,
        told,
        declared,
        manifesto="DELIVERY-REQUIREMENTS-MANIFESTO",
        document="delivery",
        numbers=("0", "2"),
    )


@pytest.mark.feature("bundle-delivery-named")
@pytest.mark.parametrize(
    ("told", "declared", "holds"),
    [
        (None, ("0", "2"), True),
        ({"digest": "", "triggers": ["edit+write"]}, ("0", "2"), True),
        ({"digest": "", "triggers": []}, ("0", "2"), False),
        ({"digest": "d" * 401, "triggers": []}, ("0", "2"), False),
        (None, ("0",), False),
        (None, (), False),
    ],
    ids=["digests", "trigger", "neither", "too-long", "one-undeclared", "none-declared"],
)
def test_delivery_sections_are_declared_even_when_loaded_on_demand(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    told: dict[str, Any] | None,
    declared: tuple[str, ...],
    holds: bool,
) -> None:
    from tests.feature_checks.test_landed_fix_checks import loaded
    from tests.test_bundle_digests import digested_home

    check = fresh_proof.CHECKS["bundle-delivery-named"]
    bundle = tmp_path / "bundle"
    loaded(monkeypatch, bundle)
    home = with_delivery_sections(digested_home(tmp_path / "homes", bundle), bundle, told, declared)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    record = json.loads((home / "doctrine/index.json").read_text())
    assert all(row["place"] == "demand" for row in record["docs"])
    assert check() is holds


@pytest.mark.feature("bundle-delivery-named")
def test_delivery_check_refuses_a_home_without_its_manifesto(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.feature_checks.test_landed_change_checks import with_development_sections
    from tests.feature_checks.test_landed_fix_checks import loaded
    from tests.test_bundle_digests import digested_home

    bundle = tmp_path / "bundle"
    loaded(monkeypatch, bundle)
    home = with_development_sections(digested_home(tmp_path / "homes", bundle), bundle)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    assert fresh_proof.CHECKS["bundle-development-named"]()
    assert not fresh_proof.CHECKS["bundle-delivery-named"]()


@pytest.fixture
def registering_code(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks.context import enforcement, profile_chain
    from scripts.feature_checks import (
        chart_refuses_redis,
        controller_herdr_copy,
        hive_image_claude,
        hive_image_users,
        jetstream_backup_scheduler,
        ledger_bytecode,
        ledger_light_imports,
        pages_from_home,
        release_tag_newest,
    )
    from scripts.hive import headroom, hive_state, join_report, master_services, registry
    from scripts.scheduler.lease import Holder
    from scripts.swarm import merge_queue, seat_words_smoke
    from scripts.swarm import store as stores
    from scripts.swarm.commands import hive_id
    from tests.deployment.test_swarm_chart_backup import backup_render
    from tests.feature_checks.test_landed_change_checks import with_development_sections
    from tests.feature_checks.test_landed_fix_checks import EXPERTS, with_browser_table, with_send_script
    from tests.feature_checks.test_linux_tool_servers_native import BROWSER, WINDOWS, with_tool_servers
    from tests.scheduler.test_holder_check import dispatched
    from tests.swarm.test_chart_old_volume import ASKS
    from tests.swarm.test_chart_refuses_redis import helm as published_chart
    from tests.swarm.test_chart_store_every_part import told_everywhere
    from tests.swarm.test_fresh_checks import (
        RUNNER_TABLE,
        progress_email_bundle,
        review_keyword_guard,
        runner_settings,
        starvation_store,
    )
    from tests.swarm.test_lab_start_check import pod
    from tests.swarm.test_progress_email_any_machine_check import with_due_check
    from tests.swarm.test_progress_email_doc_copy_check import with_doc_copy
    from tests.swarm.test_progress_email_store_check import with_email_skill
    from tests.swarm.test_waiting_fix_checks import with_gws
    from tests.test_browser_rules_check import with_browser_guard, with_browser_rule
    from tests.test_bundle_codex_version_check import with_codex_check
    from tests.test_bundle_digests import digested_home
    from tests.test_bundle_rules_guard import loaded_bundle
    from tests.test_dev_push_at_home_check import HOME, github
    from tests.test_entry_light_imports import past_mutmut
    from tests.test_floors_whole_check import with_whole_floors
    from tests.test_google_secret_skipped_check import SKIPS, bundle
    from tests.test_ledger_bytecode import starting
    from tests.test_operator_words_check import with_operator_rules
    from tests.test_overlay_skills_check import with_worn_overlay
    from tests.test_pages_from_home_check import public
    from tests.test_plain_profile_check import with_plain_profile
    from tests.test_release_tag_newest_check import public as released
    from tests.test_role_texts_limit_check import with_numbered_master

    state = with_due_check(with_doc_copy(with_email_skill(progress_email_bundle(tmp_path / "bundle"))))
    loaded_bundle(tmp_path / "bundle")
    from tests.swarm.test_bundle_cancelled_promotion_check import bundle as promotion_bundle

    promotion_bundle(tmp_path / "bundle")
    with_browser_guard(tmp_path / "bundle")
    review_keyword_guard(tmp_path / "bundle")
    bundle(tmp_path / "bundle", SKIPS)
    with_codex_check(monkeypatch, tmp_path / "bundle")
    with_gws(tmp_path / "bundle")
    (tmp_path / "bundle/manifestos").mkdir()
    (tmp_path / "bundle/manifestos/ANTON-PLATFORM-SETUP.md").write_text(RUNNER_TABLE)
    with_plain_profile(tmp_path / "bundle")
    with_tool_servers(tmp_path / "bundle", {"playwright-cmd": BROWSER, "windows-only": WINDOWS})
    with_worn_overlay(tmp_path / "bundle")
    with_send_script(tmp_path / "bundle")
    with_browser_table(tmp_path / "bundle")
    with_whole_floors(tmp_path / "bundle")
    with_numbered_master(tmp_path / "bundle")
    home = with_browser_rule(
        with_operator_rules(digested_home(tmp_path / "homes", tmp_path / "bundle"), protections=EXPERTS)
    )
    home = with_delivery_sections(with_development_sections(home, tmp_path / "bundle"), tmp_path / "bundle")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    swarm = starvation_store([23] * 5)
    rounds = swarm.redis
    dispatched(swarm, "probe", Holder("vm", "master@probe"))
    played = [{"kind": kind, "passed": True} for kind in seat_words_smoke.KINDS]
    live = {"code": seat_words_smoke.digest(), "at": 1, "passed": True, "runs": played}
    rounds.set(swarm.key("probe", seat_words_smoke.KEY), json.dumps(live))
    rounds.hset(join_report.key(hive_id()), "e0", json.dumps({"execution_id": "e0"}))
    registry.beat(rounds, "hive-ab23", {"heartbeat_at": int(time.time() * 1000), "version": "2.17.1582"})
    hive_state.indexed(rounds, "hive-ab23", True)
    which = shutil.which
    monkeypatch.setenv(master_services.SERVICES_ENV, "gws")
    monkeypatch.setattr(
        shutil, "which", lambda name, **asked: "/usr/local/bin/gws" if name == "gws" else which(name, **asked)
    )
    node = {"cpus": 8, "load5": 1.0, "available_mb": 9000, "total_mb": 16000, "pending": 0}
    reading = {**node, "sessions": {"claude": [""]}, "measured_at": int(time.time() * 1000)}
    rounds.set(headroom.key("hive-ab23"), json.dumps(reading))
    monkeypatch.setattr(profile_chain, "read_state", lambda: state)
    renewal_machine = registry.names.fresh(set())
    monkeypatch.setattr("scripts.codex_authority.configured", lambda: renewal_machine)
    monkeypatch.setattr("scripts.codex_authority.machine", lambda: renewal_machine)
    monkeypatch.setenv("AGENTIHOOKS_AICODE_TOKEN_REFRESH", "true")
    monkeypatch.setattr(stores, "redis_client", lambda environ=None: rounds)
    settings, jobs, changelog = runner_settings(), github([HOME]), github([HOME], workflow="changelog.yml")

    def rest(path: str, run: Any) -> Any:
        of_changelog = "/changelog.yml/" in path or "/runs/9/" in path
        return (changelog if of_changelog else jobs if "/actions/" in path else settings)(path, run)

    monkeypatch.setattr(merge_queue, "rest", rest)
    monkeypatch.setattr(ledger_events, "view", READ_PULL)
    monkeypatch.setattr(lab_start_check, "pods", lambda: [pod()])
    monkeypatch.setattr(pages_from_home, "read", public())
    monkeypatch.setattr(release_tag_newest, "opened", released())
    dockerfile = Path(__file__).resolve().parents[2] / "Dockerfile"
    monkeypatch.setattr(controller_herdr_copy, "read", lambda url: dockerfile.read_text())
    monkeypatch.setattr(ledger_light_imports, "FIRST_REQUEST", past_mutmut(ledger_light_imports.FIRST_REQUEST))
    monkeypatch.setattr(ledger_bytecode, "fresh", starting(tmp_path / "bytecode", kept=True))
    chart = published_chart(plain=told_everywhere(ASKS))
    monkeypatch.setattr(chart_refuses_redis, "helm", lambda *command: chart(["helm", *command]))
    monkeypatch.setattr(jetstream_backup_scheduler, "helm", backup_render)
    (tmp_path / "claude").write_bytes(hive_image_claude.MODEL)
    for name in ("LOCK", "CLAUDE"):
        monkeypatch.setattr(hive_image_claude, name, tmp_path / "claude")
    uid, gid, home = hive_image_users.MASTER
    accounts = Mock()
    accounts.getpwnam.return_value = Mock(pw_uid=uid, pw_gid=gid, pw_dir=home)
    accounts.getpwuid.return_value = Mock(pw_dir=os.environ["HOME"])
    monkeypatch.setattr(hive_image_users, "pwd", accounts)
    start = Path(__file__).resolve().parents[2] / "deploy/worker/start.sh"
    monkeypatch.setattr(hive_image_users, "START", start)
    monkeypatch.setattr(
        enforcement,
        "load_all_enforcements",
        lambda: [
            {"id": "bundle-how-we-work", "message": "The swarm is open, at least 30 agents."},
            {"id": "bundle-setup", "type": "section", "section": "ANTON-PLATFORM-SETUP#preamble", "message": "Setup."},
        ],
    )


def refers(value: Any) -> str:
    """The module a value of a module's namespace is, or was defined in."""
    name = value.__name__ if isinstance(value, ModuleType) else getattr(value, "__module__", None)
    return name if isinstance(name, str) else ""


def holding_test_packages() -> set[str]:
    """The loaded modules of ours that took something from a test package, themselves or through one another. A package
    takes nothing from a module of its own just by holding it. A bare number names no origin, so every module of the CI
    code that builds on those packages counts."""
    ours = {name: module for name, module in sys.modules.copy().items() if name.startswith(("scripts.", "hooks."))}
    taken = {
        name: {
            source
            for key, value in list(vars(module).items())
            if (source := refers(value)) != f"{name}.{key}" and not key.startswith(("_mutmut_", "MutantDict"))
        }
        for name, module in ours.items()
    }
    held: set[str] = set()
    while more := {
        name
        for name, sources in taken.items()
        if name not in held and any(source in held or source.partition(".")[0] in TEST_PACKAGES for source in sources)
    }:
        held |= more
    return held | {name for name in ours if name.startswith(ON_TEST_PACKAGES)}


@contextmanager
def without_test_packages() -> Generator[None]:
    """Hide test packages with their consumers, lending tick registrations only while their provider modules stay loaded.
    The copy a mutation run tests keeps mutmut, which the header of every changed file loads."""
    hidden = TEST_PACKAGES - {"mutmut"} if "MUTANT_UNDER_TEST" in os.environ else TEST_PACKAGES
    tick_registry.steps()
    aside = {name: name.rpartition(".") for name in holding_test_packages()}
    spaces = {parent: vars(sys.modules[parent]) for parent, _, _ in aside.values()}
    kept = {parent: dict(space) for parent, space in spaces.items()}
    packages = {name for name in sys.modules if name.partition(".")[0] in hidden} | hidden
    registry = tick_registry.Registry()
    for module in tick_registry.registry._providers:
        registry.require(module)
    for step, origin in zip(tick_registry.registry._steps, tick_registry.registry._origins, strict=True):
        if origin not in aside:
            registry.register(step, origin)
    with patch.object(tick_registry, "registry", registry), loaded_modules.lent(dict.fromkeys(packages)):
        for name, (parent, _, own) in aside.items():
            spaces[parent].pop(own, None)
            del sys.modules[name]
        try:
            yield
        finally:
            for parent, space in spaces.items():
                space.update(kept[parent])


def unmutated(root: Path, folder: Path) -> Path:
    """This tree without the changes of a mutation run: the tree itself, the one beside GitHub's mutated copy, or its
    commit written to folder, since the lab mutates a tree of its own in place."""
    if "MUTANT_UNDER_TEST" not in os.environ or root.name == "mutants":
        return tracked(root / "scripts", root).parent
    packed = subprocess.run(["git", "-C", str(root), "archive", "HEAD"], capture_output=True, check=True).stdout
    with tarfile.open(fileobj=BytesIO(packed)) as archive:
        archive.extractall(folder, filter="data")
    return folder


@pytest.mark.feature("swarm-fix-fresh-session-proof")
def test_a_tree_mutated_in_place_is_read_from_its_commit(
    monkeypatch: pytest.MonkeyPatch, source: Path, tmp_path: Path
) -> None:
    (source / "f").write_text("mutated")
    monkeypatch.delenv("MUTANT_UNDER_TEST", raising=False)
    assert unmutated(source, tmp_path / "plain") == source
    monkeypatch.setenv("MUTANT_UNDER_TEST", "stats")
    assert (unmutated(source, tmp_path / "plain") / "f").read_text() == "x"


LOADED = f"""
import sys

sys.modules.update(dict.fromkeys({sorted(TEST_PACKAGES)}))
from scripts.feature_checks.register import Register

for name in (checks := Register()):
    try:
        checks[name]
    except Exception as error:
        print(name, repr(error))
print(len(checks))
"""


@pytest.mark.feature("swarm-fix-fresh-session-proof")
def test_every_registered_check_loads_in_a_process_without_the_test_packages(tmp_path: Path) -> None:
    plain = unmutated(Path(__file__).resolve().parents[2], tmp_path / "plain")
    done = subprocess.run([sys.executable, "-c", LOADED], cwd=plain, capture_output=True, text=True, timeout=120)
    assert done.stdout == f"{len(Register())}\n", done.stderr


@pytest.mark.feature("swarm-fix-fresh-session-proof")
@pytest.mark.parametrize("module", ["scripts.ci_mutation.runner", "scripts.ci_lab.pricing"])
def test_a_check_that_needs_a_test_package_is_named_though_its_code_was_loaded_with_it(module: str) -> None:
    loaded = import_module(module)

    def needs() -> bool:
        return import_module(module) is not None

    with without_test_packages():
        assert "pytest" in failing({"needs": needs})["needs"]
    assert failing({"needs": needs}) == {}
    assert sys.modules[module] is loaded


@pytest.mark.feature("swarm-fix-fresh-session-proof")
def test_a_real_mutation_package_import_is_still_hidden(monkeypatch: pytest.MonkeyPatch) -> None:
    module = ModuleType("scripts.requires_mutmut")
    instrumentation = ModuleType("mutmut.mutation.trampoline")
    monkeypatch.setattr(module, "_mutmut_mutated", instrumentation, raising=False)
    monkeypatch.setattr(module, "MutantDict", instrumentation, raising=False)
    monkeypatch.setitem(sys.modules, module.__name__, module)
    assert module.__name__ not in holding_test_packages()
    monkeypatch.setattr(module, "required", instrumentation, raising=False)
    assert module.__name__ in holding_test_packages()


@pytest.mark.feature("swarm-fix-fresh-session-proof")
@pytest.mark.parametrize(
    ("generated", "origin"),
    [
        ("_mutmut_mutated", "mutmut.mutation.trampoline"),
        ("_mutmut_Config", "mutmut.configuration"),
        ("_mutmut_package", "mutmut"),
    ],
)
def test_tick_step_imports_stay_isolated_when_mutation_instrumentation_is_hidden(
    monkeypatch: pytest.MonkeyPatch, generated: str, origin: str
) -> None:
    from scripts.tick.steps import agents

    monkeypatch.setattr(agents, generated, ModuleType(origin), raising=False)
    before = tick_registry.steps()
    assert "scripts.tick.steps.agents" not in holding_test_packages()
    for _ in range(2):
        with without_test_packages():
            assert tuple(step.name for step in tick_registry.steps()) == tuple(step.name for step in before)
    assert tick_registry.steps() == before


@pytest.mark.feature("swarm-fix-fresh-session-proof")
@pytest.mark.parametrize(("switch", "hidden"), [("stats", False), ("", False), (None, True)])
def test_only_the_copy_a_mutation_run_tests_keeps_the_package_its_changed_files_load(
    monkeypatch: pytest.MonkeyPatch, switch: str | None, hidden: bool
) -> None:
    monkeypatch.delenv("MUTANT_UNDER_TEST", raising=False)
    if switch is not None:
        monkeypatch.setenv("MUTANT_UNDER_TEST", switch)

    def needs(package: str) -> Callable[[], bool]:
        return lambda: import_module(package) is not None

    with without_test_packages():
        refused = failing({package: needs(package) for package in sorted(TEST_PACKAGES)})
    assert set(refused) == (TEST_PACKAGES if hidden else TEST_PACKAGES - {"mutmut"})


@pytest.mark.feature("swarm-fix-fresh-session-proof")
@pytest.mark.usefixtures("registering_code")
@pytest.mark.parametrize("name", sorted(fresh_proof.CHECKS))
def test_every_registered_check_passes_on_the_code_that_registers_it(
    name: str, capfd: pytest.CaptureFixture[str], request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    if name == "engineer-home-disclosure":
        from tests.feature_checks.test_engineer_home_disclosure import with_engineer_home

        home = with_engineer_home(request.getfixturevalue("tmp_path") / "engineer", "claude")
        monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    if name == "hive-beat-no-claude":
        from tests.hive.test_beat_no_claude_check import watching

        watching(monkeypatch)
    if name == "hive-image-names-commit":
        monkeypatch.setattr(fresh_proof, "SOURCE", request.getfixturevalue("clone"))
    if name == "codex-shows-his-status-line":
        from tests.codex_status_line import in_codex

        in_codex(monkeypatch, request.getfixturevalue("tmp_path") / "codex")
    if name == "hive-status-survives-refused-cache":
        monkeypatch.setattr(ledger_events, "views", READ_PULLS)
    started = time.monotonic()
    with nullcontext() if name in ASK_FOR_COVERAGE else without_test_packages():
        found = failing({name: lambda: fresh_proof.CHECKS[name]()})
    with capfd.disabled():
        print(f"fresh check {name} took {time.monotonic() - started:.2f} s", file=sys.stderr)
    assert found == {}


@pytest.mark.feature("lab-posts-gate-required")
def test_the_missing_promotion_delivery_refusal_has_its_own_fresh_session_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.feature_checks import lab_names_missing_delivery

    check = fresh_proof.CHECKS["lab-names-missing-delivery"]
    assert check is lab_names_missing_delivery.check
    assert check()
    monkeypatch.setattr("scripts.ci_lab.release_gate.flagged", lambda *args: True)
    assert not check()


@pytest.mark.feature("inbox-wake-record-ends")
def test_wake_record_check_refuses_retained_closed_records(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import inbox_wake_records
    from scripts.hub.inbox_wake import InboxWake

    assert inbox_wake_records.ended()
    monkeypatch.setattr(InboxWake, "_end_wake", lambda *args: None)
    assert not inbox_wake_records.ended()


@pytest.mark.feature("swarm-fix-fresh-session-proof")
@pytest.mark.parametrize("fault", ["unrecorded", "room-counted"])
def test_slave_placement_check_rejects_broken_refusal_recording(monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    from scripts.swarm_v2 import slave_seats

    if fault == "unrecorded":
        monkeypatch.setattr(slave_seats, "launch", lambda *args: "no live hive takes slave")
    else:
        monkeypatch.setattr(slave_seats.seat_spawn, "room_refused", lambda error: False)
    assert not fresh_proof.CHECKS["slave-placement-refusal"]()


@pytest.mark.feature("swarm-fix-fresh-session-proof")
@pytest.mark.parametrize("fault", ["crash", "wrong-default", "keeps-fable", "silent"])
def test_fable_swarm_check_rejects_broken_fallback(monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    from scripts import claude_quota_balancer as quota

    original = quota.model_launch_args

    def broken(args: list[str], account: str, environ: dict[str, str]) -> list[str]:
        if fault == "crash":
            raise RuntimeError("missing swarm")
        if fault == "wrong-default":
            return ["--resume", "--model", "opus"]
        if fault == "keeps-fable":
            return args
        from contextlib import redirect_stderr
        from io import StringIO

        with redirect_stderr(StringIO()):
            return original(args, account, environ)

    monkeypatch.setattr(quota, "model_launch_args", broken)
    assert not fresh_proof._observe("fable-swarm-launch")


@pytest.mark.feature("ledger-load-shard-ratio-grade")
def test_the_load_shard_check_detects_per_shard_rejection_and_an_ignored_slowdown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts import ci_load_ratio

    check = fresh_proof.CHECKS["load-shard-median-ratio"]
    assert check()
    monkeypatch.setattr(ci_load_ratio, "grade", lambda ratios, bound: ["red"] if max(ratios) > bound else [])
    assert not check()
    monkeypatch.setattr(ci_load_ratio, "grade", lambda ratios, bound: [])
    assert not check()


@pytest.mark.feature("hive-rollout-start-probe")
def test_the_hive_start_probe_check_fails_once_a_first_reading_marks_the_lease_for_good(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.hive import rollout

    check = fresh_proof.CHECKS["hive-rollout-start-probe"]
    assert check() is True

    def lasting(*args: Any) -> None:
        raise rollout.ProbeFailed(rollout.PROBE_FAILED)

    monkeypatch.setattr(rollout, "start_probe", lasting)
    assert check() is False


@pytest.mark.feature("swarm-fix-hold-metric-expiry")
@pytest.mark.parametrize("fault", ["old baseline kept", "landings not measured"])
def test_the_hold_check_fails_once_a_changed_number_or_a_window_of_landings_is_ignored(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from scripts.swarm import delivery_week, hold_expiry

    check = fresh_proof.CHECKS["hold-expiry-verdict"]
    assert check() is True
    if fault == "old baseline kept":
        monkeypatch.setattr(hold_expiry, "watched", lambda redis, spec: hold_expiry.state(redis, spec.name))
    else:
        monkeypatch.setattr(delivery_week, "red_per_landing", lambda *args: None)
    assert check() is False


@pytest.mark.feature("branch-lanes-checkout-imports")
def test_the_branch_lanes_check_fails_once_a_module_the_grader_imports_leaves_the_checkout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts import ci_checkout_imports

    source = fresh_proof.SOURCE
    check = fresh_proof.CHECKS["branch-lanes-checkout-imports"]
    for path in {ci_checkout_imports.WORKFLOW, *ci_checkout_imports.imported(source)}:
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text((source / path).read_text())
    monkeypatch.setattr(fresh_proof, "SOURCE", tmp_path)
    assert check() is True

    workflow = tmp_path / ci_checkout_imports.WORKFLOW
    workflow.write_text(workflow.read_text().replace("/scripts/ci_runner_trust.py\n", "\n"))
    assert check() is False


@pytest.mark.feature("fast-to-dev-gate-at-main")
@pytest.mark.parametrize("text", ["manifestos/CI-MANIFESTO.md", "rules/delivery-tiers.md"])
def test_the_fast_to_dev_check_fails_once_the_rule_or_its_derivation_is_gone(tmp_path: Path, text: str) -> None:
    shipped = fresh_proof.SOURCE / "profiles" / "package"
    for name in ("manifestos/CI-MANIFESTO.md", "rules/delivery-tiers.md"):
        (tmp_path / name).parent.mkdir()
        (tmp_path / name).write_text((shipped / name).read_text())
    assert fresh_proof.fast_to_dev(tmp_path) is True

    (tmp_path / text).write_text((tmp_path / text).read_text().replace("Fast to dev, gate at main", "Another rule"))
    assert fresh_proof.fast_to_dev(tmp_path) is False


@pytest.mark.feature("metrics-report-process")
@pytest.mark.parametrize("broken", ["inline", "no_rows", "no_handoff"])
def test_the_metrics_fresh_check_rejects_a_lost_process_or_parent_write(
    monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    from scripts.feature_checks.registered import metrics_report_process
    from scripts.swarm import metrics_process, stage_detector
    from scripts.tick.steps import report

    check = fresh_proof.CHECKS["metrics-report-process"]
    assert check is metrics_report_process.check
    assert check()
    if broken == "inline":
        monkeypatch.setattr(
            metrics_process,
            "report",
            lambda rows, tasks, at, window, ready, **kw: stage_detector.report(rows, tasks, at, window, ready),
        )
    elif broken == "no_rows":
        monkeypatch.setattr(stage_detector.stages, "stage_rows", lambda *args: [])
    else:
        monkeypatch.setattr(report, "_metrics", lambda *args: [])
    assert not check()


@pytest.mark.feature("quota-single-bounded-reading")
def test_the_quota_fresh_check_rejects_a_step_that_reads_its_inputs_twice(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.tick import quota_path

    check = fresh_proof.CHECKS["quota-pass-recovery"]
    assert check()
    once = quota_path.gather_by

    def twice(*args: Any) -> dict[str, Any]:
        once(*args)
        return once(*args)

    monkeypatch.setattr(quota_path, "gather_by", twice)
    assert not check()


@pytest.mark.feature("swarm-fix-fresh-session-proof")
def test_the_ledger_life_check_passes_in_a_bare_session_process(tmp_path: Path) -> None:
    code = "from scripts.swarm import fresh_proof; print(fresh_proof.CHECKS['ledger-life-leftovers']())"
    env = {**os.environ, "HOME": str(tmp_path), "AGENTIHOOKS_HOME": str(tmp_path), "LEDGER_DIR": str(tmp_path / "real")}
    done = subprocess.run([sys.executable, "-c", code], cwd=fresh_proof.SOURCE, env=env, capture_output=True, text=True)
    assert done.stdout.splitlines()[-1:] == ["True"], done.stderr
    assert not (tmp_path / "real").exists()


@pytest.mark.feature("swarm-fix-fresh-session-proof")
def test_the_ledger_life_check_fails_once_either_repair_is_gone_and_leaves_the_live_log_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from hooks.context import keep_going
    from scripts.swarm_ledger.repository import sqlite

    live = Mock()
    monkeypatch.setattr("hooks.common.log", live)
    assert fresh_proof._observe("ledger-life-leftovers") is True
    live.assert_not_called()

    old = {key: None for key in sqlite.SUMMARY_KEYS if key != "created_at"}
    with monkeypatch.context() as reverted:
        reverted.setattr(sqlite.SQLiteLedgerRepository, "summaries", lambda self: [old])
        assert fresh_proof._observe("ledger-life-leftovers") is False
    monkeypatch.setattr(keep_going, "_own_boundary", lambda transcript, offset: True)
    assert fresh_proof._observe("ledger-life-leftovers") is False


@pytest.mark.feature("slave-inbox-reroute")
def test_the_slave_reply_check_fails_once_a_session_name_is_read_as_a_seat(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import naming

    check = fresh_proof.CHECKS["slave-reply-route"]
    assert check()
    monkeypatch.setattr(naming, "NAME_RE", re.compile("(?!)"))
    assert not check()


@pytest.mark.feature("swarm-fix-fresh-session-proof")
def test_only_a_fix_needs_a_receipt_and_it_must_name_a_registered_check() -> None:
    store = redis()
    assert fresh_proof.require(store, "s", {"id": "t1", "change": "feature", "territory": ["scripts/tick"]}) == ""
    assert fresh_proof.require(store, "s", {"id": "t1", "change": "diagnostic"}) == ""
    refusal = fresh_proof.require(store, "s", fix(fresh_check="echo ok"))
    assert "registered fresh session check" in refusal
    assert "echo ok is not registered on dev" in refusal
    assert store.hlen(fresh_proof.PENDING) == 0


@pytest.mark.feature("fix-class-flags-in-task-specs")
def test_the_fresh_checks_command_prints_every_registered_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.swarm_ledger import ledger

    monkeypatch.setitem(fresh_proof.CHECKS, "a-check-added-later", lambda: True)
    args = ledger.build_parser().parse_args(["--slug", "s", "--as", "planner", "fresh-checks"])
    args.handler(args)

    assert capsys.readouterr().out.splitlines() == sorted(fresh_proof.CHECKS)


@pytest.mark.feature("swarm-fix-fresh-session-proof")
def test_closing_a_fix_without_a_receipt_registers_it_pending() -> None:
    store = redis()
    refusal = fresh_proof.require(store, "s", fix())
    assert (
        refusal == "tasks/t1 it waits for a session started after its release to show its fix check fresh-receipt-rule"
    )
    entry = json.loads(store.hget(fresh_proof.PENDING, "s/t1"))
    assert entry == {"slug": "s", "task": "t1", "check": "fresh-receipt-rule", "pr_url": PR}


def report(store: Any, hive: str, *bundles: str) -> None:
    from scripts.hive import config, registry

    registry.register(store, hive, hive, [])
    registry.beat(store, hive, {"heartbeat_at": registry.wall_ms()})
    store.set(f"{registry.key(hive)}:config", json.dumps({"bundle": [f"github.com/{name}" for name in bundles]}))
    assert config.read(store, hive) is not None


@pytest.mark.feature("swarm-fix-fresh-session-proof")
@pytest.mark.parametrize("check", ["fresh-receipt-rule", ""])
@pytest.mark.parametrize("link", [PR, f"https://github.com/O/r/commit/{'a' * 40}"])
def test_a_fix_in_a_repository_no_live_hive_loads_needs_no_receipt(link: str, check: str) -> None:
    store = redis()
    report(store, "one", "o/bundle")
    report(store, "two")
    assert fresh_proof.require(store, "s", fix(pr_url=link, fresh_check=check)) == ""
    assert store.hlen(fresh_proof.PENDING) == 0


@pytest.mark.feature("swarm-fix-fresh-session-proof")
@pytest.mark.parametrize("repo", [fresh_proof.PACKAGE, "o/bundle", "O/Bundle"])
def test_a_fix_in_agentihooks_or_a_bundle_a_live_hive_loads_waits_on_a_service_without_a_bundle(repo: str) -> None:
    store = redis()
    report(store, "one")
    report(store, "two", "o/bundle")
    assert "waits for a session" in fresh_proof.require(store, "s", fix(pr_url=f"https://github.com/{repo}/pull/12"))
    assert store.hlen(fresh_proof.PENDING) == 1


@pytest.mark.feature("swarm-fix-fresh-session-proof")
@pytest.mark.parametrize("unknown", ["no report", "no bundle section", "no live hive"])
def test_a_fix_elsewhere_waits_while_a_live_hive_has_not_said_what_it_loads(unknown: str) -> None:
    from scripts.hive import registry

    store = redis()
    report(store, "one", "o/bundle")
    report(store, "two", "o/bundle")
    key = f"{registry.key('two')}:config"
    if unknown == "no report":
        store.delete(key)
    elif unknown == "no bundle section":
        store.set(key, json.dumps({"profiles": []}))
    else:
        for hive in ("one", "two"):
            registry.beat(store, hive, {"heartbeat_at": 1})
    assert "waits for a session" in fresh_proof.require(store, "s", fix())


@pytest.mark.feature("swarm-fix-fresh-session-proof")
@pytest.mark.parametrize("link", ["", "https://github.com/o/r", "https://example.com/o/r/pull/12"])
def test_a_marked_fix_without_a_readable_landing_link_still_refuses(link: str) -> None:
    store = redis()
    report(store, "one", "o/bundle")
    assert "waits for a session" in fresh_proof.require(store, "s", fix(pr_url=link))
    assert "registered fresh session check" in fresh_proof.require(store, "s", fix(pr_url=link, fresh_check=""))


@pytest.mark.feature("swarm-fix-fresh-session-proof")
def test_the_merge_pass_closes_a_waiting_fix_that_landed_where_no_session_loads_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from scripts.swarm import linked_issues, ready
    from scripts.swarm.store import RedisStore

    def settle(url: str, finished: list[str], rows: Any) -> list[str]:
        return []

    monkeypatch.setattr(linked_issues, "settle", settle)
    store = RedisStore(redis())
    report(store.redis, "one", "o/bundle")
    ledger = Ledger()
    row = {**fix(fresh_check=""), "state": "pr", "awaiting": fresh_proof.FRESH}
    run: Any = SimpleNamespace(store=store, slug="s", ledger=ledger, proof_ends=None)
    closed: set[str] = set()
    ready._close_fresh(run, {"t1": row}, row, closed)
    assert closed == {"t1"}
    assert ledger.writes[0][1]["state"] == "done"


@pytest.mark.feature("swarm-fix-fresh-session-proof")
def test_the_runtime_is_the_source_revision_its_repository_and_when_it_went_live(source: Path) -> None:
    found = fresh_proof.runtime(source)
    assert found is not None
    assert (found.repo, found.revision) == ("o/r", git(source, "rev-parse", "HEAD"))
    assert fresh_proof.contains(source, found, PR)
    assert not fresh_proof.contains(source, found, "https://github.com/o/r/pull/13")
    assert not fresh_proof.contains(source, found, "https://github.com/o/other/pull/12")


@pytest.mark.feature("swarm-fix-fresh-session-proof")
def test_a_checkout_without_a_remote_names_no_runtime(source: Path) -> None:
    git(source, "remote", "remove", "origin")
    assert fresh_proof.runtime(source) is None


@pytest.mark.feature("swarm-fix-fresh-session-proof")
def test_a_fix_pushed_straight_to_dev_gets_its_receipt_by_its_landed_commit_until_it_is_reverted(source: Path) -> None:
    git(source, "commit", "-q", "--allow-empty", "-m", "Repair the rule with no pull request")
    sha = git(source, "rev-parse", "HEAD")
    link = f"https://github.com/o/r/commit/{sha}"
    store = redis()
    fresh_proof.require(store, "s", fix(pr_url=link))
    found = fresh_proof.runtime(source)
    assert found is not None
    assert not fresh_proof.contains(source, found, link.replace("o/r", "o/other"))
    assert not fresh_proof.contains(source, found, f"https://github.com/o/r/commit/{'0' * 40}")
    [receipt] = fresh_proof.record(store, "sess", "startup", published(source) + 1000, source)
    assert (receipt["passed"], receipt["pr_url"]) == (True, link)
    assert fresh_proof.require(store, "s", fix(pr_url=link)) == ""
    git(source, "commit", "-q", "--allow-empty", "-m", f"Revert the repair\n\nThis reverts commit {sha}.")
    found = fresh_proof.runtime(source)
    assert found is not None and not fresh_proof.contains(source, found, link)


@pytest.mark.feature("swarm-fix-fresh-session-proof")
@pytest.mark.parametrize("offset", [-1000, 0])
def test_a_session_started_before_or_when_the_release_went_live_writes_no_receipt(source: Path, offset: int) -> None:
    store = redis()
    fresh_proof.require(store, "s", fix())
    assert fresh_proof.record(store, "sess", "startup", published(source) + offset, source) == []
    assert not fresh_proof.passed(store, "s", fix())


@pytest.mark.feature("swarm-fix-fresh-session-proof")
@pytest.mark.parametrize("kind", ["resume", "compact", "clear", ""])
def test_a_resumed_or_compacted_session_writes_no_receipt(source: Path, kind: str) -> None:
    store = redis()
    fresh_proof.require(store, "s", fix())
    assert fresh_proof.record(store, "sess", kind, published(source) + 1000, source) == []


@pytest.mark.feature("swarm-fix-fresh-session-proof")
def test_a_fresh_session_on_a_release_holding_the_fix_writes_a_passing_receipt(source: Path) -> None:
    store = redis()
    fresh_proof.require(store, "s", fix())
    started = published(source) + 1000
    [receipt] = fresh_proof.record(store, "sess", "startup", started, source)
    assert (receipt["passed"], receipt["session"], receipt["started_ms"]) == (True, "sess", started)
    assert receipt["revision"] == git(source, "rev-parse", "HEAD")
    assert store.hlen(fresh_proof.PENDING) == 0
    assert fresh_proof.passed(store, "s", fix())
    assert fresh_proof.require(store, "s", fix()) == ""


@pytest.mark.feature("swarm-fix-fresh-session-proof")
def test_a_release_without_the_merge_proves_nothing(source: Path) -> None:
    store = redis()
    fresh_proof.require(store, "s", fix(pr_url="https://github.com/o/r/pull/99"))
    assert fresh_proof.record(store, "sess", "startup", published(source) + 1000, source) == []
    assert store.hlen(fresh_proof.PENDING) == 1


def noted(store: Any) -> dict[str, Any]:
    return {key: json.loads(raw) for key, raw in store.hgetall(fresh_proof.BUILDS).items()}


@pytest.mark.feature("fresh-wait-health-finding")
def test_the_first_running_build_that_holds_a_waiting_fix_is_noted_once_and_dropped_when_it_passes(
    source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, revision = redis(), git(source, "rev-parse", "HEAD")
    fresh_proof.require(store, "s", fix())
    first = {"pr_url": PR, "repo": "o/r", "revision": revision, "published_ms": 1_000}
    monkeypatch.setattr(fresh_proof, "runtime", lambda root, run: fresh_proof.Runtime("o/r", revision, 1_000))
    assert fresh_proof.record(store, "sess", "startup", 1_000, source) == []
    assert noted(store) == {"s/t1": first}
    git(source, "commit", "-q", "--allow-empty", "-m", "Later work")
    later = fresh_proof.Runtime("o/r", git(source, "rev-parse", "HEAD"), 9_000)
    monkeypatch.setattr(fresh_proof, "runtime", lambda root, run: later)
    monkeypatch.setitem(fresh_proof.CHECKS, "fresh-receipt-rule", lambda: False)
    [failed] = fresh_proof.record(store, "sess", "startup", 10_000, source)
    assert failed["passed"] is False
    assert noted(store) == {"s/t1": first}
    monkeypatch.setitem(fresh_proof.CHECKS, "fresh-receipt-rule", lambda: True)
    [receipt] = fresh_proof.record(store, "sess", "startup", 10_000, source)
    assert receipt["passed"] is True
    assert noted(store) == {}


@pytest.mark.feature("fresh-wait-health-finding")
def test_a_build_without_the_fix_is_not_noted_and_a_new_landing_replaces_the_noted_build(
    source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = redis()
    fresh_proof.require(store, "s", fix(pr_url="https://github.com/o/r/pull/99"))
    assert fresh_proof.record(store, "sess", "startup", published(source) + 1000, source) == []
    assert noted(store) == {}
    monkeypatch.setitem(fresh_proof.CHECKS, "fresh-receipt-rule", lambda: False)
    fresh_proof.require(store, "s", fix())
    fresh_proof.record(store, "sess", "startup", published(source) + 1000, source)
    assert noted(store)["s/t1"]["pr_url"] == PR
    git(source, "commit", "-q", "--allow-empty", "-m", "Repair it again")
    link = f"https://github.com/o/r/commit/{git(source, 'rev-parse', 'HEAD')}"
    fresh_proof.require(store, "s", fix(pr_url=link))
    fresh_proof.record(store, "sess", "startup", published(source) + 1000, source)
    assert noted(store)["s/t1"]["pr_url"] == link


@pytest.mark.feature("fresh-wait-health-finding")
def test_a_login_that_may_not_note_the_build_still_writes_every_receipt(
    source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.storage.errors import NotPermitted

    store = redis()
    monkeypatch.setitem(fresh_proof.CHECKS, "fresh-receipt-rule", lambda: False)
    fresh_proof.require(store, "s", fix())
    fresh_proof.require(store, "s", fix(id="t2"))
    written, refused = store.run_step, list[str]()

    def run_step(body: Any, keys: tuple[str, ...]) -> Any:
        if fresh_proof.BUILDS in keys:
            refused.append(fresh_proof.BUILDS)
            raise NotPermitted("no")
        return written(body, keys)

    monkeypatch.setattr(store, "run_step", run_step)
    assert len(fresh_proof.record(store, "sess", "startup", published(source) + 1000, source)) == 2
    assert store.hlen(fresh_proof.RECEIPTS) == 2
    assert refused


@pytest.mark.feature("fresh-wait-health-finding")
def test_a_later_root_that_admits_the_session_proves_the_fix_when_the_first_one_does_not(
    source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, revision, other = redis(), git(source, "rev-parse", "HEAD"), Path(f"{source}-other")
    other.symlink_to(source)
    live = {source: 9_000, other: 1_000}
    monkeypatch.setattr(fresh_proof.profile_chain, "bundle_roots", lambda state: [("", other)])
    monkeypatch.setattr(fresh_proof, "runtime", lambda root, run=None: fresh_proof.Runtime("o/r", revision, live[root]))
    monkeypatch.setitem(fresh_proof.CHECKS, "fresh-receipt-rule", lambda: True)
    fresh_proof.require(store, "s", fix())
    [receipt] = fresh_proof.record(store, "sess", "startup", 5_000, source)
    assert (receipt["passed"], receipt["published_ms"]) == (True, 1_000)


@pytest.mark.feature("swarm-fix-fresh-session-proof")
def test_a_revert_quoting_the_pull_request_does_not_count_as_its_merge(tmp_path: Path) -> None:
    root = tmp_path / "rev"
    root.mkdir()
    git(root, "init", "-q", "-b", "dev")
    git(root, "config", "user.email", "t@example.com")
    git(root, "config", "user.name", "t")
    git(root, "remote", "add", "origin", "git@github.com:o/r.git")
    git(root, "commit", "-q", "--allow-empty", "-m", "Repair the receipt rule (#12)")
    found = fresh_proof.runtime(root)
    assert found is not None and found.repo == "o/r" and fresh_proof.contains(root, found, PR)
    git(root, "commit", "-q", "--allow-empty", "-m", 'Revert "Repair the receipt rule (#12)"')
    found = fresh_proof.runtime(root)
    assert found is not None and not fresh_proof.contains(root, found, PR)


@pytest.mark.feature("swarm-fix-fresh-session-proof")
def test_a_failing_check_records_a_failed_receipt_and_stays_pending(
    source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = redis()
    monkeypatch.setitem(fresh_proof.CHECKS, "fresh-receipt-rule", lambda: False)
    fresh_proof.require(store, "s", fix())
    [receipt] = fresh_proof.record(store, "sess", "startup", published(source) + 1000, source)
    assert receipt["passed"] is False
    assert store.hlen(fresh_proof.PENDING) == 1
    assert "waits for a session" in fresh_proof.require(store, "s", fix())


@pytest.mark.feature("swarm-fix-fresh-session-proof")
def test_a_check_that_cannot_tell_says_why_in_its_receipt_and_stays_pending_until_a_session_can(
    source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def blind() -> bool:
        raise lab_start_check.CannotTell("no cluster login")

    store, started = redis(), published(source) + 1000
    monkeypatch.setitem(fresh_proof.CHECKS, "fresh-receipt-rule", blind)
    fresh_proof.require(store, "s", fix())
    [receipt] = fresh_proof.record(store, "sess", "startup", started, source)
    assert (receipt["passed"], receipt["cannot_tell"]) == (False, "no cluster login")
    assert "waits for a session" in fresh_proof.require(store, "s", fix())
    monkeypatch.setitem(fresh_proof.CHECKS, "fresh-receipt-rule", lambda: True)
    [receipt] = fresh_proof.record(store, "sess", "startup", started, source)
    assert receipt["passed"] is True and "cannot_tell" not in receipt
    assert fresh_proof.require(store, "s", fix()) == ""


@pytest.mark.feature("swarm-fix-fresh-session-proof")
def test_a_receipt_for_another_check_pull_request_or_a_forged_time_does_not_pass() -> None:
    store = redis()
    good = {"passed": True, "check": "fresh-receipt-rule", "pr_url": PR, "started_ms": 2, "published_ms": 1}
    for forged in ({"check": "feature-restriction"}, {"pr_url": PR + "0"}, {"started_ms": 1}, {"passed": False}):
        store.hset(fresh_proof.RECEIPTS, "s/t1", json.dumps({**good, **forged}))
        assert not fresh_proof.passed(store, "s", fix())
    store.hset(fresh_proof.RECEIPTS, "s/t1", json.dumps(good))
    assert fresh_proof.passed(store, "s", fix())


@pytest.mark.feature("swarm-fix-fresh-session-proof")
def test_the_ledger_refuses_done_on_a_fix_until_its_receipt_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import store as swarm_store

    store = redis()
    monkeypatch.setattr(swarm_store, "connect", lambda environ=None: swarm_store.RedisStore(store))
    assert "waits for a session started after its release" in ledger_tasks.fresh_refusal("s", fix())
    assert ledger_tasks.fresh_refusal("s", {"id": "t2", "change": "diagnostic"}) == ""
    good = {"passed": True, "check": "fresh-receipt-rule", "pr_url": PR, "started_ms": 2, "published_ms": 1}
    store.hset(fresh_proof.RECEIPTS, "s/t1", json.dumps(good))
    assert ledger_tasks.fresh_refusal("s", fix()) == ""


@pytest.mark.feature("swarm-fix-fresh-session-proof")
def test_a_fix_waiting_on_its_receipt_is_held_from_claims() -> None:
    from scripts.swarm import claim_hold

    task = {**fix(), "awaiting": fresh_proof.FRESH, "state": "open", "phase": ""}
    assert claim_hold.hold(task, {"t1": task}, {"phases": [], "tasks": [task]}, {}, "").startswith(
        "it waits for a session started after its release"
    )


@pytest.mark.feature("swarm-fix-fresh-session-proof")
def test_the_session_start_hook_records_receipts_and_never_breaks_the_start(monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks import hook_manager

    seen: list[dict[str, Any]] = []
    monkeypatch.setattr("hooks.context.fresh_receipt.run", lambda payload: seen.append(payload) or [])
    hook_manager._fresh_receipt({"session_id": "x", "source": "startup"})
    assert seen == [{"session_id": "x", "source": "startup"}]

    def broken(payload: dict[str, Any]) -> list[dict[str, Any]]:
        raise RuntimeError("redis down")

    monkeypatch.setattr("hooks.context.fresh_receipt.run", broken)
    hook_manager._fresh_receipt({"session_id": "x", "source": "startup"})


class Ledger:
    def __init__(self) -> None:
        self.writes: list[tuple[str, dict[str, Any], dict[str, Any]]] = []

    def update_task(self, slug: str, task_id: str, fields: dict[str, Any], **guards: Any) -> dict[str, Any]:
        self.writes.append((task_id, fields, guards))
        return {"state": fields.get("state", "open")}


@pytest.mark.feature("swarm-fix-fresh-session-proof")
def test_the_ready_pass_closes_a_waiting_fix_only_once_its_receipt_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from scripts.swarm import linked_issues, ready
    from scripts.swarm.store import RedisStore

    monkeypatch.setattr(linked_issues, "settle", lambda url, finished, rows: [])
    store = RedisStore(redis())
    ledger = Ledger()
    run: Any = SimpleNamespace(store=store, slug="s", ledger=ledger, proof_ends=None)
    row = {**fix(), "state": "open", "awaiting": fresh_proof.FRESH, "group_members": ["t2"]}
    rows = {"t1": row, "t2": {"id": "t2", "state": "pr"}}
    assert ready._close_fresh(run, rows, row, set()) == []
    assert ledger.writes == []
    good = {"passed": True, "check": "fresh-receipt-rule", "pr_url": PR, "started_ms": 2, "published_ms": 1}
    store.redis.hset(fresh_proof.RECEIPTS, "s/t1", json.dumps(good))
    closed: set[str] = set()
    assert ready._close_fresh(run, rows, row, closed) == ["task t1 done, a fresh session showed its fix"]
    assert closed == {"t1", "t2"}
    task_id, fields, guards = ledger.writes[0]
    assert (task_id, fields["state"], guards["if_match"]) == ("t1", "done", {"awaiting": fresh_proof.FRESH})


@pytest.mark.feature("lab-batch-text-fresh-check")
def test_the_compact_batch_text_check_is_registered_and_passes() -> None:
    from scripts.feature_checks.registered import lab_batch_text_compact

    assert "lab-batch-text-compact" in fresh_proof.CHECKS
    assert lab_batch_text_compact.check()


@pytest.mark.feature("lab-batch-text-fresh-check")
@pytest.mark.parametrize("fault", ["retention", "bytes", "duplicate"])
def test_the_compact_batch_text_check_rejects_lost_compaction_or_storage(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from collections.abc import Iterable

    from scripts.ci_lab import manifest_cache, units
    from scripts.ci_lab.objects import Objects

    def uncompressed(data: bytes) -> bytes:
        return data

    def corrupted(_unit: units.Unit) -> str:
        return "corrupt"

    def duplicated(_objects: Objects, _units: Iterable[units.Unit]) -> int:
        return 1

    if fault == "retention":
        monkeypatch.setattr("lz4.frame.compress", uncompressed)
    elif fault == "bytes":
        monkeypatch.setattr(units.Unit, "manifest", property(corrupted))
    else:
        monkeypatch.setattr(manifest_cache, "keep_manifests", duplicated)
    assert not fresh_proof.CHECKS["lab-batch-text-compact"]()


@pytest.mark.feature("lab-batch-text-fresh-check")
def test_the_compact_batch_text_check_counts_no_memory_of_another_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    from threading import Thread

    from scripts.ci_lab import units

    built = units.Unit.__init__
    kept: list[bytes] = []

    def beside(unit: units.Unit, *given: Any, **named: Any) -> None:
        other = Thread(target=lambda: kept.append(bytes(1024**2)))
        other.start()
        other.join()
        built(unit, *given, **named)

    monkeypatch.setattr(units.Unit, "__init__", beside)
    assert fresh_proof.CHECKS["lab-batch-text-compact"]()
    assert len(kept) == 12


@pytest.mark.feature("master-line-follows-occupant")
def test_master_mail_check_is_registered_and_passes() -> None:
    from itertools import product

    from scripts.feature_checks import dead_master_line

    assert fresh_proof.CHECKS["master-line-follows-occupant"](), {
        str(case): dead_master_line._case(*case, False) for case in product(("", "m2"), (False, True), (False, True))
    }


@pytest.mark.feature("master-line-follows-occupant")
@pytest.mark.parametrize("fault", ["movement", "origin"])
def test_master_mail_check_refuses_lost_movement_or_forged_lines(monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    import re

    from scripts.inbox import exits

    if fault == "movement":
        monkeypatch.setattr(exits, "MOVING_SEAT", re.compile(r"never-a-seat"))
    else:
        monkeypatch.setattr(exits, "master_mail_from_occupant", lambda *args: True)
    assert not fresh_proof.CHECKS["master-line-follows-occupant"]()


@pytest.mark.feature("expected-agent-retirement")
@pytest.mark.parametrize("broken", ["missing", "replacement"])
def test_expected_agent_retirement_check_rejects_missing_or_unsafe_retirement(
    monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    from scripts.feature_checks import expected_retirement
    from scripts.feature_checks.registered import expected_agent_retirement
    from scripts.swarm.store import AgentRecord, RedisStore

    check = fresh_proof.CHECKS["expected-agent-retirement"]
    assert check is expected_agent_retirement.check is expected_retirement.holds
    assert check()
    drop = RedisStore.drop_agent

    def changed(
        store: RedisStore,
        slug: str,
        name: str,
        at: int | None = None,
        expected: AgentRecord | None = None,
        before: Callable[[Any], Any] | None = None,
    ) -> bool:
        if broken == "missing":
            return False
        return drop(store, slug, name, at=at, before=before)

    monkeypatch.setattr(RedisStore, "drop_agent", changed)
    assert not check()


@pytest.mark.feature("codex-compiled-limit-check")
def test_codex_compiled_limit_check_is_registered_and_passes() -> None:
    assert fresh_proof.CHECKS["codex-compiled-limit"]()


@pytest.mark.feature("codex-compiled-limit-check")
@pytest.mark.parametrize(
    "fault",
    [
        "from scripts.profiles import native; native.switched = lambda dirs: False",
        "from scripts.targets.codex_target import CodexAdapter; "
        "original = CodexAdapter.write_instructions; "
        "CodexAdapter.write_instructions = lambda self, text, chain, **kw: original(self, text, chain)",
        "from scripts.targets.codex_target import CodexAdapter; "
        "CodexAdapter._withdraw_limit = lambda self, doc, managed: doc.update(project_doc_max_bytes=65536)",
        "from scripts.targets import codex_target; original = codex_target.write_persona; "
        "codex_target.write_persona = lambda dst, text, head, tail, **kw: "
        "original(dst, text + 'é' * 32768, head, tail)",
    ],
    ids=["compiler-off", "writer-compiler-off", "limit-raised", "oversized-start"],
)
def test_codex_compiled_limit_check_refuses_removed_behavior(monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    from scripts.feature_checks import codex_compiled_limit

    monkeypatch.setattr(codex_compiled_limit, "PLAY", fault + "\n" + codex_compiled_limit.PLAY)
    assert not fresh_proof.CHECKS["codex-compiled-limit"]()


@pytest.mark.feature("skills-are-real-copies-check")
def test_skills_are_real_copies_check_is_registered_and_passes() -> None:
    assert fresh_proof.CHECKS["skills-are-real-copies"]()


@pytest.mark.feature("skills-are-real-copies-check")
@pytest.mark.parametrize(
    "fault",
    [
        "skills_cache.copy = lambda source, folder, listed=True: folder.symlink_to(source)",
        "skills_cache.manifest = lambda folder: {'files': [], 'modes': {}, 'links': {}}",
        "skills_cache._record = lambda written, gone=(): None",
        "skills_cache.verify = lambda folder: []",
        "skills_cache.retire_links = lambda folder: []",
    ],
    ids=["linked", "stale-copy-kept", "not-recorded", "damage-unnamed", "old-link-left"],
)
def test_skills_are_real_copies_check_refuses_removed_behavior(monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    from scripts.feature_checks import skills_are_real_copies

    play = f"from scripts.profiles import skills_cache\n{fault}\n{skills_are_real_copies.PLAY}"
    monkeypatch.setattr(skills_are_real_copies, "PLAY", play)
    assert not fresh_proof.CHECKS["skills-are-real-copies"]()


@pytest.mark.feature("hive-status-survives-refused-cache")
def test_the_hive_status_cache_check_is_registered_and_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ledger_events, "views", READ_PULLS)
    assert fresh_proof.CHECKS["hive-status-survives-refused-cache"]()


@pytest.mark.feature("hive-status-survives-refused-cache")
@pytest.mark.parametrize("kind", ["merged-pull-view", "workflow-gate-files"])
def test_the_hive_status_cache_check_rejects_either_unhandled_cache_write(
    monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    from typing import Any

    from scripts.feature_checks import hive_status_survives_refused_cache as probe

    monkeypatch.setattr(ledger_events, "views", READ_PULLS)
    if kind == "merged-pull-view":

        def unhandled(cache: Any, found: dict[str, Any]) -> None:
            for url, pull in found.items():
                if pull is not None and pull.state == "MERGED":
                    cache.set(f"swarm:merged-pull-view:{url}", "{}")

        monkeypatch.setattr(ledger_events, "_keep_merged", unhandled)
    else:
        read = ledger_events._workflow_gates

        def unhandled_tree(data: dict[str, Any], source: Any, cache: Any) -> dict[str | None, Any]:
            gates = read(data, source, None)
            for tree, gate in gates.items():
                if tree is not None:
                    cache.set(f"swarm:workflow-gate-files:{tree}", json.dumps(gate))
            return gates

        monkeypatch.setattr(ledger_events, "_workflow_gates", unhandled_tree)
    assert not probe.holds()
