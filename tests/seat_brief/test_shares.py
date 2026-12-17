"""Seat brief parts: culture, handoff, recap and canon print whole, own notes page, the footer reconciles."""

import re
from pathlib import Path

import pytest

from scripts import seat_brief
from scripts.handoff import check
from scripts.inbox import note_age
from scripts.quick import member, paths, registry
from scripts.seat_brief import sources
from scripts.swarm.store import AgentRecord, RedisStore

pytestmark = pytest.mark.unit

SEAT = "eng-1@sw"
ENVIRON = {"AGENTIHOOKS_SWARM": "sw", "AGENTIHOOKS_AGENT_NAME": "engineer@323133-0001"}
LABELS = ("Culture", "Handoff", "Latest recap", "Canon notes", "Learned notes")
CLIP = re.compile(r"(?m)^(Culture|Handoff|Latest recap) clipped: (\d+) bytes dropped; read it whole with (.+)\.$")
FOOTER = re.compile(r"\n(\d+) notes omitted; read them with agentihooks seat notes\.\n\Z")
PAGE = re.compile(r"\nPage (\d+) of (\d+)(?:; read the next with agentihooks seat notes --page (\d+))?\.\n\Z")
HELD = "Held whole in the handoff above."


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


def run(capsys: pytest.CaptureFixture[str], argv: list[str], environ: dict[str, str]) -> str:
    assert seat_brief.main(argv, environ) == 0, capsys.readouterr().err
    return capsys.readouterr().out


def part(out: str, label: str) -> str:
    text = out.split(f"\n{label}:\n", 1)[1]
    following = LABELS[LABELS.index(label) + 1] if label != LABELS[-1] else ""
    return text.split(f"\n{following}:\n", 1)[0] if following else FOOTER.split(text)[0]


def omitted_count(out: str) -> int:
    found = FOOTER.search(out)
    assert found, out[-300:]
    return int(found.group(1))


def culture_of(size: int) -> str:
    lines: list[str] = []
    number = 0
    while len("\n".join(lines).encode()) < size:
        lines.append(f"- Operator rule {number:03d}: keep every seat busy, ship in priority order, write plain words.")
        number += 1
    return "\n".join(lines)


def document(intent: str, following: str) -> str:
    return (
        f"# Handoff v2\n\n## Intent\n{intent}\n\n## Done\n- The reader is written. Evidence: run 1.\n\n"
        f"## Stopped at\nWaiting on checks.\n\n## Decisions and promises\nNone.\n\n## Next\n{following}\n\n"
        "## Read first\nNone.\n\n<!-- handoff complete -->\n"
    )


def derived(handoff: str) -> str:
    return "\n\n".join(f"## {heading}\n{check.section(handoff, heading)}" for heading in ("Done", "Stopped at", "Next"))


def sized_handoff(handoff_bytes: int, recap_bytes: int) -> tuple[str, str]:
    lead = "1. Queue the pull request. "
    following = lead + "n" * (recap_bytes - len(derived(document("", "")).encode()) - len(lead))
    handoff = document("i" * (handoff_bytes - len(document("", following).encode())), following)
    return handoff, derived(handoff)


@pytest.mark.feature("seat-brief-budget")
def test_live_sizes_show_the_newest_canon_and_own_notes(store: RedisStore, capsys: pytest.CaptureFixture[str]) -> None:
    store.culture.set("sw", culture_of(21880), by="operator")
    for number in range(147):
        store.memory.learn("master@sw", "earlier", f"canon-{number:03d} " + "c" * 360, number, "canon")
    for number in range(154):
        store.memory.learn(SEAT, "earlier", f"own-{number:03d} " + "o" * 140, number, "note")
    out = run(capsys, ["brief"], ENVIRON)
    assert part(out, "Culture") == culture_of(21880)
    canon = part(out, "Canon notes")
    assert all(f"- canon, 0 days old: canon-{number:03d} {'c' * 360}" in canon for number in range(147))
    assert part(out, "Learned notes") == "none"
    assert omitted_count(out) == 154
    assert "clipped" not in out


