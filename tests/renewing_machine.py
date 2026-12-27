"""The machine the tests of a master login play: one that may renew, though the test itself runs in a cluster pod."""

import pytest

from scripts import master_claude_login as login


@pytest.fixture(autouse=True)
def renewing_machine(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in login.POD_ENVS:
        monkeypatch.delenv(name, raising=False)
