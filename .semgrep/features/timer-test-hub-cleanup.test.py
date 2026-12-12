def test_timer_callbacks_receive_the_current_lease_guard(monkeypatch: object) -> None:
    hub = HubRunner()
    # ruleid: feature-timer-test-hub-cleanup
    hub.run_once(timeout_ms=0)


def clean() -> None:
    def test_timer_callbacks_receive_the_current_lease_guard(monkeypatch: object) -> None:
        hub = HubRunner()
        try:
            # ok: feature-timer-test-hub-cleanup
            hub.run_once(timeout_ms=0)
        finally:
            hub.stop()
