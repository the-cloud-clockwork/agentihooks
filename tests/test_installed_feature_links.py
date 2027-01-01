from pathlib import Path

import pytest

from scripts import install
from scripts.targets.claude_target import ClaudeAdapter


def markdown_file(path: Path) -> bool:
    return path.is_file() and path.suffix == ".md"


@pytest.mark.feature("installed-feature-link-reconciliation")
@pytest.mark.parametrize("subdir", ["agents", "commands"])
def test_install_reconciles_owned_links_and_preserves_foreign_links(tmp_path: Path, subdir: str) -> None:
    src = tmp_path / "source" / subdir
    src.mkdir(parents=True)
    accepted = src / "accepted.md"
    accepted.write_text("accepted content")
    rejected = src / "rejected.txt"
    rejected.write_text("no longer accepted")
    broken = src / "removed.md"
    dst = install.CLAUDE_HOME / subdir
    dst.mkdir()
    (dst / rejected.name).symlink_to(rejected)
    (dst / broken.name).symlink_to(broken)
    foreign = dst / "foreign.md"
    foreign_target = tmp_path / "unmounted" / "foreign.md"
    foreign.symlink_to(foreign_target)
    real = dst / "operator.md"
    real.write_text("operator content")
    install._state_record_links([(dst / item.name, item, subdir) for item in (rejected, broken)])

    ClaudeAdapter().install_features(subdir, [("feature", src)], markdown_file)

    assert not (dst / rejected.name).is_symlink()
    assert not (dst / broken.name).is_symlink()
    assert foreign.is_symlink() and foreign.readlink() == foreign_target
    assert real.read_text() == "operator content"
    assert (dst / accepted.name).is_symlink()
    assert (dst / accepted.name).resolve() == accepted
    assert (dst / accepted.name).read_text() == "accepted content"
    ledger = install._state_links()
    assert set(ledger) == {str(dst / accepted.name)}
    assert ledger[str(dst / accepted.name)]["target"] == str(accepted)
    assert ledger[str(dst / accepted.name)]["kind"] == subdir


@pytest.mark.feature("installed-feature-link-reconciliation")
@pytest.mark.parametrize("subdir", ["agents", "commands"])
def test_install_keeps_real_file_and_records_no_link(tmp_path: Path, subdir: str) -> None:
    src = tmp_path / "source" / subdir
    src.mkdir(parents=True)
    (src / "operator.md").write_text("package content")
    dst = install.CLAUDE_HOME / subdir
    dst.mkdir()
    operator = dst / "operator.md"
    operator.write_text("operator content")
    before = install._load_state()

    ClaudeAdapter().install_features(subdir, [("feature", src)], markdown_file)

    assert not operator.is_symlink()
    assert operator.read_text() == "operator content"
    assert install._state_links() == {}
    assert install._load_state() == before


@pytest.mark.feature("installed-feature-link-reconciliation")
@pytest.mark.parametrize("subdir", ["agents", "commands"])
def test_install_with_no_accepted_files_leaves_no_destination(
    tmp_path: Path, subdir: str, capsys: pytest.CaptureFixture[str]
) -> None:
    src = tmp_path / "source" / subdir
    src.mkdir(parents=True)
    (src / "rejected.txt").write_text("not a feature")
    before = install._load_state()

    ClaudeAdapter().install_features(subdir, [("feature", src)], markdown_file)

    assert not (install.CLAUDE_HOME / subdir).exists()
    assert install._load_state() == before
    assert "no valid features found" in capsys.readouterr().out
