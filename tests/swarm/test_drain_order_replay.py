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
    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, items):
        by_name = {item.nodeid.split('@')[0]: item for item in items}
        assert not set(order) - by_name.keys(), set(order) - by_name.keys()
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
