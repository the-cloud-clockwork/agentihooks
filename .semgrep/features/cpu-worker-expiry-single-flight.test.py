class CancelOnly:
    def _run(self, timer: object) -> None:
        try:
            work()
        finally:
            # ruleid: feature-cpu-worker-expiry-single-flight
            timer.cancel()


class WaitForAnotherTimer:
    def _run(self, timer: object, other: object) -> None:
        try:
            work()
        finally:
            # ruleid: feature-cpu-worker-expiry-single-flight
            timer.cancel()
            other.join()


class BoundedJoin:
    def _run(self, timer: object) -> None:
        try:
            work()
        finally:
            # ruleid: feature-cpu-worker-expiry-single-flight
            timer.cancel()
            timer.join(1)


class FinishExpiry:
    def _run(self, timer: object) -> None:
        try:
            work()
        finally:
            # ok: feature-cpu-worker-expiry-single-flight
            timer.cancel()
            timer.join()
