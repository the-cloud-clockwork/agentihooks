"""The Codex doctor and install text name repository instruction files as what project_doc_max_bytes bounds."""

from pathlib import Path

import pytest

from scripts.targets.codex_target import CodexAdapter, codex_home


@pytest.fixture
def adapter(monkeypatch: pytest.MonkeyPatch) -> CodexAdapter:
    monkeypatch.delenv("CODEX_HOME", raising=False)
    return CodexAdapter()


def _limited_home(limit: int, global_size: int = 10) -> None:
    home = codex_home()
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.toml").write_text(
        f'project_doc_max_bytes = {limit}\nproject_doc_fallback_filenames = ["CLAUDE.md"]\n'
    )
    (home / "AGENTS.md").write_text("g" * global_size)


def _limit_lines(adapter: CodexAdapter, capsys: pytest.CaptureFixture[str]) -> list[str]:
    adapter.doctor()
    return [line.strip() for line in capsys.readouterr().out.splitlines() if "project_doc_max_bytes" in line]


class TestLimitBoundsRepositoryFiles:
    @pytest.mark.feature("codex-limit-bounds-repository-files")
    def test_a_long_global_file_is_no_finding(
        self,
        adapter: CodexAdapter,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        _limited_home(1000, global_size=54321)
        repo = tmp_path / "repo"
        (repo / ".git").mkdir(parents=True)
        monkeypatch.chdir(repo)

        adapter.doctor()

        out = capsys.readouterr().out
        assert "54321" not in out
        assert "project_doc_max_bytes" not in out

    @pytest.mark.feature("codex-limit-bounds-repository-files")
    @pytest.mark.parametrize(
        ("files", "folder", "size", "verdict"),
        [
            pytest.param({"AGENTS.md": 1000}, ".", 1000, "OK", id="exact-limit"),
            pytest.param({"AGENTS.md": 1001}, ".", 1001, "!!", id="over"),
            pytest.param({"AGENTS.md": 600, "sub/AGENTS.md": 600}, "sub", 1200, "!!", id="added-together"),
            pytest.param({"AGENTS.md": 600, "sub/AGENTS.md": 600}, ".", 600, "OK", id="below-not-read"),
            pytest.param({"AGENTS.md": 2000, "AGENTS.override.md": 10}, ".", 10, "OK", id="override"),
            pytest.param({"CLAUDE.md": 1001}, ".", 1001, "!!", id="fallback-name"),
            pytest.param({"AGENTS.md": 10, "CLAUDE.md": 2000}, ".", 10, "OK", id="fallback-unused"),
        ],
    )
    def test_repository_files_are_compared_as_codex_adds_them(
        self,
        adapter: CodexAdapter,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        files: dict[str, int],
        folder: str,
        size: int,
        verdict: str,
    ) -> None:
        _limited_home(1000)
        repo = tmp_path / "repo"
        (repo / ".git").mkdir(parents=True)
        for name, length in files.items():
            (repo / name).parent.mkdir(exist_ok=True)
            (repo / name).write_text("r" * length)
        monkeypatch.chdir(repo / folder)

        lines = _limit_lines(adapter, capsys)

        sign = "<=" if verdict == "OK" else ">"
        assert lines == [f"[{verdict}] repository instruction files {size}B {sign} project_doc_max_bytes 1000"]

    @pytest.mark.feature("codex-limit-bounds-repository-files")
    def test_outside_a_repository_only_the_working_folder_counts(
        self,
        adapter: CodexAdapter,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        _limited_home(1000)
        work = tmp_path / "plain" / "work"
        work.mkdir(parents=True)
        (work.parent / "AGENTS.md").write_text("r" * 900)
        (work / "AGENTS.md").write_text("r" * 200)
        monkeypatch.chdir(work)

        assert _limit_lines(adapter, capsys) == ["[OK] repository instruction files 200B <= project_doc_max_bytes 1000"]

    @pytest.mark.feature("codex-limit-bounds-repository-files")
    @pytest.mark.parametrize(("config", "limit"), [("", 32768), ("project_doc_max_bytes = 0\n", 0)])
    def test_the_limit_codex_applies_is_the_one_compared(
        self,
        adapter: CodexAdapter,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        config: str,
        limit: int,
    ) -> None:
        _limited_home(1000)
        (codex_home() / "config.toml").write_text(config)
        (tmp_path / "AGENTS.md").write_text("r" * 40000)
        monkeypatch.chdir(tmp_path)

        assert _limit_lines(adapter, capsys) == [
            f"[!!] repository instruction files 40000B > project_doc_max_bytes {limit}"
        ]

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
            monkeypatch.setattr(
                CodexAdapter, "doctor", lambda self: print((codex_home() / "AGENTS.md").stat().st_size) or 0
            )
        else:
            monkeypatch.setattr(codex_target, "repository_limit", lambda *_: None)
        assert not codex_limit_files.named()
