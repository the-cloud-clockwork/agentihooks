import json
import os
import time

import pytest

from hooks.lifecycle.config import _entries, load_roots
from hooks.lifecycle.files import classify_files, classify_traces
from hooks.lifecycle.model import Finding, Root
from hooks.lifecycle.state import confirm

from .conftest import snap

DAY = 86400


def old(path, days):
    stamp = time.time() - days * DAY
    os.utime(path, (stamp, stamp))


def test_ttl_and_archive_roots_select_idle_entries_only(tmp_path):
    exchange = tmp_path / "exchange"
    exchange.mkdir()
    for name, days in (("old.json", 20), ("new.json", 2), (".hidden", 30)):
        (exchange / name).write_text("{}")
        old(exchange / name, days)
    ttl = classify_files(Root("x", str(exchange), "ttl", 14), snap())
    assert [(os.path.basename(f.path), f.action) for f in ttl] == [("old.json", "remove")]
    chat = tmp_path / "chat"
    (chat / "archive").mkdir(parents=True)
    for name in ("chat-1.txt", "PROTOCOL.md"):
        (chat / name).write_text("t")
        old(chat / name, 30)
    archived = classify_files(Root("y", str(chat), "archive", 14, include=("chat-*.txt",)), snap())
    assert [(os.path.basename(f.path), f.action) for f in archived] == [("chat-1.txt", "archive")]
    assert classify_files(Root("y", str(chat), "archive", 14, include=("chat-*.txt",)), snap(uptime=5)) == []


def test_actions_become_due_only_after_an_hour_in_the_same_boot(tmp_path):
    state = tmp_path / "gc-state.json"
    item = Finding("/w/a", "r", "worktree", "remove", "x")
    keep = Finding("/w/b", "r", "worktree", "keep", "y")
    first = confirm([item, keep], snap(uptime=10_000), state)
    assert [f.due for f in first] == [False, False]
    assert confirm([item], snap(uptime=12_000), state)[0].due is False
    assert confirm([item], snap(uptime=13_700), state)[0].due is True
    assert json.loads(state.read_text())["seen"]["/w/a"]["uptime"] == 10_000


def test_boot_change_or_action_change_resets_confirmation(tmp_path):
    from dataclasses import replace

    state = tmp_path / "gc-state.json"
    item = Finding("/w/a", "r", "worktree", "remove", "x")
    confirm([item], snap(uptime=10_000), state)
    rebooted = replace(snap(uptime=20_000), boot_id="boot-2")
    assert confirm([item], rebooted, state)[0].due is False
    snapshot_item = replace(item, action="snapshot")
    assert confirm([snapshot_item], replace(snap(uptime=30_000), boot_id="boot-2"), state)[0].due is False


def test_immediate_finding_is_due_on_first_sight(tmp_path):
    state = tmp_path / "gc-state.json"
    now = Finding("/w/a", "r", "worktree", "remove", "x", immediate=True)
    later = Finding("/w/b", "r", "worktree", "remove", "x")
    assert [item.due for item in confirm([now, later], snap(uptime=10_000), state)] == [True, False]
    assert [item.due for item in confirm([now, later], snap(uptime=13_599), state)] == [True, False]
    assert [item.due for item in confirm([now, later], snap(uptime=13_600), state)] == [True, True]


def test_roots_merge_by_id_and_drop_disabled_or_invalid(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    overlay = tmp_path / "lifecycle.json"
    overlay.write_text(
        json.dumps(
            {
                "roots": [
                    {"id": "scratchpad", "budget_gb": 10},
                    {"id": "chat-state", "enabled": False},
                    {"id": "bad", "path": "~/x", "kind": "nope"},
                    {"id": "extra", "path": "~/extra", "kind": "ttl", "idle_days": 3},
                ]
            }
        )
    )
    roots = {root.id: root for root in load_roots([overlay])}
    assert roots["scratchpad"].budget_gb == 10 and roots["scratchpad"].idle_days == 7
    assert roots["scratchpad"].path == str(tmp_path / "scratchpad")
    assert "chat-state" not in roots and "bad" not in roots
    assert roots["extra"].kind == "ttl"
    assert roots["worktrees"].path == str(tmp_path / "dev" / "worktrees")


@pytest.mark.feature("guard-refusal-record")
def test_refusal_traces_root_is_declared_in_the_base_config(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    roots = {root.id: root for root in load_roots([])}
    assert roots["refusal-traces"].kind == "traces"
    assert roots["refusal-traces"].idle_days == roots["injection-traces"].idle_days
    assert roots["refusal-traces"].path == str(tmp_path / ".agentihooks" / "refusals")


@pytest.mark.feature("guard-refusal-record")
def test_refusal_traces_root_is_pruned_through_the_real_lifecycle_sweep(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    root = {root.id: root for root in load_roots([])}["refusal-traces"]
    folder = tmp_path / ".agentihooks" / "refusals"
    folder.mkdir(parents=True)
    ended, live = folder / "ended-old.jsonl", folder / "live-old.jsonl"
    ended.write_text("{}\n")
    live.write_text("{}\n")
    old(ended, 20)
    old(live, 20)
    found = classify_traces(root, snap(sessions={42: "live-old"}))
    assert [os.path.basename(f.path) for f in found] == ["ended-old.jsonl"]


def test_entries_skip_a_missing_file_a_directory_or_invalid_json(tmp_path):
    invalid = tmp_path / "invalid.json"
    invalid.write_text("{not json")
    valid = tmp_path / "valid.json"
    roots = [{"id": "extra"}, {"path": "~/x"}, {"id": ""}, {"id": None}, "x", None, 1]
    valid.write_text(json.dumps({"roots": roots}))
    assert _entries(tmp_path / "missing.json") == []
    assert _entries(tmp_path) == []
    assert _entries(invalid) == []
    for text in ("null", "[]", "{}"):
        invalid.write_text(text)
        assert _entries(invalid) == []
    assert _entries(valid) == [{"id": "extra"}]
