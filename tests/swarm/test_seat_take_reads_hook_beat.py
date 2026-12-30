from unittest.mock import patch

import pytest

from scripts.feature_checks import seat_take_reads_hook_beat as probe
from scripts.swarm import master_start


@pytest.mark.parametrize("path", probe.PATHS)
@pytest.mark.parametrize("age", [1, 119_999])
@pytest.mark.parametrize("hive", ["", "home"])
@pytest.mark.feature("seat-take-reads-hook-beat")
def test_a_master_missing_from_live_names_keeps_its_seat_while_its_hooks_beat(path: str, age: int, hive: str) -> None:
    assert probe.play(path, age, hive=hive).kept


@pytest.mark.parametrize("path", probe.PATHS)
@pytest.mark.parametrize("age", [120_000, 120_001, None])
@pytest.mark.feature("seat-take-reads-hook-beat")
def test_an_expired_master_is_replaced_and_the_rule_and_beat_age_are_logged(
    path: str, age: int | None, capsys: pytest.CaptureFixture[str]
) -> None:
    played = probe.play(path, age)
    assert not played.kept
    captured = capsys.readouterr()
    output = " ".join(played.actions) + captured.out + captured.err
    assert f"rule={path}" in output
    assert f"beat_age_ms={age if age is not None else 'never'}" in output


@pytest.mark.feature("seat-take-reads-hook-beat")
def test_a_starting_master_past_its_launch_deadline_keeps_a_recent_hook_beat() -> None:
    assert probe.play("finish_dead", 1, state="starting").kept
    assert not probe.play("finish_dead", 120_000, state="starting").kept


@pytest.mark.feature("seat-take-reads-hook-beat")
def test_the_registered_fresh_check_plays_all_three_paths() -> None:
    from scripts.feature_checks.registered.seat_take_reads_hook_beat import check

    assert check()


@pytest.mark.feature("seat-take-reads-hook-beat")
def test_the_fresh_check_detects_ignoring_the_own_hook_beat() -> None:
    with patch.object(master_start, "beat_at", return_value=0):
        assert not probe.check()


@pytest.mark.feature("seat-take-reads-hook-beat")
def test_the_fresh_check_detects_retiring_an_unreported_dead_master_before_recovery() -> None:
    from scripts.swarm import dead_resume

    with patch.object(dead_resume, "skip_binding", return_value=False):
        assert not probe.check()
