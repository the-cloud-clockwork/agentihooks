"""A master or slave seat's ledger writes and learned notes carry no master warrant check; canon keeps its own."""

import argparse
import importlib
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.gates import catalog
from scripts.inbox.seats import DEFAULT_MATURITY
from scripts.swarm import learned_cli
from scripts.swarm.store import SwarmError

MASTER = "master@a1b2c3-0001"
ONE = "Restart hive one by hand because it stalled on 9 December"


@pytest.mark.feature("master-writes-without-warrant")
def test_the_master_warrant_gate_is_gone_from_the_code_and_the_catalog() -> None:
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("scripts.gates.master_warrant")
    assert "warrant" not in catalog.defaults()
    assert catalog.current({"warrant": "enforce"}) == catalog.defaults()


@pytest.mark.feature("master-writes-without-warrant")
def test_a_master_note_naming_one_incident_is_written() -> None:
    written: list[Any] = []
    store: Any = SimpleNamespace(memory=SimpleNamespace(learn=lambda *a, **k: written.append(a)))
    args = argparse.Namespace(text=ONE, maturity=DEFAULT_MATURITY, slug="a1b2c3-0001")
    learned_cli.learn(store, f"master@{args.slug}", MASTER, args, 0, "")
    assert [entry[2] for entry in written] == [ONE]


@pytest.mark.feature("master-writes-without-warrant")
def test_canon_still_needs_its_warrant() -> None:
    store: Any = SimpleNamespace(memory=SimpleNamespace(learn=lambda *a, **k: None))
    args = argparse.Namespace(text=ONE, maturity="canon", slug="a1b2c3-0001")
    with pytest.raises(SwarmError):
        learned_cli.learn(store, f"master@{args.slug}", MASTER, args, 0, "")
