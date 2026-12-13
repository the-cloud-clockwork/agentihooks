import json
import re
from pathlib import Path

import pytest

from scripts import seat_brief
from scripts.inbox import note_age
from scripts.quick import member, paths, registry
from scripts.seat_brief import sources
from scripts.swarm.store import AgentRecord, RedisStore

pytestmark = pytest.mark.unit

SEAT = "eng-1@sw"
ENVIRON = {"AGENTIHOOKS_SWARM": "sw", "AGENTIHOOKS_AGENT_NAME": "engineer@323133-0001"}


@pytest.fixture(autouse=True)
def frozen_now(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(note_age, "now_ms", lambda: 0)


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> RedisStore:
    import fakeredis

    found = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    found.put_agent("sw", AgentRecord("engineer@323133-0001", "eng", "task", seat=SEAT))
    monkeypatch.setattr(sources, "connect", lambda: found)
    return found


def seed_notes(store: RedisStore, count: int) -> None:
    store.memory.learn(SEAT, "earlier", "own-0000 漢字", 0)
    if count > 1:
        store.memory.redis.rpush(
            store.memory.key(SEAT, "learned"),
            *[
                json.dumps({"occupant": "earlier", "text": f"own-{number:04d} 漢字", "at": number, "maturity": "note"})
                for number in range(1, count)
            ],
        )


@pytest.mark.feature("seat-brief-budget")
def test_reading_a_brief_leaves_notes_unchanged_and_renders_identical_bytes(
    store: RedisStore, capsys: pytest.CaptureFixture[str]
) -> None:
    seed_notes(store, 2)
    before = store.memory.learned(SEAT)
    assert seat_brief.main(["brief"], ENVIRON) == 0
    first = capsys.readouterr().out
    assert seat_brief.main(["brief"], ENVIRON) == 0
    assert capsys.readouterr().out == first
    assert store.memory.learned(SEAT) == before


@pytest.mark.feature("seat-brief-budget")
def test_default_budget_keeps_culture_canon_and_newest_own_notes_from_1100(
    store: RedisStore, capsys: pytest.CaptureFixture[str]
) -> None:
    seed_notes(store, 1100)
    store.culture.set("sw", "Culture takes priority.", by="operator")
    store.put_handoff("sw", "task", "The current handoff.", seat=SEAT)
    store.memory.add_recap(SEAT, "earlier", "task", "The newest recap.", at=1)
    store.memory.learn("ci-1@sw", "earlier", "The shared canon.", 1, "canon")
    store.memory.learn("ci-1@sw", "earlier", "Another seat insight.", 2, "insight")
    assert seat_brief.main(["brief"], ENVIRON) == 0
    out = capsys.readouterr().out
    assert len(out.encode("utf-8")) <= 16000
    assert out.startswith(f"Seat {SEAT}.\nCulture:\nCulture takes priority.\nHandoff:\n")
    labels = ["Culture", "Handoff", "Latest recap", "Canon notes", "Learned notes"]
    assert [out.index(f"\n{label}:\n") for label in labels] == sorted(out.index(f"\n{label}:\n") for label in labels)
    assert "- canon, 0 days old: The shared canon." in out
    assert "Another seat insight." not in out
    shown = re.findall(r"(?m)^- note, 0 days old: own-(\d{4}) 漢字$", out)
    assert shown[0] == "1099"
    assert "0000" not in shown
    assert shown == sorted(shown, reverse=True)
    assert out.endswith(f"{1100 - len(shown)} notes omitted; read them with agentihooks seat notes.\n")


@pytest.mark.parametrize("budget", [512, 1024])
@pytest.mark.feature("seat-brief-budget")
def test_configured_budget_counts_utf8_and_the_final_newline(
    store: RedisStore, capsys: pytest.CaptureFixture[str], budget: int
) -> None:
    seed_notes(store, 1100)
    environ = {**ENVIRON, "AGENTIHOOKS_SEAT_BRIEF_MAX_BYTES": str(budget)}
    assert seat_brief.main(["brief"], environ) == 0
    out = capsys.readouterr().out
    assert len(out.encode("utf-8")) <= budget
    assert "- note, 0 days old: own-1099 漢字\n" in out
    assert "�" not in out
    shown = re.findall(r"(?m)^- note, 0 days old: own-\d{4} 漢字$", out)
    assert out.endswith(f"{1100 - len(shown)} notes omitted; read them with agentihooks seat notes.\n")


@pytest.mark.feature("seat-brief-budget")
def test_canon_overflow_keeps_newest_canon_and_the_own_notes_share(
    store: RedisStore, capsys: pytest.CaptureFixture[str]
) -> None:
    for number in range(30):
        store.memory.learn("ci-1@sw", "earlier", f"canon-{number:02d} " + "漢" * 30, number, "canon")
    seed_notes(store, 2)
    assert seat_brief.main(["brief"], {**ENVIRON, "AGENTIHOOKS_SEAT_BRIEF_MAX_BYTES": "512"}) == 0
    out = capsys.readouterr().out
    assert len(out.encode("utf-8")) <= 512
    assert "canon-29" in out
    assert "canon-00" not in out
    assert "- note, 0 days old: own-0001 漢字\n- note, 0 days old: own-0000 漢字\n" in out
    shown = re.findall(r"(?m)^- canon, 0 days old: canon-\d{2} ", out)
    assert out.endswith(f"{30 - len(shown)} notes omitted; read them with agentihooks seat notes.\n")


@pytest.mark.feature("seat-brief-budget")
def test_seat_notes_order_canon_first_then_newest_own_notes_and_data() -> None:
    notes = [
        {"maturity": "note", "text": "old own", "at": 1, "number": 1, "seat": SEAT},
        {"maturity": "canon", "text": "old canon", "at": 2, "number": 1, "seat": "ci-1@sw"},
        {"maturity": "insight", "text": "new insight", "at": 4, "number": 3, "seat": SEAT},
        {"maturity": "insight", "text": "foreign insight", "at": 4, "number": 3, "seat": "ci-1@sw"},
        {"maturity": "note", "text": "new own", "at": 4, "number": 4, "seat": SEAT},
        {"maturity": "canon", "text": "new canon", "at": 5, "number": 2, "seat": "ci-1@sw"},
        {"maturity": "note", "text": "withheld", "at": 6, "seat": SEAT, "withheld": True},
        {"maturity": "data", "text": "raw data", "at": 7, "seat": SEAT},
    ]
    assert sources.seat_notes(notes, SEAT, 0) == sources.Learned(
        canon=("- canon, 0 days old: new canon", "- canon, 0 days old: old canon"),
        own=("- note, 0 days old: new own", "- insight, 0 days old: new insight", "- note, 0 days old: old own"),
        data=("- data, 0 days old: raw data",),
    )


@pytest.mark.feature("seat-brief-budget")
def test_quick_seats_apply_the_same_budget_to_newest_multiline_notes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    seat = registry.Seat(1, "eng-1", "w1:p1", "codex", "quick-abc-eng-1")
    registry.save(tmp_path, registry.Swarm("quick-abc", "/work", (seat,)))
    paths.create(tmp_path, ["eng-1"])
    paths.culture(tmp_path).write_text("Quick culture.")
    paths.learned(tmp_path, "eng-1").write_text(
        "\n".join(f"- quick-{n:04d} 漢字\n  continuation-{n:04d}" for n in range(1100))
    )
    environ = {member.DIR_ENV: str(tmp_path), member.SEAT_ENV: "eng-1", "AGENTIHOOKS_SEAT_BRIEF_MAX_BYTES": "1024"}
    assert seat_brief.main(["brief"], environ) == 0
    out = capsys.readouterr().out
    assert len(out.encode("utf-8")) <= 1024
    assert out.startswith("Seat eng-1 of quick swarm quick-abc.\nCulture:\nQuick culture.\n")
    assert "- quick-1099 漢字\n  continuation-1099" in out
    assert "quick-0000" not in out
    shown = re.findall(r"(?m)^- quick-\d{4} 漢字\n  continuation-\d{4}$", out)
    assert out.endswith(f"{1100 - len(shown)} notes omitted; read them with agentihooks seat notes.\n")


@pytest.mark.parametrize("budget", ["invalid", "0", "-1", "1"])
@pytest.mark.feature("seat-brief-budget")
def test_an_unusable_budget_returns_an_error_without_printing_a_brief(
    store: RedisStore, capsys: pytest.CaptureFixture[str], budget: str
) -> None:
    assert seat_brief.main(["brief"], {**ENVIRON, "AGENTIHOOKS_SEAT_BRIEF_MAX_BYTES": budget}) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("seat brief:")


@pytest.mark.parametrize("budget", [512, 1024])
@pytest.mark.feature("seat-brief-budget")
def test_oversized_culture_is_clipped_at_a_utf8_boundary_and_leaves_notes_their_share(
    store: RedisStore, capsys: pytest.CaptureFixture[str], budget: int
) -> None:
    seed_notes(store, 2)
    store.culture.set("sw", "漢" * 1100, by="operator")
    assert seat_brief.main(["brief"], {**ENVIRON, "AGENTIHOOKS_SEAT_BRIEF_MAX_BYTES": str(budget)}) == 0
    out = capsys.readouterr().out
    assert len(out.encode("utf-8")) <= budget
    kept = out.split("\nCulture:\n", 1)[1].split("\nCulture clipped: ", 1)[0]
    assert kept and set(kept) == {"漢"}
    assert f"\nCulture clipped: {3300 - len(kept.encode())} bytes dropped; read it whole with " in out
    assert "agentihooks swarm sw culture show.\nHandoff:\nnone\n" in out
    assert "- note, 0 days old: own-0001 漢字\n- note, 0 days old: own-0000 漢字\n" in out
    assert "�" not in out
    assert out.endswith("0 notes omitted; read them with agentihooks seat notes.\n")


@pytest.mark.feature("seat-brief-budget")
def test_empty_brief_fits_its_exact_minimum_budget(store: RedisStore, capsys: pytest.CaptureFixture[str]) -> None:
    expected = (
        "Seat eng-1@sw.\nCulture:\nnone\nHandoff:\nnone\nLatest recap:\nnone\nCanon notes:\nnone\nLearned notes:\nnone\n"
        "0 notes omitted; read them with agentihooks seat notes.\n"
    )
    environ = {**ENVIRON, "AGENTIHOOKS_SEAT_BRIEF_MAX_BYTES": str(len(expected.encode()))}
    assert seat_brief.main(["brief"], environ) == 0
    assert capsys.readouterr().out == expected
    environ["AGENTIHOOKS_SEAT_BRIEF_MAX_BYTES"] = str(len(expected.encode()) - 1)
    assert seat_brief.main(["brief"], environ) == 1
    assert capsys.readouterr().err == (
        "seat brief: AGENTIHOOKS_SEAT_BRIEF_MAX_BYTES is too small for the seat header, labels and omitted count\n"
    )


@pytest.mark.feature("seat-brief-budget")
def test_all_complete_notes_that_exactly_fit_are_shown(store: RedisStore, capsys: pytest.CaptureFixture[str]) -> None:
    store.memory.learn(SEAT, "earlier", "one", 1)
    store.memory.learn(SEAT, "earlier", "two", 2)
    expected = (
        "Seat eng-1@sw.\nCulture:\nnone\nHandoff:\nnone\nLatest recap:\nnone\nCanon notes:\nnone\n"
        "Learned notes:\n- note, 0 days old: two\n- note, 0 days old: one\n"
        "0 notes omitted; read them with agentihooks seat notes.\n"
    )
    assert seat_brief.main(["brief"], {**ENVIRON, "AGENTIHOOKS_SEAT_BRIEF_MAX_BYTES": str(len(expected.encode()))}) == 0
    assert capsys.readouterr().out == expected


@pytest.mark.feature("seat-brief-budget")
def test_ascii_culture_fills_the_room_its_clip_line_leaves(
    store: RedisStore, capsys: pytest.CaptureFixture[str]
) -> None:
    store.culture.set("sw", "x" * 1000, by="operator")
    assert seat_brief.main(["brief"], {**ENVIRON, "AGENTIHOOKS_SEAT_BRIEF_MAX_BYTES": "400"}) == 0
    out = capsys.readouterr().out
    kept = out.split("\nCulture:\n", 1)[1].split("\nCulture clipped: ", 1)[0]
    assert out == (
        f"Seat eng-1@sw.\nCulture:\n{kept}\nCulture clipped: {1000 - len(kept)} bytes dropped; read it whole with "
        "agentihooks swarm sw culture show.\nHandoff:\nnone\nLatest recap:\nnone\nCanon notes:\nnone\n"
        "Learned notes:\nnone\n0 notes omitted; read them with agentihooks seat notes.\n"
    )
    assert kept == "x" * len(kept)
    assert 0 <= 400 - len(out) <= len("1000") - len(str(1000 - len(kept)))


@pytest.mark.feature("seat-brief-budget")
def test_hidden_data_is_included_in_the_omitted_count(store: RedisStore, capsys: pytest.CaptureFixture[str]) -> None:
    store.memory.learn(SEAT, "earlier", "unshown data", 1, "data")
    assert seat_brief.main(["brief"], ENVIRON) == 0
    out = capsys.readouterr().out
    assert "unshown data" not in out
    assert out.splitlines()[-1] == "1 notes omitted; read them with agentihooks seat notes."


@pytest.mark.feature("seat-brief-budget")
def test_seat_notes_order_ties_and_keep_legacy_records() -> None:
    notes = [
        {"maturity": "note", "text": "legacy", "seat": SEAT},
        {"maturity": "canon", "text": "older canon", "at": 1, "number": 99, "seat": "ci-9@sw"},
        {"maturity": "canon", "text": "newer canon", "at": 2, "number": 1, "seat": "ci-1@sw"},
        {"maturity": "canon", "text": "tied canon B", "at": 0, "number": 0, "seat": "ci-2@sw"},
        {"maturity": "canon", "text": "tied canon A", "at": 0, "number": 0, "seat": "ci-1@sw"},
        {"maturity": "note", "text": "timestamp", "at": 3, "number": 0, "seat": SEAT},
        {"maturity": "note", "text": "number one", "at": 0, "number": 1, "seat": SEAT},
    ]
    assert sources.seat_notes(notes, SEAT, 0) == sources.Learned(
        canon=(
            "- canon, 0 days old: newer canon",
            "- canon, 0 days old: older canon",
            "- canon, 0 days old: tied canon B",
            "- canon, 0 days old: tied canon A",
        ),
        own=("- note, 0 days old: timestamp", "- note, 0 days old: number one", "- note: legacy"),
    )


@pytest.mark.feature("seat-note-age")
def test_seat_notes_prints_the_age_and_mark_and_leaves_a_note_with_no_at_unchanged() -> None:
    now = 20 * note_age.DAY_MS
    notes = [
        {"maturity": "canon", "text": "shared canon", "at": 0, "number": 1, "seat": "ci-1@sw"},
        {"maturity": "note", "text": "own note", "at": now, "number": 1, "seat": SEAT},
        {"maturity": "data", "text": "own figure", "at": now, "number": 2, "seat": SEAT},
        {"maturity": "note", "text": "legacy", "seat": SEAT},
    ]
    assert sources.seat_notes(notes, SEAT, now) == sources.Learned(
        canon=("- canon, 20 days old, check before acting: shared canon",),
        own=("- note, 0 days old: own note", "- note: legacy"),
        data=("- data, 0 days old: own figure",),
    )


@pytest.mark.parametrize(
    "text,canon,own",
    [
        (
            "- canon: older\n  old detail\n- ordinary old\n- canon: newest\n  new detail\n- ordinary new",
            "- canon: newest\n  new detail\n- canon: older\n  old detail",
            "- ordinary new\n- ordinary old",
        ),
        (
            "earlier line\ncontinuation\n\nnewer line\ncontinuation",
            "none",
            "newer line\ncontinuation\nearlier line\ncontinuation",
        ),
    ],
)
@pytest.mark.feature("seat-brief-budget")
def test_quick_canon_and_paragraphs_keep_their_atomic_order(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], text: str, canon: str, own: str
) -> None:
    seat = registry.Seat(1, "eng-1", "w1:p1", "codex", "quick-abc-eng-1")
    registry.save(tmp_path, registry.Swarm("quick-abc", "/work", (seat,)))
    paths.create(tmp_path, ["eng-1"])
    paths.learned(tmp_path, "eng-1").write_text(text)
    assert seat_brief.main(["brief"], {member.DIR_ENV: str(tmp_path), member.SEAT_ENV: "eng-1"}) == 0
    out = capsys.readouterr().out
    assert out.split("\nCanon notes:\n", 1)[1].split("\nLearned notes:\n", 1)[0] == canon
    assert out.split("\nLearned notes:\n", 1)[1].rsplit("\n", 2)[0] == own
    assert out.endswith("0 notes omitted; read them with agentihooks seat notes.\n")
