from pathlib import Path

import pytest

from scripts.swarm import fresh_proof

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]


@pytest.mark.feature("mcp-same-list-told-to-nobody")
def test_the_same_list_check_is_registered_and_holds() -> None:
    from scripts.feature_checks import mcp_same_list

    assert fresh_proof.CHECKS["mcp-same-list-quiet"] is mcp_same_list.read
    assert mcp_same_list.read() is True


@pytest.mark.feature("mcp-same-list-told-to-nobody")
@pytest.mark.parametrize(("told", "holds"), [([0, 3], True), ([3, 6], False), ([0, 0], False), ([], False)])
def test_the_same_list_check_wants_silence_first_and_one_telling_after(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, told: list[int], holds: bool
) -> None:
    from scripts.feature_checks import mcp_same_list

    async def answered(_root: object) -> list[int]:
        return told

    monkeypatch.setattr(mcp_same_list, "_told", answered)
    assert mcp_same_list.probe(tmp_path) is holds
