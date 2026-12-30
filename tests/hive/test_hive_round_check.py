"""The fresh session check of the hive's round answers no once each lane walks the process table for itself, or once a
decision is made on the shared table."""

import contextlib

import pytest

from scripts.feature_checks import hive_round
from scripts.hive import process_table
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("hive-round-reads-once")
def test_the_registered_check_passes_on_the_installed_hive() -> None:
    assert fresh_proof.CHECKS["hive-round-reads-once"] is hive_round.reads_once
    assert hive_round.reads_once() is True


@pytest.mark.feature("hive-round-reads-once")
def test_the_check_fails_when_each_lane_walks_the_table(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(process_table, "AGE_S", -1.0)
    assert hive_round.reads_once() is False


@pytest.mark.feature("hive-round-reads-once")
def test_the_check_fails_when_a_decision_reads_the_shared_table(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(process_table.TABLE, "anew", contextlib.nullcontext)
    assert hive_round.reads_once() is False
