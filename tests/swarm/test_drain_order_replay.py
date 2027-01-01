import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.feature("drain-order-by-hook")
@pytest.mark.timeout(600)
def test_original_worker_order() -> None:
    folder = Path(__file__).parent
    code = """
import sys
from pathlib import Path
import pytest

folder = Path(sys.argv[1])
order = folder.joinpath('drain_order_worker_order.txt').read_text().splitlines()
paths = folder.joinpath('drain_order_collection.txt').read_text().split()

class Replay:
    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_call(self, item):
        if item.nodeid == order[-1]:
            def trace(frame, event, result):
                if event == 'return' and frame.f_code.co_name in {'pending_context', '_receiver', 'identity', 'claim', 'given', 'refusal', '_call', 'instructions'}:
                    print('DRAIN-TRACE', frame.f_code.co_filename, frame.f_code.co_name, repr(result))
                return trace
            sys.settrace(trace)
        yield
        sys.settrace(None)

    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, items):
        by_name = {item.nodeid: item for item in items}
        missing = set(order) - by_name.keys()
        candidates = [item.nodeid for item in items if any(item.nodeid.split('[')[0] == name.split('[')[0] for name in missing)]
        assert not missing, (missing, candidates)
        items[:] = [by_name[name] for name in order]

sys.exit(pytest.main([*paths, '-n', '0', '-v', '--tb=short', '--reruns', '0'], plugins=[Replay()]))
"""
    result = subprocess.run(
        [sys.executable, "-c", code, str(folder)],
        capture_output=True,
        text=True,
        timeout=580,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.feature("drain-order-by-hook")
def test_session_fixture_restores_the_next_hooks_identity() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "tests/context/test_session_primitives.py::test_the_state_is_written_again_when_the_compaction_is_confirmed",
            "tests/swarm/test_drain_order_check.py::test_the_check_is_registered_and_passes_on_this_code",
            "-n",
            "0",
            "--reruns",
            "0",
            "--tb=short",
        ],
        capture_output=True,
        text=True,
        timeout=45,
    )
    assert result.returncode == 0, result.stdout + result.stderr
