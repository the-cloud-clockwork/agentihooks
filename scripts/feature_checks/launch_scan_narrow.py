"""Live check that the launch inventory can read the starts of one file alone and looks for a recorder only in a file
where a start detaches, over two made up files."""

from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

ATTACHED, DETACHED = "scripts/attached.py", "scripts/detached.py"
STARTS = {
    ATTACHED: "import subprocess\ndef start():\n    subprocess.Popen(['one'])\n",
    DETACHED: "import subprocess\ndef start():\n    subprocess.Popen(['two'], start_new_session=True)\n",
}


def narrow() -> bool:
    """Whether each file gives its own start, no recorder is looked for in the attached one and the detached one is
    still named as without a record."""
    from scripts import process_launch_inventory as inventory

    looks: list[str] = []
    records = inventory.Starts.records

    def watched(starts: inventory.Starts, node: Any) -> bool:
        looks.append(starts.path)
        return records(starts, node)

    with TemporaryDirectory() as folder, patch.object(inventory.Starts, "records", watched):
        for name, text in STARTS.items():
            (Path(folder) / name).parent.mkdir(exist_ok=True)
            (Path(folder) / name).write_text(text)
        found = {name: inventory.python_starts(Path(folder), name) for name in STARTS}
    sites = [(name, site.key.split(":")[0], site.unrecorded) for name, listed in found.items() for site in listed]
    return sites == [(ATTACHED, ATTACHED, False), (DETACHED, DETACHED, True)] and set(looks) == {DETACHED}
