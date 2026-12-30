def memory_room_helper() -> bool:
    from pathlib import Path
    from tempfile import TemporaryDirectory
    from types import SimpleNamespace
    from unittest.mock import patch

    from scripts import test_memory_room

    limit = 32 << 20
    readings = (limit - 1, limit, limit + 1)
    with TemporaryDirectory() as folder:
        with patch.object(
            test_memory_room.shutil, "disk_usage", side_effect=[SimpleNamespace(free=free) for free in readings]
        ):
            found = [test_memory_room.free_bytes(Path(folder)) >= limit for _ in readings]
    return found == [False, True, True]


check = memory_room_helper
