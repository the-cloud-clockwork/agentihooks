import pytest

pytestmark = pytest.mark.unit

SESSION = "4242"


@pytest.fixture
def installations(tmp_path, monkeypatch):
    from hooks.context import branch_guard
    from scripts.swarm_v2 import keyspace

    homes = (tmp_path / "first", tmp_path / "second")

    def use(home):
        monkeypatch.setattr("hooks.config.AGENTIHOOKS_HOME", home)
        monkeypatch.setattr(branch_guard, "AGENTIHOOKS_HOME", home)
        monkeypatch.setenv("AGENTIHOOKS_HOME", str(home))
        return keyspace.installation(home)

    return homes, use


def test_two_installations_with_one_session_number_keep_separate_hook_state(installations, tmp_path):
    from hooks.context import branch_guard, file_read_cache, retry_breaker
    from hooks.observability import event_relay

    (first, second), use = installations
    read = tmp_path / "read.txt"
    read.write_text("x")
    failing = {"count": 3, "last_error_key": "e", "last_error_text": "boom", "last_input": "ls"}

    use(first)
    file_read_cache.mark_file_read(SESSION, str(read))
    retry_breaker._set_state(SESSION, "op", failing)
    branch_guard.set_branch_signal(SESSION)
    event_relay._save_position(SESSION, 100)

    use(second)
    assert file_read_cache.was_file_read(SESSION, str(read)) is False
    assert retry_breaker._get_state(SESSION, "op") == retry_breaker._default_state()
    assert branch_guard._has_branch_signal(SESSION) is False
    assert event_relay._load_position(SESSION) == 0
    event_relay._save_position(SESSION, 7)

    use(first)
    assert file_read_cache.was_file_read(SESSION, str(read)) is True
    assert retry_breaker._get_state(SESSION, "op") == failing
    assert branch_guard._has_branch_signal(SESSION) is True
    assert event_relay._load_position(SESSION) == 100


def test_the_event_relay_keeps_its_position_in_the_default_home(tmp_path, monkeypatch):
    from hooks.observability import event_relay

    monkeypatch.delenv("AGENTIHOOKS_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    assert event_relay._position_file(SESSION) == tmp_path / ".agentihooks" / "event_relay_positions" / f"{SESSION}.pos"
