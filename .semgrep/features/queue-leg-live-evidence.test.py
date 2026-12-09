from pathlib import Path


def append_completed(path: Path, value: str) -> None:
    with path.open("a") as stream:
        # ruleid: feature-queue-leg-live-evidence
        stream.write(value)


class Clean:
    def append_completed(self, path: Path, value: str) -> None:
        with path.open("a") as stream:
            # ok: feature-queue-leg-live-evidence
            stream.write(value)
            stream.flush()
