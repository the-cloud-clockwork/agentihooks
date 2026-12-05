from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm import cli, pr_wait, prompt, publish
from scripts.swarm.store import SwarmError
from tests.swarm import test_publish

repository = test_publish.repository
publication = test_publish.publication
lab = test_publish.lab
git = test_publish.git


def default_publish(
    publication: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    flags: tuple[str, ...] = (),
    accepted: Callable[[str, str], None] | None = None,
) -> dict:
    store: Any = SimpleNamespace(redis=object())
    monkeypatch.setattr(cli, "_worker", lambda store, args: publication.agent)
    monkeypatch.setattr(cli, "_local_repo", lambda store, slug: str(publication.repo))
    monkeypatch.setattr(cli, "LedgerClient", lambda: publication.ledger)
    monkeypatch.setattr(
        pr_wait,
        "lab_pushed",
        lambda redis, slug, agent, head, url: accepted(head, url) if accepted else None,
    )
    args = cli.build_parser().parse_args(["swarm", "publish", *flags, "-m", "Change chosen", "--", "chosen.txt"])
    return cli.publication_command(store, args)


@pytest.mark.feature("lab-remote-in-workspaces")
def test_default_publish_pushes_the_lab_grade_then_origin_without_polling(
    publication: SimpleNamespace, lab: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorded: list[tuple[str, str]] = []

    def accepted(head: str, url: str) -> None:
        assert test_publish._origin(publication) == ""
        assert git(lab, "rev-parse", "refs/grade/t1") == head
        recorded.append((head, url))

    monkeypatch.setattr(publish, "read_grade", lambda url: pytest.fail("default publication polled the lab"))
    result = default_publish(publication, monkeypatch, accepted=accepted)
    head = git(publication.root, "rev-parse", "HEAD")
    url = f"http://lab.invalid/grades/{head}"
    assert recorded == [(head, url)]
    assert result["lab_grade"] == url
    assert "lab_refused" not in result
    assert (lab / "pushed").read_text() == "refs/grade/t1 branch=engineer-test\n"
    assert test_publish._origin(publication).split()[0] == head


@pytest.mark.feature("lab-remote-in-workspaces")
def test_default_route_uses_the_selected_worktree_instead_of_the_cli_repository(
    publication: SimpleNamespace, lab: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    primary = publication.repo
    other = tmp_path / "other"
    git(tmp_path, "init", "-q", str(other))
    git(other, "remote", "add", "origin", str(tmp_path / "other.git"))
    publication.repo = other
    monkeypatch.setattr(publish, "publishing_root", lambda *args: (publication.root, primary, publication.task))
    result = default_publish(publication, monkeypatch)
    assert result["lab_grade"] == f"http://lab.invalid/grades/{result['head']}"
    assert git(lab, "rev-parse", "refs/grade/t1") == result["head"]


@pytest.mark.feature("lab-remote-in-workspaces")
@pytest.mark.parametrize("configured", [False, True], ids=["unset", "another-repository"])
def test_default_publish_without_a_matching_lab_pushes_only_origin(
    publication: SimpleNamespace, lab: Path, monkeypatch: pytest.MonkeyPatch, configured: bool
) -> None:
    git(publication.root, "remote", "add", "lab", str(lab))
    if configured:
        monkeypatch.setenv("AGENTIHOOKS_LAB_REMOTE", str(lab.with_name("other.git")))
    else:
        monkeypatch.delenv("AGENTIHOOKS_LAB_REMOTE", raising=False)
    result = default_publish(publication, monkeypatch)
    assert not any(key.startswith("lab_") for key in result)
    assert not (lab / "pushed").exists()
    assert test_publish._origin(publication).split()[0] == result["head"]


@pytest.mark.feature("lab-remote-in-workspaces")
@pytest.mark.parametrize(
    ("hook", "code"),
    [("post-receive", "true"), ("pre-receive", 'echo "lab grade: http://lab.invalid/grades/refused"; exit 1')],
)
def test_default_lab_refusal_is_recorded_and_origin_still_receives_the_head(
    publication: SimpleNamespace, lab: Path, monkeypatch: pytest.MonkeyPatch, hook: str, code: str
) -> None:
    target = lab / "hooks" / hook
    target.write_text(f"#!/bin/sh\ncat >/dev/null\n{code}\n")
    target.chmod(0o755)
    result = default_publish(
        publication, monkeypatch, accepted=lambda head, url: pytest.fail("a refused lab push recorded a wait")
    )
    assert result["lab_refused"] == (
        "the lab push failed" if hook == "pre-receive" else "the lab push named no grade url"
    )
    assert "lab_grade" not in result
    assert test_publish._origin(publication).split()[0] == result["head"]


@pytest.mark.feature("lab-remote-in-workspaces")
@pytest.mark.parametrize("flags", [("--via", "lab"), ("--via", "lab", "--direct")])
def test_explicit_lab_refusal_still_leaves_origin_untouched(
    publication: SimpleNamespace, lab: Path, monkeypatch: pytest.MonkeyPatch, flags: tuple[str, ...]
) -> None:
    (lab / "hooks" / "post-receive").write_text("#!/bin/sh\ncat >/dev/null\n")
    with pytest.raises(SwarmError, match="the lab push named no grade url"):
        default_publish(publication, monkeypatch, flags)
    assert test_publish._origin(publication) == ""


@pytest.mark.feature("lab-remote-in-workspaces")
@pytest.mark.feature("publish-refusal-keeps-lab-route")
@pytest.mark.parametrize("after_lab", [False, True])
def test_default_publish_retry_does_not_add_route_flags(
    publication: SimpleNamespace, lab: Path, monkeypatch: pytest.MonkeyPatch, after_lab: bool
) -> None:
    if after_lab:
        hook = Path(git(publication.root, "remote", "get-url", "origin")) / "hooks" / "pre-receive"
        hook.write_text("#!/bin/sh\ncat >/dev/null\nexit 1\n")
        hook.chmod(0o755)
    else:
        monkeypatch.setenv("PUBLISH_GATE_FAIL", "1")
    with pytest.raises(SwarmError) as refused:
        default_publish(publication, monkeypatch)
    retry = str(refused.value).split("Next: ")[1]
    assert "--via" not in retry
    assert "--direct" not in retry
    if after_lab:
        assert git(lab, "rev-parse", "refs/grade/t1") == git(publication.root, "rev-parse", "HEAD")
        assert test_publish._origin(publication) == ""


@pytest.mark.feature("lab-remote-in-workspaces")
@pytest.mark.parametrize("assisted", [False, True])
def test_engineer_instructions_record_a_draft_the_lab_relay_opened(assisted: bool) -> None:
    lines = (
        prompt.assist_ship("swarm", "ledger", "task")
        if assisted
        else prompt.code_steps("swarm", "ledger", "name", "phase")
    )
    text = "\n".join(lines)
    assert (
        "If the lab relay already opened a draft pull request for this branch, record its URL instead of creating another."
        in text
    )
