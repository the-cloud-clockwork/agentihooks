import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from scripts import ci_prepush
from scripts.ci_prepush import fresh_checks_proof
from scripts.feature_checks.prepush_fresh_checks import REMOTE, _answers, _commit, _git
from scripts.swarm import naming


def observes() -> bool:
    with TemporaryDirectory() as folder:
        root = Path(folder)
        old, new = (naming.plain(naming.build("engineer", "000000", number)) for number in (1, 2))
        _git(root, "init", "-q", "-b", "base")
        _commit(root, "A = 1\n")
        _git(root, "remote", "add", "origin", REMOTE)
        _git(root, "switch", "-q", "-c", old)
        head = _commit(root, "A = 2\n")
        _git(root, "update-ref", f"refs/remotes/origin/{old}", head)
        _git(root, "branch", f"--set-upstream-to=origin/{old}")
        _git(root, "branch", "-m", new)
        command = ci_prepush._fresh_checks_command(root, "base", "")
        if not command or command[command.index("--branch") + 1] != new:
            return False
        if ci_prepush._fragment_branch(root, "base") != old:
            return False

        def answer(path: str) -> bytes:
            if "/workflows/" in path:
                query = parse_qs(urlsplit(path).query)
                return _answers(head if query.get("head_sha") == [head] else "", path)
            if "/commits/" in path:
                return json.dumps({"check_runs": []}).encode()
            return _answers(head, path)

        with patch.object(fresh_checks_proof, "_read", side_effect=answer):
            green = fresh_checks_proof.refusals(root, "base", "probe/probe", new)
        with patch.object(fresh_checks_proof, "_read", return_value=b'{"workflow_runs": [], "check_runs": []}'):
            missing = fresh_checks_proof.refusals(root, "base", "probe/probe", new)
        return not green and fresh_checks_proof.TEST in missing
