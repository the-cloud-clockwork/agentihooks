"""Live check that the installed ledger reads of all task rows, of one ledger, of every ledger and of a whole ledger
end their database transaction before they build what they fetched."""

from pathlib import Path
from tempfile import TemporaryDirectory


def ended() -> bool:
    """Whether each of the four reads returns its stored parts and held no open transaction while building them."""
    from scripts.swarm_ledger import storage

    with TemporaryDirectory() as folder:
        return storage.reads_commit_first(Path(folder))
