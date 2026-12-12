import os
import time


def pytest_configure(config: object) -> float:
    # ruleid: feature-queue-leg-capture-step-deadline
    return time.monotonic() + 660


class AbsoluteDeadline:
    def pytest_configure(self, config: object) -> float:
        # ok: feature-queue-leg-capture-step-deadline
        return float(os.environ["CI_LEG_CAPTURE_DEADLINE"])
