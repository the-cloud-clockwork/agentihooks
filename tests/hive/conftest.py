import pytest


@pytest.fixture(autouse=True)
def _tool_servers_up(monkeypatch):
    from scripts import mcp_daemon, serena_router_daemon

    monkeypatch.setattr(serena_router_daemon, "ensure", lambda: True)
    monkeypatch.setattr(mcp_daemon, "ensure", lambda: True, raising=False)


@pytest.fixture
def codes_in_order(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hands out the first free code of a fixed list instead of a random one."""
    from scripts.hive import names

    order = ("hive-ab23", "hive-cd45", "hive-ef67", "hive-gh78")
    monkeypatch.setattr(names, "fresh", lambda held: next(name for name in order if name not in held))


@pytest.fixture(autouse=True)
def _no_headroom_thread(monkeypatch):
    from scripts.hive import daemon

    monkeypatch.setattr(daemon, "publish_headroom", lambda redis, waiter, local_id, stop: None)
    monkeypatch.setattr(daemon, "publish_herdr_stats", lambda redis, waiter, local_id, stop: None)
    monkeypatch.setattr(daemon, "RESTORE", {})


@pytest.fixture(autouse=True)
def no_clone_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    """The background clone outlives the loop a test runs, and then fails whichever test comes next."""
    from scripts.hive import daemon

    monkeypatch.setattr(daemon, "start_holding", lambda: None)


@pytest.fixture(autouse=True)
def no_counting_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    """The thread that counts the running agents never ends by itself and would outlive the loop a test runs."""
    from scripts.hive import daemon

    monkeypatch.setattr(daemon, "start_counting", lambda: None)


@pytest.fixture(autouse=True)
def no_front_door_lease(monkeypatch: pytest.MonkeyPatch) -> None:
    """A beat test hands over a bare object as its store, which holds no swarm to renew a lease for."""
    from scripts.hive import front_beat

    monkeypatch.setattr(front_beat, "renew", lambda redis, hive: None)


@pytest.fixture(autouse=True)
def _no_bus_scheduler_state(monkeypatch):
    from scripts.events import scheduler_state

    monkeypatch.setattr(scheduler_state, "open_scheduler_state", lambda bucket: pytest.fail(f"opened bus {bucket}"))
