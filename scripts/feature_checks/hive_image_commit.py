"""Live check that the image a hive runs names the commit it was built from and the hive's own clone holds it."""

from scripts.feature_checks import hive_image_claude


def named() -> bool:
    """Whether the session start can place this image in the history; CannotTell where no worker image runs."""
    from scripts.swarm import fresh_proof
    from scripts.swarm.lab_start_check import CannotTell

    if not hive_image_claude.LOCK.is_file():
        raise CannotTell("cannot tell, this machine does not run the worker image")
    source = fresh_proof.SOURCE
    found = fresh_proof.runtime(source)
    if found is None:
        return False
    return fresh_proof.contains(source, found, f"https://github.com/{found.repo}/commit/{found.revision}")
