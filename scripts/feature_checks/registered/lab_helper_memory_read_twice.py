def lab_helper_memory_read_twice() -> bool:
    from pathlib import Path
    from typing import cast
    from unittest.mock import MagicMock

    from scripts.feature_checks import loaded_modules

    with loaded_modules.lent(loaded_modules.absent()):
        from scripts.ci_lab import sandbox

    before = ("VmRSS: 500 kB\nVmHWM: 500 kB\n", "Pss: 400 kB\nPrivate_Dirty: 300 kB\n")
    after = ("VmRSS: 400 kB\nVmHWM: 500 kB\n", "Pss: 200 kB\nPrivate_Dirty: 200 kB\n")
    folders: dict[str, MagicMock] = {}
    readings: list[tuple[MagicMock, int]] = []
    for pid, parent, first in ((10, 1, before), (11, 10, after)):
        files = {name: MagicMock(spec=Path) for name in ("stat", "status", "smaps_rollup")}
        files["stat"].read_text.return_value = f"{pid} (helper) S {parent} {pid} 10 0\n"
        for name, initial, refreshed in zip(("status", "smaps_rollup"), first, after, strict=True):
            texts = (initial, refreshed, refreshed) if pid == 11 else (initial, refreshed)
            files[name].read_text.side_effect = texts
            readings.append((files[name].read_text, len(texts)))
        folder = MagicMock(spec=Path)
        folder.name = str(pid)
        folder.__truediv__.side_effect = files.__getitem__
        folders[str(pid)] = folder
    proc = MagicMock(spec=Path)
    proc.iterdir.return_value = tuple(folders.values())
    proc.__truediv__.side_effect = folders.__getitem__
    measured = sandbox.tree_bytes(10, cast(Path, proc))
    return measured == 400 * 1024 and all(read.call_count == wanted for read, wanted in readings)


check = lab_helper_memory_read_twice
