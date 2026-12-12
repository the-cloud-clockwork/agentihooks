from unittest.mock import Mock

import pytest

from scripts.hive import config_probes
from tests.hive.test_probe_isolation import PLANTER, SNAPSHOT, _in_order, _passed


@pytest.mark.feature("probe-state-isolated-across-test-directories")
def test_a_root_test_starts_with_an_empty_probe_map() -> None:
    assert config_probes.RUNNING == {}
    worker = Mock()
    worker.is_alive.return_value = True
    config_probes.RUNNING["openbao"] = worker


@pytest.mark.feature("probe-state-isolated-across-test-directories")
def test_the_next_root_test_gets_a_fresh_probe_map() -> None:
    assert config_probes.RUNNING == {}


@pytest.mark.feature("probe-state-isolated-across-test-directories")
def test_probe_registry_isolation_spans_root_and_hive_tests() -> None:
    nodes = (
        "tests/test_probe_isolation.py::test_a_root_test_starts_with_an_empty_probe_map",
        PLANTER,
        "tests/test_probe_isolation.py::test_the_next_root_test_gets_a_fresh_probe_map",
        SNAPSHOT,
    )
    result = _in_order(*nodes)
    assert result.returncode == 0, result.stdout[-4000:]
    assert _passed(result.stdout) == list(nodes), result.stdout[-4000:]
