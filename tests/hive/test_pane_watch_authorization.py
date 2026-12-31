import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts.scheduler import pane_hosts
from scripts.storage.errors import NotPermitted
from scripts.swarm.health import pane_watch
from scripts.swarm.keyspace import ROOT
from scripts.swarm.store import RedisStore
from tests.hive.member_login import Member
from tests.store_double import StoreDouble, StoreServer


@pytest.mark.feature("dead-pane-watch-findings-grant")
@pytest.mark.parametrize("refused", [False, True])
def test_member_watch_keeps_local_evidence_and_publishes_only_its_exact_findings_key(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    refused: bool,
) -> None:
    server = StoreServer()
    member = Member(server)
    if refused:
        member.granted = tuple(key for key in member.granted if key != "swarm:pane-watch")
    backend = Mock()
    backend.machines.return_value = ["local"]
    backend.observe.return_value = [
        {
            "slug": "swarm",
            "agent": "departed",
            "execution": "execution",
            "pane": "pane",
            "terminal": "terminal",
            "present": True,
            "owned": True,
            "agent_alive": False,
            "viewer_alive": False,
            "last_lines": "saved before close",
        }
    ]
    monkeypatch.setattr(pane_hosts, "Hosts", lambda environ: backend)
    monkeypatch.setattr(pane_hosts, "root", lambda environ: tmp_path)
    monkeypatch.setattr(pane_hosts.publications, "connect", lambda environ: RedisStore(member))
    monkeypatch.setattr(pane_hosts.time, "time", lambda: 1000)
    if refused:
        with pytest.raises(NotPermitted, match="swarm:pane-watch"):
            pane_hosts.once({})
    else:
        assert pane_hosts.once({}) == 0
    events = [json.loads(line) for line in (tmp_path / "incidents.jsonl").read_text().splitlines()]
    assert events[-1]["outcome"] == "success" and events[-1]["last_lines"] == "saved before close"
    backend.act.assert_called_once()
    backend.notify.assert_called_once()
    findings = pane_watch.findings(StoreDouble(server), "swarm", 1001000)
    assert len(findings) == (0 if refused else 1)
    for key in ("swarm:another-watch", f"{ROOT}:swarm:pane-watch", f"{ROOT}:swarm:other:config"):
        with pytest.raises(NotPermitted):
            member.set(key, "unrelated write")
