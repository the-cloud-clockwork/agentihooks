import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from scripts import seat_brief
from scripts.seat_brief import sources
from scripts.swarm import checkpoints, runtime
from scripts.swarm.store import AgentRecord, RedisStore, Unreachable


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(runtime, "SWARM_HOME", tmp_path)
    import fakeredis

    store = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    store.put_agent("sw", AgentRecord("master@000001-1001", "master", "master", seat="master@sw"))
    monkeypatch.setattr(sources, "connect", lambda: store)
    return tmp_path


def environ(**extra: str) -> dict[str, str]:
    return {"AGENTIHOOKS_SWARM": "sw", "AGENTIHOOKS_AGENT_NAME": "master@000001-1001", **extra}


def record(home: Path, name: str, text: str) -> Path:
    path = home / "sw" / "master" / "checkpoints" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


@pytest.mark.feature("master-interaction-checkpoints")
def test_checkpoint_command_reads_latest_records_first_without_changing_them(
    home: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    old = record(home, "2026-12-10T1200Z.md", "old operator\nold master")
    new = record(home, "2026-12-12T1400Z.md", "latest operator\nlatest master")
    before = {path: path.read_bytes() for path in (old, new)}
    assert seat_brief.main(["checkpoints", "--limit", "2"], environ()) == 0
    output = capsys.readouterr().out
    assert output.index("latest operator") < output.index("old operator")
    assert "latest master" in output and "old master" in output
    assert all(path.read_bytes() == data for path, data in before.items())
    assert seat_brief.main(["checkpoints", "--limit", "1"], environ()) == 0
    output = capsys.readouterr().out
    assert "latest master" in output and "old operator" not in output


@pytest.mark.feature("master-interaction-checkpoints")
def test_successor_master_brief_reads_checkpoints_before_culture_and_preserves_its_byte_budget(
    home: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    record(home, "2026-12-12T1400Z.md", "operator asks checkpoint\nmaster reports the diff\n" + "é" * 20000)
    assert seat_brief.main(["brief"], environ(AGENTIHOOKS_SEAT_BRIEF_MAX_BYTES="1600")) == 0
    output = capsys.readouterr().out
    assert "operator asks checkpoint" in output
    assert output.index("operator asks checkpoint") < output.index("Culture:")
    assert "master reports the diff\n" + "é" * 20000 + "\n" in output
    assert "clipped" not in output


@pytest.mark.feature("master-interaction-checkpoints")
def test_checkpoint_command_reports_an_empty_store(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert seat_brief.main(["checkpoints"], environ()) == 0
    assert "none" in capsys.readouterr().out.lower()
    assert not (home / "sw" / "master" / "checkpoints").exists()


@pytest.mark.feature("master-interaction-checkpoints")
def test_checkpoint_help_limit_errors_and_default_three_records(
    home: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COLUMNS", "200")
    with pytest.raises(SystemExit) as exited:
        seat_brief.main(["--help"], environ())
    assert exited.value.code == 0
    help_rows = [" ".join(line.split()) for line in capsys.readouterr().out.splitlines()]
    assert "checkpoints Print newest master interaction records" in help_rows
    for limit in ("0", "-1"):
        assert seat_brief.main(["checkpoints", "--limit", limit], environ()) == 1
        assert capsys.readouterr().err == "seat brief: checkpoint limit must be positive\n"
    for index in range(4):
        record(home, f"2026-12-1{index}.md", f"operator {index}\nmaster {index}")
    assert seat_brief.main(["checkpoints"], environ()) == 0
    output = capsys.readouterr().out
    assert "operator 0" not in output
    assert all(f"operator {index}" in output for index in (1, 2, 3))


@pytest.mark.feature("master-interaction-checkpoints")
def test_master_brief_keeps_small_checkpoints_whole_and_reserves_room_for_other_sections(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from dataclasses import replace

    record(home, "2026-12-12.md", "operator asks\nmaster " + "x" * 320)
    assert seat_brief.main(["brief"], environ(AGENTIHOOKS_SEAT_BRIEF_MAX_BYTES="1200")) == 0
    output = capsys.readouterr().out
    assert "x" * 320 in output
    source = sources.find(environ())
    assert source is not None
    brief = source.brief()
    assert brief is not None
    brief = replace(brief, culture="culture\n" + "é" * 10000, handoff="handoff\n" + "é" * 10000)
    text = seat_brief.brief_text(brief, 1600)
    assert "culture\n" + "é" * 10000 in text and "handoff\n" + "é" * 10000 in text
    newest = "operator\nmaster\n" + "é" * 10000
    record(home, "2026-12-13.md", newest)
    text = seat_brief.brief_text(brief, 1600)
    assert text.startswith(f"Checkpoints:\n{newest}\n1 older checkpoints left out; read them with ")
    assert "clipped" not in text


@pytest.mark.feature("master-interaction-checkpoints")
def test_a_master_footer_counts_exactly_the_notes_its_pages_print(
    home: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.inbox import note_age

    record(home, "2026-12-12.md", "operator\nmaster\n" + "c" * 4000)
    store = sources.connect()
    for number in range(200):
        store.memory.learn("master@sw", "earlier", f"own-{number:03d} " + "o" * 120, number)
    monkeypatch.setattr(note_age, "now_ms", lambda: 0)
    assert seat_brief.main(["brief"], environ()) == 0
    brief = capsys.readouterr().out
    shown = set(re.findall(r"own-\d{3}", brief))
    footer = re.search(r"\n(\d+) notes omitted;", brief)
    assert footer is not None
    assert seat_brief.main(["notes"], environ()) == 0
    first = capsys.readouterr().out
    count = re.search(r"Page 1 of (\d+)", first)
    assert count is not None
    paged = set(re.findall(r"own-\d{3}", first))
    for page in range(2, int(count.group(1)) + 1):
        assert seat_brief.main(["notes", "--page", str(page)], environ()) == 0
        paged |= set(re.findall(r"own-\d{3}", capsys.readouterr().out))
    assert len(paged) == int(footer.group(1)) == 200 - len(shown)
    assert shown | paged == {f"own-{number:03d}" for number in range(200)}


@pytest.mark.feature("master-interaction-checkpoints")
def test_every_older_checkpoint_past_three_is_named_by_the_left_out_line(home: Path) -> None:
    for index in range(10):
        record(home, f"2026-12-{index + 10}.md", f"operator {index}\n" + "x" * 3000)
    source = sources.find(environ())
    assert source is not None
    brief = source.brief()
    assert brief is not None
    text = seat_brief.brief_text(brief, 16000)
    assert "operator 9\n" in text
    found = re.search(
        r"\n(\d+) older checkpoints left out; read them with agentihooks seat checkpoints --limit 10\.\n", text
    )
    assert found is not None
    assert int(found.group(1)) == 10 - text.count("operator ")


ORDER = (
    "I want the artifact to be build right now prioritising this artifact. Build end to end right now today in "
    "dev.. I want that delivered in the next hour no prs just dev fuxking work"
)
PASTED = (
    '<pasted_content id="1c3f">\n● System Directive: your quick swarm bug is now my most urgent job.\n\n  Details:\n'
    '  - What must work\n</pasted_content id="1c3f">\n\n\nok fucking hurry with my releases mate --\n\n'
    "about the bug, fix it"
)


def spoke(home: Path, at: datetime, words: str, answer: str = "answer") -> None:
    stamp = at.isoformat(timespec="microseconds")
    text = f"# Checkpoint {stamp}\n\n## Operator\n{words}\n\n## Master\n{answer}\n"
    record(home, f"{stamp.replace(':', '')}-x.md", text)


@pytest.mark.feature("operator-words-in-brief")
def test_a_brief_over_its_budget_still_holds_an_order_typed_eight_hours_earlier(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    now = datetime.now(UTC)
    spoke(home, now - timedelta(hours=30), "older than a day")
    spoke(home, now - timedelta(hours=8), ORDER, "a" * 3000)
    for minutes in range(40, 0, -1):
        spoke(home, now - timedelta(minutes=minutes), f"later {minutes:02d} " + "w" * 400, "b" * 2000)
    assert seat_brief.main(["brief"], environ(AGENTIHOOKS_SEAT_BRIEF_MAX_BYTES="1600")) == 0
    output = capsys.readouterr().out
    assert output.startswith(f"Checkpoints:\n{checkpoints.WORDS}\n[")
    held = output[: output.index("# Checkpoint ")]
    assert len(held.encode()) > 16000
    assert f" UTC] {ORDER}\n" in held and "older than a day" not in output
    assert [int(found) for found in re.findall(r"UTC\] later (\d\d) w", held)] == list(range(1, 41))
    assert held.index("later 40 ") < held.index(ORDER)
    assert all(f"later {minutes:02d} " + "w" * 400 + "\n" in held for minutes in range(1, 41))
    assert "older checkpoints left out" in output and "\nCulture:\n" in output


@pytest.mark.feature("operator-words-in-brief")
def test_a_pasted_block_is_cut_to_one_line_and_an_unreadable_or_undated_record_is_left_out(home: Path) -> None:
    now = datetime.now(UTC)
    spoke(home, now - timedelta(hours=2), PASTED)
    spoke(home, now - timedelta(hours=1), '<pasted_content id="zz">never closed')
    spoke(home, now - timedelta(minutes=30), " ")
    record(home, "2026-12-12T1400Z.md", "undated operator\nundated master")
    (home / "sw" / "master" / "checkpoints" / "folder.md").mkdir()
    assert [words for _, words in checkpoints.typed("sw", now - timedelta(hours=24))] == [
        '<pasted_content id="zz">never closed',
        "[pasted block, lines 3, starts: ● System Directive: your quick swarm bug is now my most urgent job.]"
        "\n\n\nok fucking hurry with my releases mate --\n\nabout the bug, fix it",
    ]
    assert checkpoints.typed("sw", now) == [] and checkpoints.spoken("other") == ""
    block = checkpoints.spoken("sw")
    assert block.startswith(f"{checkpoints.WORDS}\n[") and block.count(" UTC] ") == 2
    assert block.endswith("about the bug, fix it\n\n")


@pytest.mark.feature("operator-words-in-brief")
def test_a_master_opening_prompt_and_an_unreachable_store_still_print_the_operator_words(
    home: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm import prompt

    assert checkpoints.WORDS not in prompt.build_master("sw", "/repo", "master@000001-1001", {})
    spoke(home, datetime.now(UTC) - timedelta(hours=8), ORDER)
    opening = prompt.build_master("sw", "/repo", "master@000001-1001", {})
    assert f"{checkpoints.WORDS}\n[" in opening and f" UTC] {ORDER}\n" in opening

    def down() -> RedisStore:
        raise Unreachable("Redis is unreachable (refused)")

    monkeypatch.setattr(sources, "connect", down)
    assert seat_brief.main(["brief"], environ()) == 0
    output = capsys.readouterr().out
    assert output.startswith(f"{seat_brief.UNREACHABLE}\n{checkpoints.WORDS}\n[")
    assert output.endswith(f" UTC] {ORDER}\n\n")
    assert seat_brief.main(["brief"], environ(AGENTIHOOKS_AGENT_NAME="sw-eng-1")) == 0
    assert capsys.readouterr().out == f"{seat_brief.UNREACHABLE}\n"