@pytest.mark.feature("seat-brief-budget")
def test_an_oversized_handoff_prints_whole_and_holds_its_recap(
    store: RedisStore, capsys: pytest.CaptureFixture[str]
) -> None:
    handoff, recap = sized_handoff(15711, 7834)
    culture = "- Operator rule: " + "c" * 1702 + "."
    store.put_handoff("sw", "task", handoff, seat=SEAT)
    store.memory.add_recap(SEAT, "earlier", "task", recap, at=1)
    store.culture.set("sw", culture, by="operator")
    out = run(capsys, ["brief"], ENVIRON)
    assert part(out, "Culture") == culture
    assert part(out, "Handoff") == handoff.strip()
    assert part(out, "Latest recap") == HELD
    assert "clipped" not in out


@pytest.mark.feature("seat-brief-budget")
def test_a_recap_the_whole_handoff_carries_prints_once(store: RedisStore, capsys: pytest.CaptureFixture[str]) -> None:
    handoff, recap = sized_handoff(3000, 1500)
    store.put_handoff("sw", "task", handoff, seat=SEAT)
    store.memory.add_recap(SEAT, "earlier", "task", recap, at=1)
    out = run(capsys, ["brief"], ENVIRON)
    assert part(out, "Handoff") == handoff.strip()
    assert part(out, "Latest recap") == HELD
    assert CLIP.findall(out) == []


@pytest.mark.feature("seat-brief-budget")
def test_a_note_larger_than_a_page_prints_alone_on_its_page(
    store: RedisStore, capsys: pytest.CaptureFixture[str]
) -> None:
    store.memory.learn(SEAT, "earlier", "small older note", 1, "note")
    store.memory.learn(SEAT, "earlier", "large " + "l" * 3000, 2, "note")
    environ = {**ENVIRON, "AGENTIHOOKS_SEAT_BRIEF_MAX_BYTES": "1024"}
    assert omitted_count(run(capsys, ["brief"], environ)) == 2
    first = run(capsys, ["notes", "--page", "1"], environ)
    second = run(capsys, ["notes", "--page", "2"], environ)
    assert first == (
        f"- note, 0 days old: large {'l' * 3000}\nPage 1 of 2; read the next with agentihooks seat notes --page 2.\n"
    )
    assert second == "- note, 0 days old: small older note\nPage 2 of 2.\n"
    assert seat_brief.main(["notes", "--page", "3"], environ) == 1
    assert "page 3 does not exist" in capsys.readouterr().err


@pytest.mark.feature("seat-brief-budget")
def test_the_footer_count_equals_the_notes_its_command_prints(
    store: RedisStore, capsys: pytest.CaptureFixture[str]
) -> None:
    for number in range(30):
        store.memory.learn("ci-1@sw", "earlier", f"canon-{number:02d} " + "c" * 80, number, "canon")
    for number in range(40):
        store.memory.learn(SEAT, "earlier", f"own-{number:02d} " + "o" * 80, number, "note")
    store.memory.learn(SEAT, "earlier", "raw figure", 50, "data")
    store.memory.learn("ci-1@sw", "earlier", "foreign insight", 51, "insight")
    environ = {**ENVIRON, "AGENTIHOOKS_SEAT_BRIEF_MAX_BYTES": "2048"}
    out = run(capsys, ["brief"], environ)
    omitted = omitted_count(out)
    listed: list[str] = []
    page, pages = 1, 1
    while page <= pages:
        text = run(capsys, ["notes", "--page", str(page)], environ)
        assert len(text.encode()) <= 2048
        found = PAGE.search(text)
        assert found and int(found.group(1)) == page
        pages = int(found.group(2))
        listed += [line for line in text.splitlines() if line.startswith("- ")]
        page += 1
    assert len(listed) == omitted
    shown = [line for line in out.splitlines() if line.startswith("- ")]
    assert not set(shown) & set(listed)
    assert len(shown) + len(listed) == 71
    assert "- data, 0 days old: raw figure" in listed
    assert not [line for line in listed if "foreign insight" in line]


