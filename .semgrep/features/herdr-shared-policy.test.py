from pathlib import Path


# ruleid: feature-herdr-shared-policy
def check(exe: str | None, path: Path) -> int:
    return int(exe is None or not path.exists())


# ok: feature-herdr-shared-policy
def check(exe: str | None, path: Path) -> int:
    policy = load()
    return int(exe != policy["artifact"]["version_output"] or not path.exists())
