"""The session checks six landed changes close on: each holds on the code as it is and fails once its behaviour is taken
back."""

from __future__ import annotations

import json
import signal
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts.feature_checks import (
    development_sections_named,
    imported_helper_counts,
    prepare_names_failure,
    seat_status_changes_nothing,
    silent_step_named,
    wake_reader_beside_cleanup,
)
from scripts.hub.inbox_wake import InboxWake
from scripts.hub.runner import HubRunner
from scripts.inbox import inspection
from scripts.swarm import close_steps, fresh_proof, publish, stack, tests_only_proof
from tests.feature_checks.test_landed_fix_checks import changed, loaded
from tests.test_bundle_digests import digested_home

pytestmark = pytest.mark.unit

NUMBERS = ("0", "4.2")
DIGEST: dict[str, Any] = {"digest": "What it holds.", "triggers": []}
SEND = "from scripts.inbox.bus import SeatInbox; SeatInbox(bus.bus, swarm).provision(address); "
READ = "info = bus.consumer_info("


def with_development_sections(
    home: Path,
    bundle: Path,
    told: dict[str, Any] | None = None,
    declared: tuple[str, ...] = NUMBERS,
    manifesto: str = development_sections_named.MANIFESTO,
    document: str = "dev",
    numbers: tuple[str, ...] = NUMBERS,
) -> Path:
    """Have a home load two numbered sections of the Development manifesto, the last told so, and its bundle name
    these."""
    key = manifesto
    index = home / "doctrine" / "index.json"
    record = json.loads(index.read_text())
    for number in ("preamble", *numbers):
        file = f"doctrine/docs/{len(record['docs']):03d}.md"
        (home / file).write_text("What it holds.\n")
        record["docs"].append({"id": f"{key}#{number}", "group": key, "description": "", "place": "demand"})
        record["docs"][-1]["file"] = file
    rows = zip(numbers, (DIGEST, DIGEST if told is None else told), strict=True)
    empty: dict[str, Any] = {"enforcements": [], "assets": {}}
    record["sidecar"]["sections"] |= {f"{key}#{number}": {**empty, **row} for number, row in rows}
    index.write_text(json.dumps(record))
    entry = {"document": document, "title": "What it is", "level": "request", "digest": "What it holds."}
    sections = {f"{document}.{number}": entry for number in declared}
    bundle.mkdir(parents=True, exist_ok=True)
    file = bundle / "doctrine.yaml"
    held: dict[str, Any] = yaml.safe_load(file.read_text()) if file.is_file() else {"version": 1}
    file.write_text(yaml.safe_dump({**held, "sections": {**held.get("sections", {}), **sections}}))
    return home


@pytest.mark.feature("landed-change-session-checks")
@pytest.mark.parametrize(
    ("told", "declared", "holds"),
    [
        (None, NUMBERS, True),
        ({"digest": "", "triggers": ["edit+write"]}, NUMBERS, True),
        ({"digest": "", "triggers": []}, NUMBERS, False),
        ({"digest": "d" * 401, "triggers": []}, NUMBERS, False),
        (None, NUMBERS[:1], False),
        (None, (), False),
    ],
    ids=["digests", "trigger", "neither", "too-long", "one-undeclared", "none-declared"],
)
def test_the_sections_check_fails_once_the_bundle_leaves_a_section_unnamed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    told: dict[str, Any] | None,
    declared: tuple[str, ...],
    holds: bool,
) -> None:
    check = fresh_proof.CHECKS["bundle-development-named"]
    assert check is development_sections_named.named
    bundle = tmp_path / "bundle"
    loaded(monkeypatch, bundle)
    home = digested_home(tmp_path / "home", bundle)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    assert check() is False
    with_development_sections(home, bundle, told, declared)
    assert check() is holds


