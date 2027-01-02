import os
import tempfile
import time
from contextlib import suppress
from pathlib import Path
from unittest.mock import patch


def rotates() -> bool:
    from scripts.gates import spent_files
    from scripts.gates.subagents import SubagentBudget
    from scripts.swarm import naming

    slug = naming.build("ci", "123456", 1)
    names = [f"t{number:03d}" for number in range(spent_files.ASKED + 1)]
    observed: list[tuple[list[str], str]] = []
    now = time.time()
    old = now - spent_files.TASK_KEPT_S - 1
    with tempfile.TemporaryDirectory() as root:
        gates = Path(root)
        folders = [gates / SubagentBudget.name / "counts" / name for name in names]
        for folder in folders:
            folder.mkdir(parents=True)
            counter = folder / "launches"
            counter.write_text("1", encoding="utf-8")
            for path in (counter, folder):
                os.utime(path, (old, old))

        def read(slug: str, *, ids: list[str], fields: tuple[str, ...]) -> list[dict[str, str]]:
            observed.append((ids.copy(), (gates / spent_files.MARK).read_text(encoding="utf-8")))
            if len(observed) == 1:
                raise TimeoutError("probe ledger unavailable")
            return [{"id": name, "state": "running"} for name in ids]

        with (
            patch.object(spent_files.log, "gates_dir", return_value=gates),
            patch.object(spent_files.LedgerClient, "tasks_where", side_effect=read),
        ):
            for number in range(2):
                at = now + number * (spent_files.EVERY_S + 1)
                with suppress(TimeoutError):
                    spent_files.clean(slug, at)
                os.utime(gates / spent_files.MARK, (at, at))
        expected = [names[: spent_files.ASKED], names[spent_files.ASKED :] + names[: spent_files.ASKED - 1]]
        return (
            [ids for ids, _ in observed] == expected
            and all(cursor == ids[-1] for ids, cursor in observed)
            and set().union(*(set(ids) for ids, _ in observed)) == set(names)
            and all((folder / "launches").read_text(encoding="utf-8") == "1" for folder in folders)
        )


check = rotates
