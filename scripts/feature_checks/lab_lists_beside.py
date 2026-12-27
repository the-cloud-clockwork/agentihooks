"""Whether the CI lab stores the lists of a new grade beside each other and waits for the last of them, live."""

from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, BrokenBarrierError

UNITS = 3
WAIT_S = 5.0


def lists_stored_together() -> bool:
    """Whether every list is on its way before the first is stored, and all are stored once the wait for them ends."""
    from scripts.ci_lab.manifest_cache import Storing
    from scripts.ci_lab.objects import LocalObjects, unit_path
    from scripts.ci_lab.units import Unit

    together = Barrier(UNITS)

    class Met(LocalObjects):
        """A store whose writes wait for each other."""

        def write_once(self, path: str, data: bytes) -> bool:
            """Write once all the writes have begun."""
            together.wait(WAIT_S)
            return super().write_once(path, data)

    units = [Unit("test", f"test-v1-{number:064x}", (f"tests/test_{number}.py",), "{}") for number in range(UNITS)]
    with TemporaryDirectory() as folder:
        objects = Met(Path(folder))
        lists = Storing(objects)
        lists.begin(units)
        try:
            written = lists.keep(units)
        except BrokenBarrierError:
            return False
        return written == UNITS and all(objects.exists(unit_path(each.kind, each.key, "manifest")) for each in units)
