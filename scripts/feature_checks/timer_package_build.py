"""Live check that the timer service follows the build of an installed package, asked of the installed service with a
package folder and stand in runners of its own."""

import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

BUILDS = ("a" * 40, "b" * 40)


class _Runner:
    """A stand in for the runner process, which lives until the service ends it."""

    pid = 0
    returncode = 0

    def __init__(self) -> None:
        self.ended = False

    def poll(self) -> int | None:
        return 0 if self.ended else None

    def terminate(self) -> None:
        self.ended = True

    def wait(self) -> int:
        return 0


def _installed(root: Path, commit: str) -> Path:
    info = root / "agentihooks-0.0.0.dist-info"
    info.mkdir(parents=True, exist_ok=True)
    (info / "direct_url.json").write_text(json.dumps({"vcs_info": {"commit_id": commit}}))
    return info / "INSTALLER"


def followed() -> bool:
    """Whether the service kept its runner over a half replaced package and moved it once the new build was whole."""
    from scripts.scheduler import service

    old, new = BUILDS
    runners: list[_Runner] = []
    seen: list[tuple[str, int]] = []
    with TemporaryDirectory() as folder:
        home, root = Path(folder), Path(folder) / "site-packages"
        done = _installed(root, old)
        done.touch()

        class Stop(Event):
            """Acts in the seconds between two looks of the service: an update starts, ends, and the service stops."""

            def wait(self, timeout: float | None = None) -> bool:
                seen.append((json.loads((home / service.RECORD).read_text())["revision"], len(runners)))
                if len(seen) == 1:
                    done.unlink()
                    _installed(root, new)
                if len(seen) == 3:
                    done.touch()
                return len(seen) == 6

        def start(*_args: object, **_kwargs: object) -> _Runner:
            runners.append(_Runner())
            return runners[-1]

        def answer(*_args: object, **_kwargs: object) -> SimpleNamespace:
            return SimpleNamespace(returncode=0)

        processes = SimpleNamespace(
            Popen=start, run=answer, DEVNULL=subprocess.DEVNULL, SubprocessError=subprocess.SubprocessError
        )
        with (
            patch.object(service, "ROOT", root),
            patch.object(service, "runtime_dir", lambda *_args: home),
            patch.object(service, "subprocess", processes),
            patch.dict("os.environ", {service.UNIT_ENV: "", service.STARTER: ""}),
        ):
            service.supervise(Stop())
    return seen == [(old, 1), (old, 1), (old, 1), (new, 1), (new, 2), (new, 2)]
