"""The registered check of the test count job's token holds on this checkout and fails on each way back."""

from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts.feature_checks import count_token_minted as token_check
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

MINT = {"id": "app-token", "uses": "actions/create-github-app-token@v3.2.0"}
READ = {"run": "gh api", "env": {"GH_TOKEN": "${{ steps.app-token.outputs.token }}"}}
COUNT = {"run": "count"}


@pytest.mark.feature("test-count-mints-no-unread-token")
def test_the_live_check_is_registered_and_holds_here() -> None:
    assert fresh_proof.CHECKS["test-count-mints-no-token"] is token_check.held
    assert token_check.held() is True


@pytest.mark.feature("test-count-mints-no-unread-token")
@pytest.mark.parametrize(
    ("count", "collect", "holds"),
    [
        ([COUNT], [MINT, READ], True),
        ([MINT, COUNT], [MINT, READ], False),
        ([COUNT], [READ], False),
        ([COUNT], [MINT, COUNT], False),
        ([COUNT], [READ, MINT], False),
        ([COUNT], [MINT, MINT, READ], False),
    ],
    ids=["holds", "back-in-count", "gone-from-collect", "unread", "read-before-mint", "minted-twice"],
)
def test_the_live_check_fails_on_each_way_back(
    tmp_path: Path, count: list[dict[str, Any]], collect: list[dict[str, Any]], holds: bool
) -> None:
    workflows = tmp_path / ".github/workflows"
    workflows.mkdir(parents=True)
    jobs = {"test-count": {"steps": count}, "collect": {"steps": collect}}
    (workflows / "test.yml").write_text(yaml.safe_dump({"jobs": jobs}))
    assert token_check.held(tmp_path) is holds
