"""The Codex doctor and install text name repository instruction files as what project_doc_max_bytes bounds."""

from collections.abc import Callable
from pathlib import Path

import pytest

from scripts.targets.codex_target import CodexAdapter, codex_home

Doctor = Callable[[Path], list[str]]


@pytest.fixture
def adapter(monkeypatch: pytest.MonkeyPatch) -> CodexAdapter:
    monkeypatch.delenv("CODEX_HOME", raising=False)
    return CodexAdapter()


@pytest.fixture
def doctor(adapter: CodexAdapter, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Doctor:
    def lines(cwd: Path) -> list[str]:
        monkeypatch.chdir(cwd)
        adapter.doctor()
        return [line.strip() for line in capsys.readouterr().out.splitlines()]

    return lines


def _limited_home(
    config: str = 'project_doc_max_bytes = 1000\nproject_doc_fallback_filenames = ["CLAUDE.md"]\n',
) -> None:
    home = codex_home()
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.toml").write_text(config)
    (home / "AGENTS.md").write_text("g" * 54321)


def _repository(root: Path, files: dict[str, int]) -> Path:
    (root / ".git").mkdir(parents=True)
    for name, length in files.items():
        (root / name).parent.mkdir(exist_ok=True)
        (root / name).write_text("r" * length)
    return root


def _on_limit(lines: list[str]) -> list[str]:
    return [line for line in lines if "project_doc_max_bytes" in line]


class TestLimitBoundsRepositoryFiles:
    @pytest.mark.feature("codex-limit-bounds-repository-files")
    def test_a_long_global_file_is_no_finding(self, doctor: Doctor, tmp_path: Path) -> None:
        _limited_home()

        lines = doctor(_repository(tmp_path / "repo", {}))

        assert not [line for line in lines if "54321" in line]
        assert not _on_limit(lines)

    @pytest.mark.feature("codex-limit-bounds-repository-files")
    @pytest.mark.parametrize(
        ("files", "folder", "line"),
        [
            pytest.param({"AGENTS.md": 1000}, ".", "[OK] {} 1000B <= {} 1000", id="exact-limit"),
            pytest.param({"AGENTS.md": 1001}, ".", "[!!] {} 1001B > {} 1000", id="over"),
            pytest.param({"AGENTS.md": 600, "sub/AGENTS.md": 600}, "sub", "[!!] {} 1200B > {} 1000", id="added"),
            pytest.param({"AGENTS.md": 600, "sub/AGENTS.md": 600}, ".", "[OK] {} 600B <= {} 1000", id="below-unread"),
            pytest.param({"AGENTS.md": 2000, "AGENTS.override.md": 10}, ".", "[OK] {} 10B <= {} 1000", id="override"),
            pytest.param({"CLAUDE.md": 1001}, ".", "[!!] {} 1001B > {} 1000", id="fallback-name"),
            pytest.param({"AGENTS.md": 10, "CLAUDE.md": 2000}, ".", "[OK] {} 10B <= {} 1000", id="fallback-unused"),
        ],
    )
    def test_repository_files_are_compared_as_codex_adds_them(
        self, doctor: Doctor, tmp_path: Path, files: dict[str, int], folder: str, line: str
    ) -> None:
        _limited_home()

        lines = doctor(_repository(tmp_path / "repo", files) / folder)

        assert _on_limit(lines) == [line.format("repository instruction files", "project_doc_max_bytes")]

    @pytest.mark.feature("codex-limit-bounds-repository-files")
    def test_outside_a_repository_only_the_working_folder_counts(self, doctor: Doctor, tmp_path: Path) -> None:
        _limited_home()
        work = tmp_path / "plain" / "work"
        work.mkdir(parents=True)
        (work.parent / "AGENTS.md").write_text("r" * 900)
        (work / "AGENTS.md").write_text("r" * 200)

        assert _on_limit(doctor(work)) == ["[OK] repository instruction files 200B <= project_doc_max_bytes 1000"]

    @pytest.mark.feature("codex-limit-bounds-repository-files")
    @pytest.mark.parametrize(("config", "limit"), [("", 32768), ("project_doc_max_bytes = 0\n", 0)])
    def test_the_limit_codex_applies_is_the_one_compared(
        self, doctor: Doctor, tmp_path: Path, config: str, limit: int
    ) -> None:
        _limited_home(config)

        lines = doctor(_repository(tmp_path / "repo", {"AGENTS.md": 40000}))

        assert _on_limit(lines) == [f"[!!] repository instruction files 40000B > project_doc_max_bytes {limit}"]

    @pytest.mark.feature("codex-limit-bounds-repository-files")
    def test_the_install_line_names_the_repository_files(
        self, adapter: CodexAdapter, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        prof = tmp_path / "prof"
        prof.mkdir()
        (prof / "CLAUDE.md").write_text("persona")

        adapter.install_persona([("p", prof)], ["p"], None)

        assert "project_doc_max_bytes=65536 for repository instruction files" in capsys.readouterr().out

    @pytest.mark.feature("codex-limit-bounds-repository-files")
    @pytest.mark.parametrize("fault", ["global-compared", "repository-unread"])
    def test_the_fresh_session_check_fails_on_each_fault(self, monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
        from scripts.feature_checks import codex_limit_files
        from scripts.swarm import fresh_proof
        from scripts.targets import codex_target

        assert fresh_proof.CHECKS["codex-limit-bounds-repository-files"] is codex_limit_files.named
        assert codex_limit_files.named()
        if fault == "global-compared":
            healthy = CodexAdapter.doctor

            def compared(self: CodexAdapter) -> int:
                print((self.home() / "AGENTS.md").stat().st_size)
                return healthy(self)

            monkeypatch.setattr(CodexAdapter, "doctor", compared)
        else:
            monkeypatch.setattr(codex_target, "repository_limit", lambda *_: None)
        assert not codex_limit_files.named()
