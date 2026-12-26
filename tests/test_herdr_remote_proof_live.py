import json
import os
import subprocess
from pathlib import Path

import pytest

from scripts import herdr_policy
from scripts.swarm_v2.worker_image import install_tools

ROOT = Path(__file__).resolve().parents[1]
Live = tuple[subprocess.CompletedProcess[str], list[dict[str, object]]]


@pytest.fixture(scope="module")
def live(tmp_path_factory: pytest.TempPathFactory) -> Live:
    folder = tmp_path_factory.mktemp("live")
    install_tools({"tools": {"herdr": herdr_policy.load()["artifact"]}}, folder)
    done = subprocess.run(
        ["bash", str(ROOT / "tests/integration/herdr_remote/run_remote_proof.sh"), str(folder / "work")],
        cwd=ROOT,
        env=os.environ | {"HERDR_PROOF_BINARY": str(folder / "herdr")},
        text=True,
        capture_output=True,
        stdin=subprocess.DEVNULL,
        timeout=400,
    )
    rows = [json.loads(line) for line in (folder / "work/results.jsonl").read_text().splitlines()]
    return done, rows


def test_the_real_program_passes_the_checksum_step(live: Live) -> None:
    done, rows = live
    assert rows[0]["step"] == "binary_checksum" and rows[0]["exit"] == 0
    assert "not the pinned build" not in done.stderr


def test_the_whole_script_ends_green(live: Live) -> None:
    done, rows = live
    assert done.returncode == 0, f"{done.stdout}\n{done.stderr}\n{rows}"
