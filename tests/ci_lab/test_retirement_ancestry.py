import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from tests.ci_lab.test_scheduler import HEAD_A, HEAD_B, REPO
from tests.ci_lab.test_scheduler_retire import _mirror


@pytest.mark.feature("lab-obsolete-merged-retirement")
@pytest.mark.parametrize("code", [0, 1, 128])
def test_replacement_ancestry_bounds_git_and_preserves_unknown_result_details(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    expander = _mirror(tmp_path)
    mirror = Mock(store=tmp_path)
    monkeypatch.setattr(expander, "_mirror", Mock(return_value=mirror))
    arguments = ["git", "-C", str(tmp_path), "merge-base", "--is-ancestor", HEAD_A, HEAD_B]
    runner = Mock(return_value=subprocess.CompletedProcess[str](arguments, code))
    monkeypatch.setattr(subprocess, "run", runner)
    if code == 128:
        with pytest.raises(subprocess.CalledProcessError) as error:
            expander.descends(REPO, HEAD_A, HEAD_B)
        assert error.value.returncode == 128
        assert error.value.cmd == arguments
    else:
        assert expander.descends(REPO, HEAD_A, HEAD_B) is (code == 0)
    assert runner.call_args.args[0] == arguments
    assert runner.call_args.kwargs["timeout"] == 30.0
    assert runner.call_args.kwargs["capture_output"] is True


@pytest.mark.feature("lab-obsolete-merged-retirement")
def test_missing_head_reachability_keeps_a_bounded_quiet_git_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    expander = _mirror(tmp_path)
    monkeypatch.setattr(expander, "_mirror", Mock(return_value=Mock(store=tmp_path)))
    monkeypatch.setattr(expander, "_dev_head", Mock(return_value=HEAD_B))
    listing = subprocess.CompletedProcess[str]([], 0, stdout=f"{HEAD_B}\trefs/heads/dev\n")
    runner = Mock(side_effect=[listing, subprocess.CompletedProcess[str]([], 1)])
    monkeypatch.setattr(subprocess, "run", runner)
    assert expander.reachable(REPO, HEAD_A) is False
    assert runner.call_args.kwargs["timeout"] == 30.0
    assert runner.call_args.kwargs["capture_output"] is True


@pytest.mark.feature("lab-obsolete-merged-retirement")
def test_development_head_listing_is_bounded_before_mirror_fetch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    expander = _mirror(tmp_path)
    mirror = Mock(environ={})
    runner = Mock(return_value=subprocess.CompletedProcess[str]([], 0, stdout=f"{HEAD_B}\trefs/heads/dev\n"))
    monkeypatch.setattr(subprocess, "run", runner)
    assert expander._dev_head(REPO, mirror) == HEAD_B
    assert runner.call_args.kwargs["timeout"] == 30.0
    mirror.fetch.assert_called_once_with(HEAD_B)


@pytest.mark.feature("lab-retire-keeps-merged-groups")
@pytest.mark.parametrize("unavailable", [False, True])
def test_dev_reachability_bounds_candidate_fetch_and_preserves_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unavailable: bool
) -> None:
    expander = _mirror(tmp_path)
    failure = subprocess.TimeoutExpired("git fetch", 30.0)
    mirror = Mock()
    if unavailable:
        mirror.fetch.side_effect = failure
    ancestry = Mock(return_value=False)
    monkeypatch.setattr(expander, "_mirror", Mock(return_value=mirror))
    monkeypatch.setattr(expander, "_dev_head", Mock(return_value=HEAD_B))
    monkeypatch.setattr(expander, "descends", ancestry)
    if unavailable:
        with pytest.raises(subprocess.TimeoutExpired) as error:
            expander.dev_reaches(REPO, HEAD_A)
        assert error.value is failure
        ancestry.assert_not_called()
    else:
        assert expander.dev_reaches(REPO, HEAD_A) is False
        ancestry.assert_called_once_with(REPO, HEAD_A, HEAD_B)
    mirror.fetch.assert_called_once_with(HEAD_A, timeout=30.0)
