"""Live check that the installed ledger reads of all task rows, of one ledger and of every ledger end their database
transaction before they assemble the fetched rows."""

from pathlib import Path
from tempfile import TemporaryDirectory


def ended() -> bool:
    """Whether each of the three reads returns its stored parts and held no open transaction while assembling them."""
    from scripts.swarm_ledger import storage

    with TemporaryDirectory() as folder:
        return storage.reads_commit_first(Path(folder))
