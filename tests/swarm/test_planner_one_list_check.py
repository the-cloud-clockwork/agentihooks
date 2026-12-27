"""The live check of the planner's one list answers no once a file is left out by its place or a circle ends a search."""

import pytest

from scripts import dep_names
from scripts.feature_checks import planner_one_list
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("gate-follows-changed-names")
def test_the_registered_check_sees_every_file_named() -> None:
    assert fresh_proof.CHECKS["planner-one-list"] is planner_one_list.holds
    assert planner_one_list.holds()


@pytest.mark.feature("gate-follows-changed-names")
def test_the_registered_check_fails_once_the_limit_cuts_inside_a_wave(monkeypatch: pytest.MonkeyPatch) -> None:
    live = dep_names.Names.live

    def cut(self: dep_names.Names, path: str, origin: str, near: set[str]) -> list[dep_names.Flow]:
        return live(self, path, origin, near)[: dep_names.HANDS]

    monkeypatch.setattr(dep_names.Names, "live", cut)
    assert not planner_one_list.holds()


@pytest.mark.feature("gate-follows-changed-names")
def test_the_registered_check_fails_once_a_name_of_the_circle_is_told_no(monkeypatch: pytest.MonkeyPatch) -> None:
    leads = dep_names.Names.leads

    def early(self: dep_names.Names, target: str, origin: str) -> bool:
        return target != "scripts.two.VALUE" and leads(self, target, origin)

    monkeypatch.setattr(dep_names.Names, "leads", early)
    assert not planner_one_list.holds()
