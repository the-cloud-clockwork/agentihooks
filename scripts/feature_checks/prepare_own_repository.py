from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts.swarm import publish


def selected() -> bool:
    with TemporaryDirectory(prefix="prepare-own-repository-") as folder:
        root = Path(folder)
        own, sibling, bundle = (root / name for name in ("agentihooks", ".github", "agentihooks-bundle"))
        (own / ".github" / "workflows").mkdir(parents=True)
        sibling.mkdir()
        bundle.mkdir()
        checkouts = {path.name: {path} for path in (own, sibling, bundle)}

        def found(name: str, repo: str) -> set[Path]:
            return checkouts.get(name, set())

        cases = [
            ({"territory": [".github/workflows/proofs.yml"]}, own),
            ({"territory": [".github"]}, own),
            ({"territory": [".github/workflows/proofs.yml", "agentihooks-bundle/profiles"]}, bundle),
            ({"branch_repo": "https://github.com/example/.github"}, sibling),
        ]
        with (
            patch.object(publish, "checkouts_named", side_effect=found),
            patch.object(publish, "same_owner", return_value=True),
        ):
            return all((publish.named_repositories(task, str(own)) or [own]) == [expected] for task, expected in cases)
