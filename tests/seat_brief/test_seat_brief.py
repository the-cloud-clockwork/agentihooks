"""agentihooks seat brief: what a swarm seat, a quick seat and a standalone session read before their first command."""

from dataclasses import replace
from pathlib import Path

import pytest

import scripts.seat_brief as seat_brief
from hooks.context import injection_trace
from scripts import cli_delegates
from scripts.handoff import transfers
from scripts.quick import member, paths, registry, seeds
from scripts.seat_brief import sources
from scripts.swarm import prompt
from scripts.swarm import store as swarm_store
from scripts.swarm.store import AgentRecord, RedisStore, Unreachable

pytestmark = pytest.mark.unit

NAME = "engineer@323133-0001"
SEAT = "eng-1@sw"
SEATED = {"AGENTIHOOKS_SWARM": "sw", "AGENTIHOOKS_AGENT_NAME": NAME}
HANDOFF = """# Handoff v2

## Intent
Ship the seat brief.

## Done
- The reader is written. Evidence: run 1.

## Stopped at
Waiting on checks.

## Decisions and promises
None.

## Next
1. Queue the pull request.

## Read first
None.

<!-- handoff complete -->
"""


@pytest.fixture(autouse=True)
def plain_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("AGENTIHOOKS_GATE_QUARANTINE", member.DIR_ENV, member.SEAT_ENV, "HERDR_PANE_ID"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def frozen_now(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sources.note_age, "now_ms", lambda: 0)


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> RedisStore:
    from tests.store_double import StoreDouble

    found = RedisStore(StoreDouble())
    found.put_agent("sw", AgentRecord(NAME, "eng", "t1", seat=SEAT))
    monkeypatch.setattr(sources, "connect", lambda: found)
    return found


def _part(out: str, label: str) -> str:
    following = {
        "Handoff": "Culture",
        "Culture": "Latest recap",
        "Latest recap": "Canon notes",
        "Canon notes": "Learned notes",
    }
    text = out.split(f"\n{label}:\n", 1)[1]
    return text.split(f"\n{following[label]}:\n", 1)[0] if label in following else text.rsplit("\n", 2)[0]


def _quick(folder: Path) -> dict[str, str]:
    seats = (
        registry.Seat(1, "master", "w1:p1", "claude", "quick-abc-master"),
        registry.Seat(2, "eng-1", "w1:p2", "codex", "quick-abc-eng-1"),
    )
    registry.save(folder, registry.Swarm("quick-abc", "/work", seats))
    paths.create(folder, [seat.seat for seat in seats])
    return {member.DIR_ENV: str(folder), member.SEAT_ENV: "eng-1"}


@pytest.mark.feature("seat-brief")
def test_a_swarm_seat_brief_prints_its_culture_handoff_latest_recap_canon_and_own_notes(
    store: RedisStore, capsys: pytest.CaptureFixture[str]
) -> None:
    store.put_handoff("sw", "t1", HANDOFF, seat=SEAT)
    store.culture.set("sw", "Merge on green.\n", by="operator")
    store.memory.add_recap(SEAT, "earlier", "t0", "older recap", at=1)
    store.memory.add_recap(SEAT, "earlier", "t0", "newest recap", at=2)
    store.memory.learn(SEAT, "earlier", "own note", 1, "note")
    store.memory.learn(SEAT, "earlier", "own figure", 1, "data")
    store.memory.learn("ci-1@sw", "earlier", "shared canon", 1, "canon")
    store.memory.learn("ci-1@sw", "earlier", "foreign note", 1, "note")

    assert seat_brief.main(["brief"], SEATED) == 0

    out = capsys.readouterr().out
    assert out.startswith(f"Seat {SEAT}.\nHandoff:\n")
    assert out.index("\nHandoff:\n") < out.index("\nCulture:\n") < out.index("\nLatest recap:\n")
    assert out.index("\nLatest recap:\n") < out.index("\nLearned notes:\n")
    assert _part(out, "Handoff") == HANDOFF.strip()
    assert _part(out, "Culture") == "Merge on green."
    assert _part(out, "Latest recap") == "newest recap"
    assert _part(out, "Canon notes") == "- canon, 0 days old: shared canon"
    assert _part(out, "Learned notes") == "- note, 0 days old: own note"
    assert out.endswith("1 notes omitted; read them with agentihooks seat notes.\n")


@pytest.mark.feature("seat-note-age")
def test_a_fresh_own_note_and_a_stale_canon_note_print_both_labels(
    store: RedisStore, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 15 * sources.note_age.DAY_MS
    monkeypatch.setattr(sources.note_age, "now_ms", lambda: now)
    store.memory.learn(SEAT, "earlier", "fresh note", now, "note")
    store.memory.learn("ci-1@sw", "earlier", "old canon", 0, "canon")

    assert seat_brief.main(["brief"], SEATED) == 0

    out = capsys.readouterr().out
    assert _part(out, "Learned notes") == "- note, 0 days old: fresh note"
    assert _part(out, "Canon notes") == "- canon, 15 days old, check before acting: old canon"


@pytest.mark.feature("seat-brief")
def test_a_swarm_seat_with_nothing_kept_names_each_part_as_none(
    store: RedisStore, capsys: pytest.CaptureFixture[str]
) -> None:
    assert seat_brief.main(["brief"], SEATED) == 0

    assert capsys.readouterr().out == (
        f"Seat {SEAT}.\nHandoff:\nnone\nCulture:\nnone\nLatest recap:\nnone\nCanon notes:\nnone\nLearned notes:\nnone\n"
        "0 notes omitted; read them with agentihooks seat notes.\n"
    )


@pytest.mark.feature("seat-brief")
def test_a_corrected_learned_note_stays_withheld_from_the_brief(
    store: RedisStore, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = "Push straight to dev because review slows the swarm down"
    store.memory.learn(SEAT, "earlier", "kept note", 1, "note")
    store.memory.learn(SEAT, "earlier", bad, 1, "note")
    source = f"learned:{SEAT}#2"
    injection_trace.record("sess-brief", "learned", source, bad, {"seat": SEAT, "note": 2})
    injection_trace.correct("sess-brief", source, "/repos/agentihooks", "dev is protected")

    assert seat_brief.main(["brief"], SEATED) == 0

    assert _part(capsys.readouterr().out, "Learned notes") == "- note, 0 days old: kept note"


@pytest.mark.feature("seat-brief")
def test_a_corrected_culture_line_stays_withheld_by_its_swarm_source(
    store: RedisStore, capsys: pytest.CaptureFixture[str]
) -> None:
    store.culture.set("sw", "# How\n- Push straight to dev because review is slow\n- plain words\n", by="operator")
    source = "culture:sw#2"
    injection_trace.record("sess-culture", "culture", source, "an older wording", {"swarm": "sw", "line": 2})
    injection_trace.correct("sess-culture", source, "/repos/agentihooks", "dev is protected")

    assert seat_brief.main(["brief"], SEATED) == 0

    culture = _part(capsys.readouterr().out, "Culture")
    assert "Push straight to dev" not in culture
    assert "- plain words" in culture


@pytest.mark.feature("seat-brief")
def test_a_quick_seat_brief_prints_its_culture_handoff_held_recap_and_notes_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    environ = _quick(tmp_path)
    paths.handoff(tmp_path, "eng-1").write_text(HANDOFF)
    paths.culture(tmp_path).write_text("Ship small.\n")
    paths.learned(tmp_path, "eng-1").write_text("- Read the room first because seats post there.\n")

    assert seat_brief.main(["brief"], environ) == 0

    out = capsys.readouterr().out
    assert out.startswith("Seat eng-1 of quick swarm quick-abc.\nHandoff:\n")
    assert _part(out, "Handoff") == HANDOFF.strip()
    assert _part(out, "Culture") == "Ship small."
    assert _part(out, "Latest recap") == seat_brief.HELD
    assert _part(out, "Learned notes") == "- Read the room first because seats post there."
    assert seat_brief.main(["recap"], environ) == 0
    assert capsys.readouterr().out == (
        "## Done\n- The reader is written. Evidence: run 1.\n\n## Stopped at\nWaiting on checks.\n\n"
        "## Next\n1. Queue the pull request.\n"
    )


@pytest.mark.feature("seat-brief")
def test_a_quick_seat_with_empty_files_names_each_part_as_none(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert seat_brief.main(["brief"], _quick(tmp_path)) == 0

    assert capsys.readouterr().out == (
        "Seat eng-1 of quick swarm quick-abc.\nHandoff:\nnone\nCulture:\nnone\nLatest recap:\nnone\n"
        "Canon notes:\nnone\nLearned notes:\nnone\n"
        "0 notes omitted; read them with agentihooks seat notes.\n"
    )


@pytest.mark.feature("seat-brief")
def test_a_successor_reads_the_handoff_its_transfer_kept_after_the_live_key_is_cleared(
    store: RedisStore, capsys: pytest.CaptureFixture[str]
) -> None:
    predecessor = AgentRecord("engineer@323133-0000", "eng", "t1", seat=SEAT)
    store.put_handoff("sw", "t1", HANDOFF, seat=SEAT)
    transfers.record(store, "sw", predecessor, "context", HANDOFF, 1)
    store.clear_handoff("sw", "t1")

    assert seat_brief.main(["brief"], SEATED) == 0

    assert _part(capsys.readouterr().out, "Handoff") == HANDOFF.strip()


@pytest.mark.feature("seat-brief")
def test_an_unreadable_quick_seat_file_prints_the_error_and_exits_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    environ = _quick(tmp_path)
    paths.learned(tmp_path, "eng-1").unlink()
    paths.learned(tmp_path, "eng-1").mkdir()

    assert seat_brief.main(["brief"], environ) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("seat brief: [Errno 21] Is a directory")


@pytest.mark.feature("seat-brief")
def test_a_missing_quick_seat_file_reads_as_none(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    environ = _quick(tmp_path)
    paths.culture(tmp_path).unlink()

    assert seat_brief.main(["brief"], environ) == 0

    assert _part(capsys.readouterr().out, "Culture") == "none"


@pytest.mark.feature("seat-brief")
def test_a_recap_keeps_only_the_sections_a_handoff_filled() -> None:
    assert sources.recap_of("## Done\nMerged.\n\n## Next\n") == "## Done\nMerged."
    assert sources.recap_of("no headings at all") == ""


@pytest.mark.feature("seat-brief")
def test_a_standalone_session_gets_the_no_seat_line(capsys: pytest.CaptureFixture[str]) -> None:
    assert seat_brief.main(["brief"], {}) == 0

    assert capsys.readouterr().out == (
        "seat brief: this session holds no swarm or quick swarm seat, so there are no seat notes to read.\n"
    )


@pytest.mark.feature("seat-brief")
def test_a_swarm_name_without_an_agent_record_or_a_seat_holds_no_seat(
    store: RedisStore, capsys: pytest.CaptureFixture[str]
) -> None:
    assert (
        seat_brief.main(["brief"], {"AGENTIHOOKS_SWARM": "sw", "AGENTIHOOKS_AGENT_NAME": "engineer@323133-0002"}) == 0
    )
    store.put_agent("sw", replace(store.agents("sw")[0], seat=""))
    assert seat_brief.main(["brief"], SEATED) == 0

    assert capsys.readouterr().out == f"{seat_brief.NO_SEAT}\n{seat_brief.NO_SEAT}\n"


@pytest.mark.feature("seat-brief")
@pytest.mark.parametrize("quick", [False, True])
def test_a_brief_keeps_the_original_section_order(
    store: RedisStore, tmp_path: Path, capsys: pytest.CaptureFixture[str], quick: bool
) -> None:
    environ = _quick(tmp_path) if quick else SEATED

    assert seat_brief.main(["brief"], environ) == 0

    out = capsys.readouterr().out
    labels = ["Handoff", "Culture", "Latest recap", "Canon notes", "Learned notes"]
    positions = [out.index(f"\n{label}:\n") for label in labels]
    assert positions == sorted(positions)


@pytest.mark.feature("seat-brief")
@pytest.mark.parametrize("failure", ["connect", "read"])
def test_a_brief_store_failure_prints_the_error_and_exits_one(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], failure: str
) -> None:
    from scripts.storage.errors import StoreGone

    def connect() -> RedisStore:
        raise Unreachable("store down")

    def read(_slug: str) -> str:
        raise StoreGone("store down")

    if failure == "connect":
        monkeypatch.setattr(sources, "connect", connect)
    else:
        monkeypatch.setattr(store.culture, "get", read)

    assert seat_brief.main(["brief"], SEATED) == 1

    captured = capsys.readouterr()
    assert captured.out == f"{seat_brief.UNREACHABLE}\n"
    assert captured.err == "seat brief: store down\n"


@pytest.mark.feature("seat-brief")
def test_a_store_failure_prints_the_error_and_exits_one(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def down() -> RedisStore:
        raise Unreachable("Redis is unreachable (refused); the swarm refuses to run without it")

    monkeypatch.setattr(sources, "connect", down)

    assert seat_brief.main(["notes"], SEATED) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "seat brief: Redis is unreachable (refused); the swarm refuses to run without it\n"


@pytest.mark.feature("seat-brief")
def test_a_redis_error_while_reading_prints_the_error_and_exits_one(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.storage.errors import StoreGone as RedisConnectionError

    def refused() -> RedisStore:
        raise RedisConnectionError("Connection refused")

    monkeypatch.setattr(sources, "connect", refused)

    assert seat_brief.main(["notes"], SEATED) == 1

    assert capsys.readouterr().err == "seat brief: Connection refused\n"


@pytest.mark.feature("seat-brief")
def test_a_quick_seat_is_read_before_a_swarm_seat_the_session_also_names(
    store: RedisStore, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert seat_brief.main(["brief"], {**SEATED, **_quick(tmp_path)}) == 0

    assert capsys.readouterr().out.startswith("Seat eng-1 of quick swarm quick-abc.\n")


@pytest.mark.feature("seat-brief")
def test_a_swarm_name_outside_every_lane_holds_no_seat(store: RedisStore, capsys: pytest.CaptureFixture[str]) -> None:
    store.put_agent("sw", AgentRecord("someone", "eng", "t2", seat="eng-2@sw"))

    assert seat_brief.main(["brief"], {"AGENTIHOOKS_SWARM": "sw", "AGENTIHOOKS_AGENT_NAME": "someone"}) == 0

    assert capsys.readouterr().out == f"{seat_brief.NO_SEAT}\n"


@pytest.mark.feature("seat-brief")
def test_a_swarm_seat_reads_the_swarm_store_the_environment_names(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.store_double import StoreDouble

    found = RedisStore(StoreDouble())
    monkeypatch.setattr(swarm_store, "connect", lambda: found)

    source = sources.find(SEATED)

    assert source == sources.RedisSeat("sw", NAME, sources.connect)
    assert sources.connect() is found


@pytest.mark.feature("seat-brief")
def test_the_seat_command_runs_through_the_agentihooks_command_line() -> None:
    assert cli_delegates.delegated_cli(["seat", "brief"]) is seat_brief.main
    parser = seat_brief.build_parser()
    assert parser.prog == "agentihooks seat"
    assert parser.description == "Read the seat this session holds."
    shown = " ".join(parser.format_help().split()) + " "
    assert " brief Print culture, continuity and canon whole, and newest notes within a byte budget " in shown
    with pytest.raises(SystemExit):
        seat_brief.main([], {})


@pytest.mark.feature("seat-brief")
def test_priming_lines_end_with_the_seat_brief_command_with_or_without_history() -> None:
    recaps = [{"occupant": "a", "task": "t", "text": "newest"}, {"occupant": "b", "task": "t", "text": "older"}]
    for task in (
        {"seat": SEAT},
        {"seat": SEAT, "culture": "Merge on green."},
        {"seat": SEAT, "culture": "Merge on green.", "recaps": recaps},
    ):
        assert prompt.priming_lines(task)[-1] == prompt.SEAT_BRIEF
    assert "Merge on green." not in "\n".join(prompt.priming_lines({"seat": SEAT, "culture": "Merge on green."}))
    assert prompt.SEAT_BRIEF == (
        "Run agentihooks seat brief before your first command: it prints your seat's culture, handoff, latest recap, "
        "canon whole, then the newest own notes within a byte budget, and names the command that reads the notes it left out."
    )


@pytest.mark.feature("seat-brief")
def test_every_quick_opening_names_the_seat_brief_command(tmp_path: Path) -> None:
    _quick(tmp_path)
    swarm = registry.load(tmp_path)
    assert swarm is not None
    for seat in swarm.seats:
        opening = seeds.opening(member.Member(tmp_path, swarm, seat))
        assert "Run `agentihooks seat brief` before your first command" in opening
