"""The swarm reads a grade url that names the lab's lease port on the metrics port of the same host."""

import threading
from collections.abc import Iterator
from typing import Any
from unittest.mock import Mock, patch

import pytest

from scripts.ci_lab import contract, service
from scripts.feature_checks import lab_grades_port
from scripts.swarm import fresh_proof, lab_wait, pr_wait, publish
from scripts.swarm.store import SwarmError
from tests.joined_server import joined

pytestmark = pytest.mark.unit

GRADED, UNGRADED = "a" * 40, "b" * 40
GRADE = {"run": "r1", "conclusion": "success"}
LEASE_PORT = "http://127.0.0.1:1"


def _grades(head: str) -> list[dict[str, Any]]:
    return [GRADE] if head == GRADED else []


@pytest.fixture
def lab(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    server = joined(service.serve("127.0.0.1", 0, service.Routes(Mock(), lambda: None, _grades)))
    monkeypatch.setattr(contract, "METRICS_PORT", server.server_address[1])
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield LEASE_PORT
    server.shutdown()
    server.server_close()


@pytest.mark.feature("lab-grades-on-metrics-port")
def test_the_push_lookup_finds_the_grade_of_a_head_and_keeps_the_url_of_the_lab(lab: str) -> None:
    assert pr_wait.lab_grade(lab, GRADED) == f"{lab}/grades/{GRADED}"
    assert pr_wait.lab_grade(lab, UNGRADED) == ""


@pytest.mark.feature("lab-grades-on-metrics-port")
def test_a_wait_saved_on_a_lease_port_url_ends_with_its_grade(lab: str) -> None:
    saved = f"{lab}/grades/{GRADED}"
    assert lab_wait.resolution(saved) == f"lab grade {saved}, now green"
    assert lab_wait.resolution(f"{lab}/grades/{UNGRADED}") == ""


@pytest.mark.feature("lab-grades-on-metrics-port")
def test_a_publish_reads_the_url_the_lab_printed_on_the_metrics_port(lab: str) -> None:
    assert publish.lab_grades(f"{lab}/grades/{GRADED}") == [GRADE]


@pytest.mark.feature("lab-grades-on-metrics-port")
def test_a_lab_that_is_down_or_named_badly_holds_the_wait_and_finds_no_grade(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(contract, "METRICS_PORT", 1)
    for lab in (LEASE_PORT, "http://lab:port"):
        assert pr_wait.lab_grade(lab, GRADED) == ""
        assert lab_wait.resolution(f"{lab}/grades/{GRADED}") == ""
        with pytest.raises(SwarmError, match="could not be read, so origin was not pushed"):
            publish.lab_grades(f"{lab}/grades/{GRADED}")


@pytest.mark.feature("lab-grades-on-metrics-port")
def test_the_fresh_check_fails_once_the_port_or_the_route_is_lost() -> None:
    assert fresh_proof.CHECKS["lab-grades-on-metrics-port"] is lab_grades_port.answered
    assert lab_grades_port.answered() is True
    with patch.object(lab_wait, "address", lambda url: url):
        assert lab_grades_port.answered() is False
    with patch.object(service, "graded", lambda grades, path: None):
        assert lab_grades_port.answered() is False
