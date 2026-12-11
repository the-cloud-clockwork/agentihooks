"""Seat brief bounds: the help names each command, shares and pages fill to the byte, a clip ends on the right line."""

import re
import shlex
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
CLIP = re.compile(r"(?m)^(Culture|Handoff|Latest recap) clipped: (\d+) bytes dropped; read it whole with (.+)\.$")
CULTURE = "- Operator rule: ship in priority order."
LINES = "one\ntwo three\nfour five six seven"
FOLLOWING = "Page 1 of 2; read the next with agentihooks seat notes --page 2."


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> RedisStore:
    import fakeredis

    found = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    found.put_agent("sw", AgentRecord("engineer@323133-0001", "eng", "task", seat=SEAT))
    monkeypatch.setattr(sources, "connect", lambda: found)
    return found


def run(capsys: pytest.CaptureFixture[str], argv: list[str], environ: dict[str, str]) -> str:
    assert seat_brief.main(argv, environ) == 0, capsys.readouterr().err
    return capsys.readouterr().out


def brief(learned: sources.Learned, culture: str = "") -> sources.Brief:
    return sources.Brief(SEAT, "", culture, "", learned, sources.Reads("culture show"))


def data(letter: str, length: int) -> str:
    return "- data: " + letter * (length - len("- data: "))


SHAPES = {
    "canon-over-its-share": sources.Learned(
        canon=tuple(f"- canon: canon-{number:02d} " + "c" * 60 for number in range(40)),
        own=tuple(f"- note: own-{number:02d} " + "o" * 8 for number in range(3)),
        data=tuple(f"- data: figure {number:02d}" for number in range(40)),
    ),
    "canon-and-own-over-their-shares": sources.Learned(
        canon=tuple(f"- canon: canon-{number:02d} " + "c" * 60 for number in range(25)),
        own=tuple(f"- note: own-{number:02d} " + "o" * 60 for number in range(25)),
        data=tuple(f"- data: figure {number:02d}" for number in range(10)),
    ),
}


@pytest.mark.feature("seat-brief-budget")
def test_the_seat_help_lists_each_command_with_what_it_prints(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.setenv("PYTHON_COLORS", "0")
    with pytest.raises(SystemExit):
        seat_brief.main(["--help"], {})
    listed = {" ".join(line.split()) for line in capsys.readouterr().out.splitlines()}
    assert {
        "brief Print culture, continuity and newest notes within a byte budget",
        "notes Print the notes the brief left out, one page within the byte budget",
        "handoff Print the seat's whole handoff",
        "recap Print the seat's whole latest recap",
    } <= listed


@pytest.mark.feature("seat-brief-budget")
def test_seat_notes_without_a_page_prints_the_first_page(
    store: RedisStore, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(note_age, "now_ms", lambda: 0)
    store.memory.learn(SEAT, "earlier", "raw figure", 1, "data")
    assert run(capsys, ["notes"], ENVIRON) == "- data, 0 days old: raw figure\nPage 1 of 1.\n"


@pytest.mark.feature("seat-brief-budget")
def test_a_budget_with_no_room_for_a_clip_line_names_the_setting(
    store: RedisStore, capsys: pytest.CaptureFixture[str]
) -> None:
    store.culture.set("sw", "c" * 600, by="operator")
    budget = len((seat_brief.body(SEAT, [seat_brief.NONE] * 5) + seat_brief.footer(0) + "\n").encode()) + 10
    assert seat_brief.main(["brief"], {**ENVIRON, "AGENTIHOOKS_SEAT_BRIEF_MAX_BYTES": str(budget)}) == 1
    assert capsys.readouterr().err == "seat brief: AGENTIHOOKS_SEAT_BRIEF_MAX_BYTES is too small for the clip lines\n"


@pytest.mark.parametrize(
    "size,printed",
    [
        (22, "one\ntwo three\nCulture clipped: 20 bytes dropped; read it whole with culture show."),
        (24, "one\ntwo three\nfour five six\nCulture clipped: 6 bytes dropped; read it whole with culture show."),
    ],
    ids=["last-line-at-half", "last-line-under-half"],
)
@pytest.mark.feature("seat-brief-budget")
def test_a_clip_keeps_the_last_whole_line_only_when_it_holds_half_the_head(size: int, printed: str) -> None:
    assert seat_brief.fit(seat_brief.Part("Culture", LINES, "culture show"), size) == printed


@pytest.mark.parametrize("shape", sorted(SHAPES))
@pytest.mark.feature("seat-brief-budget")
def test_parts_that_fill_the_budget_to_the_byte_print_whole_and_one_byte_less_does_not(shape: str) -> None:
    learned = SHAPES[shape]
    whole = seat_brief.render(brief(learned, CULTURE), 10**6)
    total = len(learned.canon) + len(learned.own) + len(learned.data)
    budget = len(whole.encode()) + len("\n") + len(str(total)) - len(str(len(learned.data)))
    assert seat_brief.render(brief(learned, CULTURE), budget) == whole
    assert seat_brief.render(brief(learned, CULTURE), budget - 1) != whole


@pytest.mark.parametrize(
    "notes,pages",
    [
        ((data("a", 117), data("b", 116), data("c", 117), data("d", 116)), ((0, 1), (2, 3))),
        ((data("a", 118), data("b", 116)), ((0,), (1,))),
    ],
    ids=["two-notes-fill-each-page", "one-byte-over-starts-a-page"],
)
@pytest.mark.feature("seat-brief-budget")
def test_omitted_notes_fill_each_page_to_the_byte_and_no_further(
    notes: tuple[str, ...], pages: tuple[tuple[int, ...], tuple[int, ...]]
) -> None:
    printed = [seat_brief.notes_page(brief(sources.Learned(data=notes)), 300, page) for page in (1, 2)]
    assert printed == [
        "\n".join((*(notes[index] for index in pages[0]), FOLLOWING)),
        "\n".join((*(notes[index] for index in pages[1]), "Page 2 of 2.")),
    ]
    assert all(len(text.encode()) + len("\n") <= 300 for text in printed)


@pytest.mark.feature("seat-brief-budget")
def test_a_clipped_quick_handoff_names_its_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    seat = registry.Seat(1, "eng-1", "w1:p1", "codex", "quick-abc-eng-1")
    registry.save(tmp_path, registry.Swarm("quick-abc", "/work", (seat,)))
    paths.create(tmp_path, ["eng-1"])
    paths.handoff(tmp_path, "eng-1").write_text("h" * 6000)
    environ = {member.DIR_ENV: str(tmp_path), member.SEAT_ENV: "eng-1", "AGENTIHOOKS_SEAT_BRIEF_MAX_BYTES": "4096"}
    out = run(capsys, ["brief"], environ)
    assert [(found[0], found[2]) for found in CLIP.findall(out)] == [
        ("Handoff", f"cat {shlex.quote(str(paths.handoff(tmp_path, 'eng-1')))}")
    ]
