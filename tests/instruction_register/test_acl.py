from fnmatch import fnmatchcase

import pytest

from scripts.hive import auth
from scripts.swarm.keyspace import ROOT


@pytest.mark.feature("instruction-register-engine")
@pytest.mark.parametrize("namespace", ["seat:eng-1", "culture:swarm", "separate%3Anamespace"])
def test_hive_member_can_write_instruction_vectors(namespace: str) -> None:
    patterns = [pattern[1:] for pattern in auth._acl_keys("m1") if pattern.startswith("~")]

    assert any(fnmatchcase(f"{ROOT}:instruction-register:{namespace}", pattern) for pattern in patterns)
