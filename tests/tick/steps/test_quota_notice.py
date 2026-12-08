import pytest

from scripts.tick import registry


@pytest.mark.feature("quota-compute-on-a-bounded-cpu-worker")
def test_quota_notice() -> None:
    steps = {step.name: step for wave in registry.waves() for step in wave}
    quota = steps["quota notice"]

    assert not getattr(quota, "placing", False)
    assert quota.needs >= {"codex hook order", "master down", "tick master", "master scale", "seat alarm"}
    assert "quota notice" in steps["dispatch seat"].needs
    assert quota.group == "placement notices"
