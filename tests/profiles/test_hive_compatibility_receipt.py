from pathlib import Path

import pytest


@pytest.mark.feature("hive-profile-compatibility")
@pytest.mark.parametrize(
    ("receipt", "accepted"),
    [
        ({"tree": "candidate-tree", "antoncore": "current-core", "hives": {"hive-three": ["image:old"]}}, True),
        ({"tree": "old-tree", "antoncore": "current-core", "hives": {"hive-three": ["image:old"]}}, False),
        ({"tree": "candidate-tree", "antoncore": "old-core", "hives": {"hive-three": ["image:old"]}}, False),
        ({"tree": "candidate-tree", "antoncore": "current-core", "hives": {}}, False),
    ],
)
def test_landing_requires_the_candidate_tree_and_current_hive_pins(receipt: dict[str, object], accepted: bool) -> None:
    from scripts.ci_prepush import hive_profiles

    assert hive_profiles.matches(receipt, "candidate-tree", "current-core") is accepted


@pytest.mark.feature("hive-profile-compatibility")
def test_publication_stays_open_but_bundle_landing_requires_compatibility() -> None:
    from scripts.ci_prepush import hive_profiles

    assert hive_profiles.needed("https://github.com/the-cloud-clockwork/agentihooks-bundle.git", True)
    assert not hive_profiles.needed("https://github.com/the-cloud-clockwork/agentihooks-bundle.git", False)
    assert not hive_profiles.needed("https://github.com/the-cloud-clockwork/agentihooks.git", True)


@pytest.mark.feature("hive-profile-compatibility")
def test_a_reusable_publication_stamp_cannot_skip_hive_verification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.ci_prepush import hive_profiles
    from scripts.swarm import landing

    monkeypatch.setattr(
        landing.publish, "git", lambda *_args: "https://github.com/the-cloud-clockwork/agentihooks-bundle.git"
    )
    monkeypatch.setattr(landing.ci_prepush, "lands", lambda _root: True)
    monkeypatch.setattr(hive_profiles, "verify", lambda _root: False)
    with pytest.raises(landing.SwarmError, match="pinned hive profile compatibility proof"):
        landing._check(tmp_path, "python", "candidate-head")
