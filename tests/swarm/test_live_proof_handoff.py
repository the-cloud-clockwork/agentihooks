from pathlib import Path
from typing import Any

import pytest

from tests.swarm.test_cli import _handoff_doc, env, run, started

_fixture = env


@pytest.mark.feature("declared-live-proof-handoff")
@pytest.mark.parametrize("awaiting", ["fix", "fresh"])
def test_ordinary_handoff_preserves_the_existing_proof_state(
    env: Any, seat: Any, tmp_path: Path, awaiting: str
) -> None:
    store, ledger, _ = env
    run("sw", "create", "--repo", "/repo")
    agent = started(env, seat)[0]
    ledger.rows["t1"]["awaiting"] = awaiting
    doc = _handoff_doc(tmp_path)

    assert run("sw", "--as", agent.name, "handoff", str(doc)) == 0

    assert ledger.rows["t1"]["awaiting"] == awaiting
    assert not ledger.rows["t1"].get("done")
    assert store.handoff("sw", "t1") == doc.read_text()
    assert store.handoff_envelope("sw", "t1")["claims"] == ["t1"]
