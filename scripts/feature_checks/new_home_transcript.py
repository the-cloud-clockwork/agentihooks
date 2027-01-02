"""Live check that the launch check of a hive passes the transcript folder of a home that never held a session, and
still refuses a folder it cannot write."""

from pathlib import Path
from tempfile import TemporaryDirectory


def passes_new_home() -> bool:
    from scripts.hive import join_checks

    def ready(folder: str) -> bool:
        return join_checks.checked(lambda: join_checks.transcript_ready(folder))

    with TemporaryDirectory() as temporary:
        home = Path(temporary)
        (home / "file").touch()
        (home / "link").symlink_to(home / "gone")
        refused = ("", str(home / "file" / "session"), str(home / "link" / "session"))
        return ready(str(home / "projects" / "session")) and not any(map(ready, refused))