def blocks(text: str) -> list[str]:
    return [block.strip() for block in re.split(r"(?m)^(?=- )", text) if block.strip() and block.strip() != "none"]


@pytest.mark.feature("seat-brief-budget")
def test_quick_seat_note_pages_print_exactly_the_omitted_multiline_blocks(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    seat = registry.Seat(1, "eng-1", "w1:p1", "codex", "quick-abc-eng-1")
    registry.save(tmp_path, registry.Swarm("quick-abc", "/work", (seat,)))
    paths.create(tmp_path, ["eng-1"])
    canon = [f"- canon: règle {number:02d} {'ç' * 40}\n  suite {number:02d} é" for number in range(20)]
    own = [f"- note: leçon {number:02d} {'ü' * 40}\n  détail {number:02d} ñ" for number in range(30)]
    paths.learned(tmp_path, "eng-1").write_text("\n".join(canon + own) + "\n")
    environ = {member.DIR_ENV: str(tmp_path), member.SEAT_ENV: "eng-1", "AGENTIHOOKS_SEAT_BRIEF_MAX_BYTES": "2048"}
    out = run(capsys, ["brief"], environ)
    assert blocks(part(out, "Canon notes")) == list(reversed(canon))
    shown = blocks(part(out, "Canon notes")) + blocks(part(out, "Learned notes"))
    listed: list[str] = []
    page, pages = 1, 1
    while page <= pages:
        text = run(capsys, ["notes", "--page", str(page)], environ)
        assert len(text.encode()) <= 2048
        found = PAGE.search(text)
        assert found and int(found.group(1)) == page
        pages = int(found.group(2))
        listed += blocks(text[: found.start()])
        page += 1
    assert pages >= 2
    assert len(listed) == omitted_count(out)
    assert listed == [block for block in reversed(own) if block not in shown]
    assert sorted(shown + listed) == sorted(canon + own)


@pytest.mark.parametrize("label", ["Culture", "Handoff", "Latest recap"])
@pytest.mark.feature("seat-brief-budget")
def test_a_part_larger_than_the_budget_prints_whole(
    store: RedisStore, capsys: pytest.CaptureFixture[str], label: str
) -> None:
    full = culture_of(6000)
    if label == "Culture":
        store.culture.set("sw", full, by="operator")
    elif label == "Handoff":
        store.put_handoff("sw", "task", full, seat=SEAT)
    else:
        store.memory.add_recap(SEAT, "earlier", "task", full, at=1)
    out = run(capsys, ["brief"], {**ENVIRON, "AGENTIHOOKS_SEAT_BRIEF_MAX_BYTES": "4096"})
    assert part(out, label) == full
    assert "clipped" not in out


@pytest.mark.feature("seat-brief-budget")
def test_a_large_quick_culture_prints_whole(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    seat = registry.Seat(1, "eng-1", "w1:p1", "codex", "quick-abc-eng-1")
    registry.save(tmp_path, registry.Swarm("quick-abc", "/work", (seat,)))
    paths.create(tmp_path, ["eng-1"])
    paths.culture(tmp_path).write_text(culture_of(6000))
    environ = {member.DIR_ENV: str(tmp_path), member.SEAT_ENV: "eng-1", "AGENTIHOOKS_SEAT_BRIEF_MAX_BYTES": "4096"}
    out = run(capsys, ["brief"], environ)
    assert part(out, "Culture") == culture_of(6000)
    assert "clipped" not in out


@pytest.mark.feature("seat-brief-budget")
def test_handoff_and_recap_commands_print_the_whole_part(store: RedisStore, capsys: pytest.CaptureFixture[str]) -> None:
    handoff, recap = sized_handoff(15711, 7834)
    store.put_handoff("sw", "task", handoff, seat=SEAT)
    store.memory.add_recap(SEAT, "earlier", "task", recap, at=1)
    assert run(capsys, ["handoff"], ENVIRON) == handoff.strip() + "\n"
    assert run(capsys, ["recap"], ENVIRON) == recap.strip() + "\n"