@pytest.mark.feature("landed-change-session-checks")
@pytest.mark.parametrize("fault", ["clean up in the reader", "stop leaves the clean up"])
def test_the_wake_check_fails_once_the_clean_up_holds_the_reader_or_outlives_the_stop(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    check = fresh_proof.CHECKS["wake-reader-beside-cleanup"]
    assert check is wake_reader_beside_cleanup.kept_up
    assert check() is True
    reactor, start = InboxWake.reactor, HubRunner._start_poll  # pyright: ignore[reportPrivateUsage]

    def forgotten(hub: Any, *given: Any) -> None:
        start(hub, *given)
        hub._poll_threads.clear()

    if fault == "clean up in the reader":
        monkeypatch.setattr(InboxWake, "reactor", lambda wake: replace(reactor(wake), background_poll=False))
    else:
        monkeypatch.setattr(HubRunner, "_start_poll", forgotten)
    assert check() is False


@pytest.mark.feature("landed-change-session-checks")
@pytest.mark.parametrize(
    ("name", "old", "new"),
    [
        ("read", READ, f"{SEND}{READ}"),
        ("read", "replace(config, provision=False", "replace(config, provision=True"),
        ("read", '"name": info.name', '"name": ""'),
        ("read", '"stream_seq": info.ack_floor.stream_seq', '"stream_seq": 0'),
        ("_timers", ' or record["state"] not in OPEN', ""),
        ("_timers", ' and slot.get("address") == address', ""),
        ("_timers", "(shared, host) if host_state is not None else (shared,)", "(shared,)"),
        ("_timers", '("id", "kind", "state", "due")', '("id", "kind", "state", "due", "payload")'),
    ],
    ids=["creates", "provisions", "unnamed", "position", "ended-timer", "other-seat", "host-timer", "text"],
)
def test_the_status_check_fails_once_a_read_changes_something_or_leaves_a_fact_out(
    monkeypatch: pytest.MonkeyPatch, name: str, old: str, new: str
) -> None:
    check = fresh_proof.CHECKS["seat-status-changes-nothing"]
    assert check is seat_status_changes_nothing.read_only
    assert check() is True
    changed(monkeypatch, inspection, name, old, new)
    assert check() is False


@pytest.mark.feature("landed-change-session-checks")
@pytest.mark.parametrize("name", ["imported", "tests"])
def test_the_helper_check_fails_once_the_importer_does_not_count_or_a_test_file_needs_no_run(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    check = fresh_proof.CHECKS["imported-helper-counts"]
    assert check is imported_helper_counts.counted
    assert check() is True
    monkeypatch.setattr(tests_only_proof._Sources, name, lambda *_: False)  # pyright: ignore[reportPrivateUsage]
    assert check() is False


@pytest.mark.feature("landed-change-session-checks")
@pytest.mark.parametrize("fault", ["unsaid", "unbounded", "unnamed"])
def test_the_close_check_fails_once_a_step_is_not_said_not_bounded_or_not_named(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    check = fresh_proof.CHECKS["silent-close-step-named"]
    assert check is silent_step_named.named
    assert check() is True
    begin: Callable[[Any, str], None] = close_steps.CloseSteps.begin

    def taken_back(steps: Any, name: str) -> None:
        if fault == "unsaid":
            steps.name = name
            signal.setitimer(signal.ITIMER_REAL, silent_step_named.STEP_S)
            return
        begin(steps, name)
        if fault == "unbounded":
            signal.setitimer(signal.ITIMER_REAL, 0)
        else:
            steps.name = "close"

    monkeypatch.setattr(close_steps.CloseSteps, "begin", taken_back)
    assert check() is False


@pytest.mark.feature("landed-change-session-checks")
@pytest.mark.parametrize("fault", ["launcher outside PATH", "error unsaid"])
def test_the_prepare_check_fails_once_the_command_is_not_found_or_its_error_is_lost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    check = fresh_proof.CHECKS["prepare-names-failure"]
    assert check is prepare_names_failure.told
    assert check() is True
    if fault == "error unsaid":
        script = stack.WT_SCRIPT.read_text()
        start = script.index('    *)\n      [[ -z "${out}" ]]')
        end = script.index("  esac", start)
        (tmp_path / "wt.sh").write_text(script[:start] + script[end:])
        monkeypatch.setattr(stack, "WT_SCRIPT", tmp_path / "wt.sh")
    else:
        changed(monkeypatch, publish, "prepare", 'if launcher.name == "agentihooks":', "if False:")
    assert check() is False
