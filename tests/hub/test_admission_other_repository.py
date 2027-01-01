"""An admission of a task that works in another repository than the swarm's."""

from types import SimpleNamespace

import pytest

from scripts.swarm import dependency_branches
from tests.hub.test_admission import SLUG, ask
from tests.hub.test_admission import published_remote as published_remote
from tests.hub.test_admission import rig as rig
from tests.swarm_ledger.test_stacked_branch_readiness import Branches


@pytest.mark.feature("swarm-stacked-start-same-repository")
def test_a_task_of_another_repository_is_not_admitted_on_a_dependency_open_in_the_swarms(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, published_remote: Branches
) -> None:
    published_remote.ahead = {"repos/acme/app/compare/dev...feat-two": 1}
    monkeypatch.setattr(dependency_branches.store, "connect", lambda: rig.store)
    rig.store.update(SLUG, repo_origin="github.com/acme/app")
    rig.rows["t2"].update(state="claimed", branch="feat-two", branch_repo="https://github.com/acme/app.git")
    rig.rows["t1"].update(depends_on=["t2"], branch="mine", branch_repo="https://github.com/acme/bundle.git")

    assert "task" not in (rig.admitter.admit(SLUG, ask()) or {})
    rig.rows["t2"]["state"] = "done"
    assert rig.admitter.admit(SLUG, ask())["task"]["stack_base"] == []
