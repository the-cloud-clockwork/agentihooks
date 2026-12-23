"""One provider transcript is read into catalog events, their byte ranges, its losses and its metadata."""

import json

import pytest

from hooks.memory.importer import read_source, resolve_project

pytestmark = pytest.mark.unit

PROJECT = "github.com/acme/app"
ALIASES = {"/work/app": PROJECT}


def line(**entry):
    return (json.dumps(entry, separators=(",", ":")) + "\n").encode()


def claude(text, cwd="/work/app", session="s-1", **extra):
    return line(type="user", sessionId=session, cwd=cwd, message={"role": "user", "content": text}, **extra)


@pytest.mark.parametrize(
    ("cwd", "expected"),
    [
        ("/work/app", PROJECT),
        ("/work/app/hooks/deep", PROJECT),
        ("/work/app/../app", None),
        ("/elsewhere/app", None),
        ("/work/app2", None),
        ("/work", None),
        ("work/app", None),
        ("", None),
        (None, None),
        (7, None),
    ],
)
def test_a_folder_resolves_only_through_an_absolute_alias_or_its_descendants(cwd, expected):
    assert resolve_project(cwd, ALIASES) == expected


def test_the_longest_aliased_folder_wins():
    aliases = {"/work": "github.com/acme/other", "/work/app": PROJECT}
    assert resolve_project("/work/app/x", aliases) == PROJECT
    assert resolve_project("/work/lib", aliases) == "github.com/acme/other"
    assert resolve_project("/work/app/x", dict(reversed(list(aliases.items())))) == PROJECT


def test_a_claude_source_is_split_into_line_ranges_with_the_project_in_effect_at_each_line():
    first = claude("one")
    second = line(
        type="assistant",
        cwd="/scratch",
        timestamp="2025-01-01T00:00:01Z",
        message={"role": "assistant", "content": [{"type": "text", "text": "two"}, {"type": "text", "text": "três"}]},
    )
    read = read_source("claude", first + b"\n" + second, ALIASES)
    end = len(first) + 1
    assert [(e["sequence"], e["byte_start"], e["byte_end"], e["project_id"]) for e in read.events] == [
        (1, 0, len(first) - 1, PROJECT),
        (2, end, end + len(second) - 1, None),
        (3, end, end + len(second) - 1, None),
    ]
    assert read.events[0]["record"] == {"kind": "user_text", "text": "one", "source_time": None}
    assert read.events[2]["record"] == {"kind": "assistant_text", "text": "três", "source_time": "2025-01-01T00:00:01Z"}
    assert read.losses == []


def test_truncated_unparseable_and_non_object_lines_are_reported_as_losses_with_their_ranges():
    good, bad, listed, tail = claude("ok"), b'{"type":\n', b"[1, 2]\n", b'{"type":"user"'
    data = good + bad + listed + tail
    read = read_source("claude", data, ALIASES)
    assert len(read.events) == 1
    start = len(good)
    assert read.losses == [
        {"byte_start": start, "byte_end": start + len(bad) - 1, "reason": "unparseable line"},
        {"byte_start": start + len(bad), "byte_end": start + len(bad) + len(listed) - 1, "reason": "unparseable line"},
        {"byte_start": len(data) - len(tail), "byte_end": len(data), "reason": "truncated final line"},
    ]
    assert read_source("claude", b"\xff\xfe\n", ALIASES).losses == [
        {"byte_start": 0, "byte_end": 2, "reason": "unparseable line"}
    ]


def test_a_final_line_that_parses_but_is_not_an_object_is_unparseable_rather_than_truncated():
    assert read_source("claude", claude("x") + b"[1]", ALIASES).losses == [
        {"byte_start": len(claude("x")), "byte_end": len(claude("x")) + 3, "reason": "unparseable line"}
    ]


def test_a_complete_final_line_without_a_newline_is_an_event_and_not_a_loss():
    first, last = claude("one"), claude("two").rstrip(b"\n")
    read = read_source("claude", first + last, ALIASES)
    assert [event["record"]["text"] for event in read.events] == ["one", "two"]
    assert read.events[1]["byte_start"] == len(first) and read.events[1]["byte_end"] == len(first + last)
    assert read.losses == []


def test_codex_metadata_and_working_folder_come_from_session_meta_and_turn_context():
    data = (
        line(type="session_meta", timestamp="t0", payload={"id": "cx-1", "cwd": "/work/app", "cli_version": "0.1"})
        + line(type="turn_context", timestamp="t1", payload={"cwd": "/other"})
        + line(
            type="response_item",
            timestamp="t2",
            payload={"type": "message", "role": "user", "content": [{"type": "input_text", "text": "hi"}]},
        )
    )
    read = read_source("codex", data, ALIASES)
    assert [(e["record"]["kind"], e["project_id"]) for e in read.events] == [("meta", PROJECT), ("user_text", None)]
    assert read.metadata == {
        "native_session_id": "cx-1",
        "provider_version": "0.1",
        "working_folders": ["/work/app", "/other"],
        "first_event_time": "t0",
        "last_event_time": "t2",
    }


def test_claude_metadata_keeps_the_first_identity_and_version_and_every_folder_in_order():
    data = (
        claude("a", session="s-1", version="1.0", timestamp="t1")
        + claude("b", cwd="/x", session="s-2", version="2.0", timestamp="t2")
        + claude("c", timestamp="t3")
    )
    assert read_source("claude", data, ALIASES).metadata == {
        "native_session_id": "s-1",
        "provider_version": "1.0",
        "working_folders": ["/work/app", "/x"],
        "first_event_time": "t1",
        "last_event_time": "t3",
    }
    assert read_source("claude", b"", ALIASES).metadata == {
        "native_session_id": None,
        "provider_version": None,
        "working_folders": [],
        "first_event_time": None,
        "last_event_time": None,
    }


def test_non_text_metadata_values_are_ignored():
    data = line(type="user", sessionId=5, cwd=["/work/app"], version=1, timestamp=2, message={"content": "x"})
    read = read_source("claude", data, ALIASES)
    assert read.metadata["native_session_id"] is None
    assert read.metadata["provider_version"] is None
    assert read.metadata["working_folders"] == []
    assert read.metadata["first_event_time"] is None
    assert read.events[0]["project_id"] is None
