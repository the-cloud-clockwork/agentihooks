import sys
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.inbox import cli
from scripts.inbox.store import InboxStore
from scripts.scheduler import pane_hosts
from scripts.scheduler.pane_watch import Watch
from tests.codex_session.test_dead_pane_watch import pane
from tests.store_double import StoreDouble

MASTER = "master@swarm"


@pytest.fixture
def inbox(monkeypatch: pytest.MonkeyPatch) -> InboxStore:
    store = InboxStore(StoreDouble())
    store.seats.occupy(MASTER, "the-master", 1)
    monkeypatch.setattr(cli, "connect", lambda: store)
    monkeypatch.setattr(cli, "registered_name", lambda: "")

    def command(argv: list[str], environ: dict[str, str], incoming: str | None = None) -> str:
        assert argv[:2] == ["agentihooks", "msg"]
        with monkeypatch.context() as scoped:
            for name in ("AGENTIHOOKS_AGENT_NAME", "CLAUDE_CODE_SESSION_ID"):
                scoped.delenv(name, raising=False)
                if name in environ:
                    scoped.setenv(name, environ[name])
            if cli.main(argv[2:]):
                raise RuntimeError("agentihooks did not complete successfully (1)")
        return ""

    monkeypatch.setattr(pane_hosts, "run", command)
    return store


@pytest.mark.feature("dead-pane-watch-background-notice")
def test_watch_without_an_agent_session_tells_the_master_and_closes_the_ended_screen(
    inbox: InboxStore, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    backend = pane_hosts.Hosts({})
    ended: dict[str, Any] = pane(agent_alive=False, last_lines="Reconnect failed")
    act = Mock()
    monkeypatch.setattr(backend, "machines", lambda: ["local"])
    monkeypatch.setattr(backend, "observe", lambda machine: [ended])
    monkeypatch.setattr(backend, "act", act)
    Watch(tmp_path, backend).run_pass(1000)
    assert Watch(tmp_path, backend).last_day(1000)[-1]["outcome"] == "success"
    act.assert_called_once_with("local", ended, "close")
    told = inbox.mailbox(MASTER)
    assert len(told) == 1 and "Reconnect failed" in told[0].text
    assert told[0].sender in cli.NOTICE_SENDERS


@pytest.mark.feature("dead-pane-watch-background-notice")
def test_failed_watch_command_keeps_its_error_text() -> None:
    script = "import sys; sys.exit('this session has no identity')"
    with pytest.raises(RuntimeError, match=r"\(1\): this session has no identity"):
        pane_hosts.run([sys.executable, "-c", script], {})


@pytest.mark.feature("dead-pane-watch-background-notice")
def test_registered_watch_check_catches_a_notice_without_a_sender(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import dead_pane_watch

    def unnamed(self: pane_hosts.Hosts, slug: str, reason: str) -> None:
        pane_hosts.run(["agentihooks", "msg", "send", f"master@{slug}", reason], self.environ)

    assert dead_pane_watch.background_notice() is True
    assert dead_pane_watch.probe() is True
    monkeypatch.setattr(pane_hosts.Hosts, "notify", unnamed)
    assert dead_pane_watch.background_notice() is False
    assert dead_pane_watch.probe() is False
