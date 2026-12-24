from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.swarm import publish
from tests.swarm.test_publish import GATE, fake_python, git, publication, repository

pytestmark = pytest.mark.unit
_fixtures = (publication, repository)


@pytest.mark.feature("prepush-changelog-fragments")
@pytest.mark.parametrize(
    ("note", "command"),
    [("engineer-test", "-m scripts.ci_prepush --branch engineer-test"), ("engineer-other", GATE)],
)
def test_publish_requires_no_second_fragment_once_dev_holds_the_branchs_own(
    publication: SimpleNamespace,  # noqa: F811
    tmp_path: Path,
    note: str,
    command: str,
) -> None:
    (publication.repo / "changelog.d").mkdir()
    (publication.repo / "changelog.d" / f"{note}.md").write_text("### Fixed\n\n- One thing.\n")
    git(publication.repo, "add", "changelog.d")
    git(publication.repo, "commit", "-qm", "Land the note")
    git(publication.repo, "push", "-q", "origin", "dev")
    log = tmp_path / "venv.log"
    fake_python(publication.repo.parent / ".venv" / "bin" / "python", log, True)

    publish.publish(
        "swarm", publication.agent, str(publication.repo), publication.ledger, "Change chosen", ["chosen.txt"]
    )

    assert log.read_text().splitlines()[-1] == command
