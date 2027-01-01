import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.ci_lab.batch_record import shard_options


@pytest.mark.feature("lab-stale-test-names")
def test_current_file_partitions_cover_eligible_cases_once_without_collection_outputs(tmp_path: Path) -> None:
    source = (
        "import pytest\n"
        "@pytest.mark.parametrize('value', range(17))\n"
        "def test_plain(value):\n    pass\n"
        "@pytest.mark.browser\ndef test_browser():\n    pass\n"
        "@pytest.mark.docker\ndef test_docker():\n    pass\n"
        "@pytest.mark.network\ndef test_network():\n    pass\n"
    )
    (tmp_path / "test_cases.py").write_text(source)
    (tmp_path / "pytest.ini").write_text(
        "[pytest]\nmarkers =\n    browser: browser\n    docker: docker\n    network: network\n"
    )
    environment = {name: value for name, value in os.environ.items() if not name.startswith("PYTEST_")}
    environment.update(
        PYTHONPATH=str(Path(__file__).resolve().parents[2]),
        PYTHONDONTWRITEBYTECODE="1",
        PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
    )
    command = [
        sys.executable,
        "-m",
        "pytest",
        "--collect-only",
        "-q",
        "-p",
        "no:cacheprovider",
        "-p",
        "scripts.ci_lab.batch_record",
        "-m",
        "not docker and not network",
        "test_cases.py",
    ]

    def collected(*options: str) -> set[str]:
        result = subprocess.run([*command, *options], cwd=tmp_path, env=environment, capture_output=True, text=True)
        assert result.returncode in (0, 5), result.stdout + result.stderr
        return {line for line in result.stdout.splitlines() if line.startswith("test_cases.py::")}

    before = set(tmp_path.rglob("*"))
    whole = collected()
    partitions = [collected(*shard_options((f"test_cases.py@ci-lab-shard-{index}-3",))) for index in range(3)]

    assert len(whole) == 18
    assert set().union(*partitions) == whole
    assert sum(map(len, partitions)) == len(whole)
    assert set(tmp_path.rglob("*")) == before
