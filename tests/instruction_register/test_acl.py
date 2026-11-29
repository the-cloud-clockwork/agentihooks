from fnmatch import fnmatchcase
from pathlib import Path

import pytest

from scripts.cli_delegates import DELEGATED_CLIS
from scripts.hive import auth
from scripts.swarm.keyspace import ROOT


@pytest.mark.feature("instruction-register-engine")
@pytest.mark.parametrize("namespace", ["seat:eng-1", "culture:swarm", "separate%3Anamespace"])
def test_hive_member_can_write_instruction_vectors(namespace: str) -> None:
    patterns = [pattern[1:] for pattern in auth._acl_keys("m1") if pattern.startswith("~")]

    assert any(fnmatchcase(f"{ROOT}:instruction-register:{namespace}", pattern) for pattern in patterns)


@pytest.mark.feature("instruction-register-engine")
def test_hive_worker_key_names_its_writer_command() -> None:
    page = (Path(__file__).resolve().parents[2] / "docs" / "pillars" / "hives.md").read_text()
    assert "\n### Worker keys\n" in page
    section = page.split("\n### Worker keys\n", 1)[1].split("\n### ", 1)[0]
    rows = [line for line in section.splitlines() if line.startswith("| `agentihooks instructions register` |")]

    assert "instruction-register:*" in auth.WORKER_KEYS
    assert DELEGATED_CLIS["instructions"] == "scripts.instruction_register.cli"
    assert len(rows) == 1
    assert "`instruction-register:<namespace>`" in rows[0]
    assert "`instruction-register:<namespace>:registrations`" in rows[0]
