import subprocess
from pathlib import Path

import pytest

from hooks.context import profile_chain
from scripts.feature_checks import bundle_promotion_server_error
from scripts.swarm import fresh_proof
from tests.swarm.test_bundle_cancelled_promotion_check import POLICY, bundle


@pytest.mark.feature("bundle-promotion-server-error-fresh-proof")
def test_bundle_promotion_server_error_check_is_registered() -> None:
    assert fresh_proof.CHECKS["bundle-promotion-server-error"] is bundle_promotion_server_error.check


@pytest.mark.feature("bundle-promotion-server-error-fresh-proof")
def test_replay_passes_on_a_bounded_repeat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(profile_chain, "bundle_path", lambda *args: bundle(tmp_path))
    assert bundle_promotion_server_error.check()


@pytest.mark.feature("bundle-promotion-server-error-fresh-proof")
@pytest.mark.parametrize(
    ("kept", "lost"),
    [
        ("tries === 3", "tries === 0"),
        ("tries === 3", "tries === 4"),
        ("await sleep(5000)", "await sleep(20000)"),
        ("!(error.status >= 500)", "false"),
        ("pull = await look();\n    }", "}"),
        ("head.sha === 'snapshot'", "true"),
        ("await github.rest.pulls.merge({});", ""),
    ],
    ids=[
        "no repeat",
        "one repeat too many",
        "past the minute",
        "refusal repeated",
        "no look",
        "another head",
        "no merge",
    ],
)
def test_replay_refuses_a_lost_protection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kept: str, lost: str
) -> None:
    assert kept in POLICY
    monkeypatch.setattr(profile_chain, "bundle_path", lambda *args: bundle(tmp_path, POLICY.replace(kept, lost)))
    assert not bundle_promotion_server_error.check()


@pytest.mark.feature("bundle-promotion-server-error-fresh-proof")
def test_replay_refuses_a_missing_bundle_script_or_node(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(profile_chain, "bundle_path", lambda *args: None)
    assert not bundle_promotion_server_error.check()
    monkeypatch.setattr(profile_chain, "bundle_path", lambda *args: tmp_path)
    assert not bundle_promotion_server_error.check()
    bundle(tmp_path)

    def missing(*args: object, **kwargs: object) -> None:
        raise FileNotFoundError("node")

    monkeypatch.setattr(subprocess, "run", missing)
    assert not bundle_promotion_server_error.check()
