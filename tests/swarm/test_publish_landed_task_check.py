import pytest

from scripts.feature_checks.registered import publish_landed_task
from scripts.swarm import publish

pytestmark = pytest.mark.unit


@pytest.mark.feature("swarm-publish-landed-task")
def test_the_registered_check_passes() -> None:
    assert publish_landed_task.check()


@pytest.mark.feature("swarm-publish-landed-task")
@pytest.mark.parametrize("names_pull", [False, True], ids=["pull-ignored", "commit-parsed"])
def test_the_registered_check_rejects_a_broken_link_reading(monkeypatch: pytest.MonkeyPatch, names_pull: bool) -> None:
    monkeypatch.setattr(publish, "names_pull", lambda task: names_pull)

    assert not publish_landed_task.check()
