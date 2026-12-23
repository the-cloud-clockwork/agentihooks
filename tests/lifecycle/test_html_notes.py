import subprocess
from pathlib import Path

import pytest

from scripts.lifecycle import html_notes

pytestmark = pytest.mark.feature("html-notes-journal")


def _page(**overrides: str) -> dict[str, str]:
    base = {
        "date": "2026-03-04T05:06:07+00:00",
        "title": "Capacity review",
        "url": "http://127.0.0.1:8767/pages/abc/def/index.html",
        "repository": "github.com/example/report",
        "seat": "eng-2@sample",
    }
    base.update(overrides)
    return base


@pytest.mark.feature("html-notes-journal")
def test_current_seat_skips_the_subprocess_call_outside_a_swarm(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENTIHOOKS_SWARM", raising=False)
    monkeypatch.delenv("AGENTIHOOKS_QUICK_SWARM", raising=False)

    def refuse(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        raise AssertionError("current_seat must not shell out outside a swarm")

    monkeypatch.setattr(html_notes.subprocess, "run", refuse)
    assert html_notes.current_seat() == ""


@pytest.mark.feature("html-notes-journal")
@pytest.mark.parametrize("variable", ["AGENTIHOOKS_SWARM", "AGENTIHOOKS_QUICK_SWARM"])
def test_current_seat_asks_agentihooks_inside_a_swarm(monkeypatch: pytest.MonkeyPatch, variable: str) -> None:
    monkeypatch.setenv(variable, "rig-grade-swarm")
    calls: list[list[str]] = []

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        assert kwargs["capture_output"] is True
        assert kwargs["text"] is True
        assert kwargs["timeout"] == 30
        assert kwargs["check"] is True
        return subprocess.CompletedProcess(command, 0, stdout="eng-2@sample\n", stderr="")

    monkeypatch.setattr(html_notes.subprocess, "run", run)
    assert html_notes.current_seat() == "eng-2@sample"
    assert calls == [["agentihooks", "seat", "show"]]


@pytest.mark.feature("html-notes-journal")
def test_current_seat_raises_when_the_seat_lookup_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "rig-grade-swarm")

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(html_notes.subprocess, "run", run)
    with pytest.raises(subprocess.CalledProcessError):
        html_notes.current_seat()


@pytest.mark.feature("html-notes-journal")
def test_seat_learnings_falls_back_to_standalone_and_quotes_the_seat(tmp_path: Path) -> None:
    assert html_notes.seat_learnings(tmp_path, "") == tmp_path / "seat-learnings/standalone/learnings.md"
    assert (
        html_notes.seat_learnings(tmp_path, "eng-2@sample") == tmp_path / "seat-learnings/eng-2%40sample/learnings.md"
    )


@pytest.mark.feature("html-notes-journal")
def test_record_writes_the_dated_repository_journal_and_seat_journal(tmp_path: Path) -> None:
    root, repository = tmp_path / "root", tmp_path / "repo"
    page = _page()
    html_notes.record(root, repository, page)
    journal = repository / "learnings/2026/03/learnings.md"
    seat = root / "seat-learnings/eng-2%40sample/learnings.md"
    for text in (journal.read_text(), seat.read_text()):
        assert '< --- learning [2026-03-04T05:06:07Z]: "HTML page Capacity review" --- >' in text
        assert "Title: Capacity review" in text
        assert "Date: 2026-03-04T05:06:07+00:00" in text
        assert f"Address: {page['url']}" in text
        assert "Repository: github.com/example/report" in text
        assert "< --- learning end --- >" in text


@pytest.mark.feature("html-notes-journal")
def test_record_caps_the_summary_at_twenty_words_and_folds_quotes(tmp_path: Path) -> None:
    root, repository = tmp_path / "root", tmp_path / "repo"
    title = " ".join(f'wo"rd{i}' for i in range(30))
    html_notes.record(root, repository, _page(title=title))
    journal = (repository / "learnings/2026/03/learnings.md").read_text()
    expected = " ".join(("HTML page " + title).replace('"', "'").split()[:20])
    assert expected.count(" ") == 19
    assert f'"{expected}"' in journal
    assert "wo'rd20" not in journal


@pytest.mark.feature("html-notes-journal")
def test_record_is_idempotent_for_the_same_address(tmp_path: Path) -> None:
    root, repository = tmp_path / "root", tmp_path / "repo"
    page = _page()
    html_notes.record(root, repository, page)
    journal = repository / "learnings/2026/03/learnings.md"
    once = journal.read_text()
    html_notes.record(root, repository, page)
    assert journal.read_text() == once


@pytest.mark.feature("html-notes-journal")
def test_record_appends_a_second_entry_for_a_different_address(tmp_path: Path) -> None:
    root, repository = tmp_path / "root", tmp_path / "repo"
    html_notes.record(root, repository, _page())
    html_notes.record(root, repository, _page(url="http://127.0.0.1:8767/pages/other/index.html"))
    journal = (repository / "learnings/2026/03/learnings.md").read_text()
    assert journal.count("< --- learning end --- >") == 2


@pytest.mark.feature("html-notes-journal")
def test_record_skips_the_swarm_note_outside_a_swarm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENTIHOOKS_SWARM", raising=False)

    def refuse(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        raise AssertionError("record must not shell out without a swarm slug")

    monkeypatch.setattr(html_notes.subprocess, "run", refuse)
    html_notes.record(tmp_path / "root", tmp_path / "repo", _page())


@pytest.mark.feature("html-notes-journal")
def test_record_skips_the_swarm_note_without_a_seat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "rig-grade-swarm")

    def refuse(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        raise AssertionError("record must not shell out without a seat")

    monkeypatch.setattr(html_notes.subprocess, "run", refuse)
    html_notes.record(tmp_path / "root", tmp_path / "repo", _page(seat=""))


@pytest.mark.feature("html-notes-journal")
def test_record_sends_the_swarm_a_learned_note(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "rig-grade-swarm")
    calls: list[list[str]] = []

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        assert kwargs["capture_output"] is True
        assert kwargs["text"] is True
        assert kwargs["timeout"] == 60
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(html_notes.subprocess, "run", run)
    page = _page()
    html_notes.record(tmp_path / "root", tmp_path / "repo", page)
    assert len(calls) == 1
    command = calls[0]
    assert command[:4] == ["agentihooks", "swarm", "rig-grade-swarm", "learned"]
    note = command[4]
    assert page["title"] in note
    assert page["date"] in note
    assert page["url"] in note
    assert "permanent page storage" in note


@pytest.mark.feature("html-notes-journal")
def test_record_raises_when_the_swarm_refuses_the_learned_note(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "rig-grade-swarm")
    page = _page()

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 1, stdout="", stderr="refused")

    monkeypatch.setattr(html_notes.subprocess, "run", run)
    with pytest.raises(RuntimeError, match=page["url"]):
        html_notes.record(tmp_path / "root", tmp_path / "repo", page)
    journal = tmp_path / "repo/learnings/2026/03/learnings.md"
    assert journal.exists()
