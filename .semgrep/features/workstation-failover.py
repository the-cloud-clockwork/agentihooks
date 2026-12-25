import time


def unbounded() -> None:
    # ruleid: feature-workstation-failover-bounded-host
    while True:
        time.sleep(1)


def bounded(deadline: float) -> None:
    # ok: feature-workstation-failover-bounded-host
    while time.monotonic() < deadline:
        time.sleep(1)
