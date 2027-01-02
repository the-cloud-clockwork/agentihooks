"""The fresh session check that the plain profile starts with its floors and reads its other rules by id."""

from collections.abc import Collection
from pathlib import Path

import pytest
import yaml

from scripts.feature_checks import plain_profile
from scripts.swarm import fresh_proof
from tests.test_bundle_rules_guard import loaded_bundle

SHARED = "## Precedence\n\nFloors hold.\n\n## Code Is the Source of Truth (HARD FLOOR)\n\nNo live patch.\n\n## Security\n\nNo secret.\n"
MANIFESTO = "# CI Manifesto\n\n## 2. Code Only\n\nNo change outside git.\n\n## 5. Non-Negotiables\n\nNo push to main.\n"
MOVED = "rule/worktrees"


def with_plain_profile(root: Path, start: Collection[str] | None = plain_profile.FLOORS) -> None:
    """Give the bundle a plain profile that starts with the named documents, or that loads its whole text."""
    profile = root / "profiles" / plain_profile.PROFILE
    (root / ".claude" / "rules").mkdir(parents=True, exist_ok=True)
    profile.mkdir(parents=True)
    (root / "manifestos").mkdir(exist_ok=True)
    (root / ".claude" / "CLAUDE.md").write_text(SHARED)
    (root / "manifestos" / "CI-MANIFESTO.md").write_text(MANIFESTO)
    for name in (*plain_profile.FLOORS, MOVED):
        if name.startswith("rule/"):
            stem = name.removeprefix("rule/")
            (root / ".claude" / "rules" / f"{stem}.md").write_text(f"# {stem}\n\nThe text of {stem}.\n")
    manifest = {"name": plain_profile.PROFILE, **({} if start is None else {"disclosure": {"start": [*start]}})}
    (profile / "profile.yml").write_text(yaml.safe_dump(manifest))


@pytest.mark.feature("plain-profile-on-demand")
@pytest.mark.parametrize(
    ("start", "expected"),
    [
        (plain_profile.FLOORS, True),
        *((set(plain_profile.FLOORS) - {name}, False) for name in plain_profile.FLOORS),
        (None, False),
    ],
)
def test_the_check_fails_once_a_floor_leaves_the_start_or_the_whole_text_loads(
    tmp_path: Path, start: Collection[str] | None, expected: bool
) -> None:
    loaded_bundle(tmp_path / "bundle")
    with_plain_profile(tmp_path / "bundle", start)
    assert fresh_proof.CHECKS["plain-profile-on-demand"]() is expected


def with_switched_profile(root: Path, whole: Collection[str]) -> None:
    """Give the bundle a plain profile that says disclosure on and holds the named documents whole at its start."""
    with_plain_profile(root, None)
    titles = {
        "shared/precedence": "Precedence",
        "shared/code-is-the-source-of-truth-hard-floor": "Code Is the Source of Truth (HARD FLOOR)",
        "shared/security": "Security",
    }
    kernel = {
        name: {
            "path": ".claude/CLAUDE.md" if name in titles else f".claude/rules/{name.removeprefix('rule/')}.md",
            "heading": titles.get(name, name.removeprefix("rule/")),
        }
        for name in plain_profile.WHOLE
        if name in whole
    }
    documents = {"shared": {"path": ".claude/CLAUDE.md", "title": "Shared"}}
    (root / "doctrine.yaml").write_text(yaml.safe_dump({"version": 1, "documents": documents, "kernel": kernel}))
    manifest = {"name": plain_profile.PROFILE, "disclosure": True}
    (root / "profiles" / plain_profile.PROFILE / "profile.yml").write_text(yaml.safe_dump(manifest))


@pytest.mark.feature("plain-profile-on-demand")
@pytest.mark.parametrize(
    ("whole", "expected"),
    [
        (plain_profile.WHOLE, True),
        *((set(plain_profile.WHOLE) - {name}, False) for name in plain_profile.WHOLE),
    ],
)
def test_the_check_reads_a_switched_profile_and_fails_once_a_floor_leaves_its_start(
    tmp_path: Path, whole: Collection[str], expected: bool
) -> None:
    loaded_bundle(tmp_path / "bundle")
    with_switched_profile(tmp_path / "bundle", whole)
    assert fresh_proof.CHECKS["plain-profile-on-demand"]() is expected


@pytest.mark.feature("plain-profile-on-demand")
def test_the_check_fails_once_a_switched_profile_does_not_read_a_rule_back_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.profiles import doctrine

    read = doctrine.read
    loaded_bundle(tmp_path / "bundle")
    with_switched_profile(tmp_path / "bundle", plain_profile.WHOLE)
    monkeypatch.setattr(
        doctrine, "read", lambda home, name: read(home, name)[:-2] if name == MOVED else read(home, name)
    )
    assert fresh_proof.CHECKS["plain-profile-on-demand"]() is False


@pytest.mark.feature("plain-profile-on-demand")
def test_the_check_fails_once_a_moved_rule_is_not_read_back_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.profiles import doctrine

    read = doctrine.read
    loaded_bundle(tmp_path / "bundle")
    with_plain_profile(tmp_path / "bundle")
    assert fresh_proof.CHECKS["plain-profile-on-demand"]() is True
    monkeypatch.setattr(
        doctrine, "read", lambda home, name: read(home, name)[:-2] if name == MOVED else read(home, name)
    )
    assert fresh_proof.CHECKS["plain-profile-on-demand"]() is False


@pytest.mark.feature("plain-profile-on-demand")
def test_the_check_fails_once_a_floor_is_emptied(tmp_path: Path) -> None:
    loaded_bundle(tmp_path / "bundle")
    with_plain_profile(tmp_path / "bundle")
    (tmp_path / "bundle" / ".claude" / "rules" / "wsl-restart.md").write_text("\n")
    assert fresh_proof.CHECKS["plain-profile-on-demand"]() is False
