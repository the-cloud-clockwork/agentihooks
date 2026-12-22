import json
from pathlib import Path

import pytest

from tests import test_ci_workflow
from tests.records_limit import RECORDS_LIMIT_S, on_records

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.feature("ci-records-test-limit")
def test_only_the_files_on_nats_records_get_the_longer_limit() -> None:
    assert RECORDS_LIMIT_S == 180
    assert on_records(ROOT / "tests/inbox/test_on_records.py")
    assert on_records(ROOT / "tests/swarm/test_store_steps_nats.py")
    assert not on_records(ROOT / "tests/events/test_scoped_nats.py")
    assert not on_records(ROOT / "tests/inbox/test_pending_set.py")


@pytest.mark.feature("ci-records-test-limit")
def test_a_collected_test_takes_its_own_limit_before_the_one_of_records(
    request: pytest.FixtureRequest, tmp_path: Path
) -> None:
    records, plain = tmp_path / "test_steps_nats.py", tmp_path / "test_plain.py"
    records.write_text(
        "import pytest\nUSES = 'scripts.inbox.records'\ndef test_a(): pass\n@pytest.mark.timeout(5)\ndef test_b(): pass\n"
    )
    plain.write_text("def test_c(): pass\n")
    limits = {}
    for path in (records, plain):
        module = pytest.Module.from_parent(request.session, path=path)
        for item in module.collect():
            assert isinstance(item, pytest.Item)
            request.config.hook.pytest_itemcollected(item=item)
            mark = item.get_closest_marker("timeout")
            limits[item.name] = mark and mark.args
    assert limits == {"test_a": (180,), "test_b": (5,), "test_c": None}


@pytest.mark.feature("ci-records-test-limit")
def test_the_bound_on_recorded_durations_leaves_out_the_files_on_nats_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_steps_nats.py").write_text("from scripts.inbox.records import Records\n")
    durations = json.dumps({"tests/test_a.py::test_a": 1.0, "tests/test_steps_nats.py::test_slow": 90.0})
    monkeypatch.setattr(test_ci_workflow, "_ROOT", tmp_path)
    monkeypatch.setattr(test_ci_workflow.subprocess, "check_output", lambda *_, **__: durations)
    assert test_ci_workflow._slowest_committed_test() == 1.0
