import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.timeout(300)
def test_the_type_errors_of_one_file() -> None:
    command = ["basedpyright", "--outputjson", "tests/swarm/test_store_steps_nats.py"]
    found = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
    rows = json.loads(found.stdout)["generalDiagnostics"]
    told = [f"{row['range']['start']['line'] + 1} {row['severity']} {row.get('rule')} {row['message']}" for row in rows]
    pytest.fail("\n".join(told), pytrace=False)
