import os

import pytest

from scripts.feature_checks import one_silent_hook
from scripts.inbox import hook_records
from scripts.swarm import fresh_proof


@pytest.mark.feature("one-silent-hook-holds-no-host")
@pytest.mark.parametrize("fault", ["first failure holds host", "host never held", "failed hook retries"])
def test_the_fresh_check_rejects_broken_hook_failure_isolation(monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    check = fresh_proof.CHECKS["one-silent-hook-fails-alone"]
    assert check() is True
    if fault == "first failure holds host":
        monkeypatch.setattr(hook_records, "_silent", lambda url, *_: hook_records._remember(url))
    elif fault == "host never held":
        monkeypatch.setattr(hook_records, "_silent", lambda url, *_: hook_records._unanswered.add(url))
    else:
        monkeypatch.setattr(
            hook_records, "_silent", lambda url, *_: hook_records._remember(f"{url} gave one hook no answer")
        )
    assert check() is False


@pytest.mark.feature("one-silent-hook-holds-no-host")
def test_the_fresh_check_restores_the_live_hook_state_and_opening_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.events import config, nats

    unanswered = {"tls://outside.invalid:4222"}
    monkeypatch.setattr(hook_records, "_unanswered", unanswered)
    opening, settings, opener = hook_records._opened, hook_records._settings, nats.open_bus
    reporter = hook_records.report
    environ, home, cached = config.store_environ, os.environ.get("AGENTIHOOKS_HOME"), opening.cache_info()
    check = fresh_proof.CHECKS["one-silent-hook-fails-alone"]
    assert check is one_silent_hook.kept
    assert check() is True
    assert check() is True
    assert hook_records._unanswered is unanswered
    assert unanswered == {"tls://outside.invalid:4222"}
    assert hook_records._opened is opening
    assert opening.cache_info() == cached
    assert hook_records._settings is settings
    assert nats.open_bus is opener
    assert hook_records.report is reporter
    assert config.store_environ is environ
    assert os.environ.get("AGENTIHOOKS_HOME") == home
