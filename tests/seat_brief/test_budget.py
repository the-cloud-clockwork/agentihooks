import json
import re
from pathlib import Path

import fakeredis
import pytest

from scripts import seat_brief
from scripts.quick import member, paths, registry
from scripts.seat_brief import sources
from scripts.swarm.store import AgentRecord, RedisStore

pytestmark = [pytest.mark.unit, pytest.mark.feature("seat-brief-budget")]

SEAT = "eng-1@sw"
ENVIRON = {"AGENTIHOOKS_SWARM": "sw", "AGENTIHOOKS_AGENT_NAME": "engineer@323133-0001"}


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> RedisStore:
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


def test_default_budget_keeps_culture_canon_and_newest_own_notes_from_1100(
    store: RedisStore, capsys: pytest.CaptureFixture[str]
) -> None:
    seed_notes(store, 1100)
    store.culture.set("sw", "Culture takes priority.")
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
    assert "- canon: The shared canon." in out
    assert "Another seat insight." not in out
    shown = re.findall(r"(?m)^- note: own-(\d{4}) 漢字$", out)
    assert shown[0] == "1099"
    assert "0000" not in shown
    assert shown == sorted(shown, reverse=True)
    assert out.endswith(f"{1100 - len(shown)} notes omitted; list them with agentihooks swarm sw learned.\n")


@pytest.mark.parametrize("budget", [512, 1024])
def test_configured_budget_counts_utf8_and_the_final_newline(
    store: RedisStore, capsys: pytest.CaptureFixture[str], budget: int
) -> None:
    seed_notes(store, 1100)
    environ = {**ENVIRON, "AGENTIHOOKS_SEAT_BRIEF_MAX_BYTES": str(budget)}
    assert seat_brief.main(["brief"], environ) == 0
    out = capsys.readouterr().out
    assert len(out.encode("utf-8")) <= budget
    assert "- note: own-1099 漢字\n" in out
    assert "�" not in out
    shown = re.findall(r"(?m)^- note: own-\d{4} 漢字$", out)
    assert out.endswith(f"{1100 - len(shown)} notes omitted; list them with agentihooks swarm sw learned.\n")


def test_canon_overflow_keeps_newest_canon_before_any_own_notes(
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
    assert "own-" not in out
    shown = re.findall(r"(?m)^- canon: canon-\d{2} ", out)
    assert out.endswith(f"{32 - len(shown)} notes omitted; list them with agentihooks swarm sw learned.\n")


def test_learned_text_orders_canon_first_then_newest_visible_notes() -> None:
    notes = [
        {"maturity": "note", "text": "old own", "at": 1, "number": 1},
        {"maturity": "canon", "text": "old canon", "at": 2, "number": 1},
        {"maturity": "insight", "text": "new insight", "at": 4, "number": 3},
        {"maturity": "note", "text": "new own", "at": 4, "number": 4},
        {"maturity": "canon", "text": "new canon", "at": 5, "number": 2},
        {"maturity": "note", "text": "withheld", "at": 6, "withheld": True},
        {"maturity": "data", "text": "raw data", "at": 7},
    ]
    assert sources.learned_text(notes) == (
        "- canon: new canon\n- canon: old canon\n- note: new own\n- insight: new insight\n- note: old own\n"
        "1 data entries are kept on the seat and not shown."
    )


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
    assert out.endswith(f"{1100 - len(shown)} notes omitted; list them with cat {paths.learned(tmp_path, 'eng-1')}.\n")


@pytest.mark.parametrize("budget", ["invalid", "0", "-1", "1"])
def test_an_unusable_budget_returns_an_error_without_printing_a_brief(
    store: RedisStore, capsys: pytest.CaptureFixture[str], budget: str
) -> None:
    assert seat_brief.main(["brief"], {**ENVIRON, "AGENTIHOOKS_SEAT_BRIEF_MAX_BYTES": budget}) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("seat brief:")


@pytest.mark.parametrize("budget", [256, 512])
def test_oversized_culture_is_clipped_at_a_utf8_boundary_before_notes(
    store: RedisStore, capsys: pytest.CaptureFixture[str], budget: int
) -> None:
    seed_notes(store, 2)
    store.culture.set("sw", "漢" * 1100)
    assert seat_brief.main(["brief"], {**ENVIRON, "AGENTIHOOKS_SEAT_BRIEF_MAX_BYTES": str(budget)}) == 0
    out = capsys.readouterr().out
    assert len(out.encode("utf-8")) <= budget
    assert out.startswith(f"Seat {SEAT}.\nCulture:\n漢")
    assert "...\nHandoff:\nnone\n" in out
    assert "own-" not in out
    assert "�" not in out
    assert out.endswith("2 notes omitted; list them with agentihooks swarm sw learned.\n")
