"""Live check that a quick seat starts again under the name its master gave it, asked of the installed code over a crew
made up for it, with no pane, agent or session of this computer read or touched."""

from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts import herdr_host, launch_admission, terminate_agent
from scripts.quick import launch, names, paths, registry
from scripts.quick.guard import QuickError

SEAT, PANE = "eng-1", "probe"


class _Crew:
    """One seat whose agent runs, and the names its agents were ended by and started under."""

    def __init__(self, home: str) -> None:
        self.environ = {"HOME": home, "AGENTIHOOKS_HOME": home}
        self.folder = Path(home) / "probe"
        self.running = True
        self.ended: list[str] = []
        self.started: list[str] = []
        name = names.crew("quick-probe", ["master", SEAT], "probe-writer", None, "", self.environ)[1]
        seat = registry.Seat(2, SEAT, PANE, "claude", name)
        registry.save(self.folder, registry.Swarm("quick-probe", home, (seat,)))
        paths.create(self.folder, [SEAT])

    def bare(self, pane_id: str) -> bool:
        return not self.running

    def end(self, name: str) -> None:
        self.ended.append(name)
        self.running = False

    def start(self, arguments: list[str], environ: dict[str, str]) -> int:
        self.started.append(arguments[arguments.index("--name") + 1])
        self.running = True
        return 0 if registry.bind(self.folder, SEAT, PANE, f"session-{len(self.started)}") else 1

    def force(self) -> None:
        launch.force(
            self.folder, SEAT, self.environ, bare=self.bare, end=self.end, start=self.start, sleep=lambda seconds: None
        )

    def refuses(self, name: str) -> bool:
        try:
            names.renamed(self.folder, SEAT, name, self.environ)
        except QuickError:
            return True
        return False


@contextmanager
def _crew() -> Generator[_Crew, None, None]:
    with (
        TemporaryDirectory() as home,
        patch.object(herdr_host, "rename_agent", return_value=True),
        patch.object(launch_admission, "check", return_value=True),
        patch.object(launch, "exited", return_value=[]),
        patch.object(terminate_agent, "sessions", return_value=[]),
    ):
        yield _Crew(home)


def kept() -> bool:
    """Whether a forced relaunch keeps the given name, a new name takes over only once the old agent ended by the old
    one, and the name of a swarm agent is refused."""
    with _crew() as crew:
        crew.force()
        registry.ask_name(crew.folder, SEAT, names.renamed(crew.folder, SEAT, "probe-reader", crew.environ))
        crew.force()
        crew.force()
        return (
            crew.ended == ["probe-writer", "probe-writer", "probe-reader"]
            and crew.started == ["probe-writer", "probe-reader", "probe-reader"]
            and crew.refuses("master@probe")
        )
