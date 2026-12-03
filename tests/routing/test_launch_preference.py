import pytest

from scripts.routing import launch_preference

pytestmark = pytest.mark.feature("bare-login-fallback-preference")


def test_an_unset_preference_tries_the_pool_first(tmp_path):
    environ = {"AGENTIHOOKS_HOME": str(tmp_path)}
    assert launch_preference.preferred("claude", environ) == "pool"


def test_a_failure_is_remembered_and_read_back_fresh(tmp_path):
    environ = {"AGENTIHOOKS_HOME": str(tmp_path)}
    launch_preference.remember("claude", "bare", environ, now=1000.0)
    assert launch_preference.preferred("claude", environ, now=1000.0 + 60) == "bare"


def test_a_stale_bare_preference_is_ignored(tmp_path):
    environ = {"AGENTIHOOKS_HOME": str(tmp_path)}
    launch_preference.remember("claude", "bare", environ, now=1000.0)
    stale = 1000.0 + launch_preference.session_bands.FRESH_SECONDS + 1
    assert launch_preference.preferred("claude", environ, now=stale) == "pool"


def test_a_successful_pool_route_clears_a_stale_bare_preference(tmp_path):
    environ = {"AGENTIHOOKS_HOME": str(tmp_path)}
    launch_preference.remember("claude", "bare", environ, now=1000.0)
    launch_preference.remember("claude", "pool", environ, now=1001.0)
    assert launch_preference.preferred("claude", environ, now=1001.0 + 60) == "pool"


def test_each_harness_keeps_its_own_preference(tmp_path):
    environ = {"AGENTIHOOKS_HOME": str(tmp_path)}
    launch_preference.remember("claude", "bare", environ, now=1000.0)
    assert launch_preference.preferred("codex", environ, now=1000.0) == "pool"


def test_a_corrupt_preference_file_fails_open_to_the_pool(tmp_path):
    environ = {"AGENTIHOOKS_HOME": str(tmp_path)}
    launch_preference.path(environ).parent.mkdir(parents=True, exist_ok=True)
    launch_preference.path(environ).write_text("not json", encoding="utf-8")
    assert launch_preference.preferred("claude", environ) == "pool"
