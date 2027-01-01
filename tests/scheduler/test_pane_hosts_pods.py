import json
import time
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.feature_checks import pane_watch_reads_hive_pods as probe
from scripts.feature_checks.pane_watch_finds_user_probe import executable
from scripts.scheduler import pane_hosts, pane_watch
from scripts.swarm.health.pane_watch import findings
from scripts.swarm.store import RedisStore
from tests.codex_session.test_dead_pane_watch import Herdr, pane, watch
from tests.store_double import StoreDouble, StoreServer

LOST = """#!/bin/sh
echo 'the cluster is away' >&2
exit 1
"""
KUBECTL = """#!/bin/sh
echo "$@" >> "$HOME/kubectl"
case "$1" in
get) cat "$HOME/pods.json" ;;
exec) echo 'loaded 3 files'; echo '[{"pane": "in the pod"}]' ;;
esac
"""
DENIED = """#!/bin/sh
echo "$@" >> "$HOME/ssh"
echo 'Permission denied (publickey).' >&2
exit 255
"""


def machines(home: Path, pods: list[dict[str, Any]], kubectl: str = KUBECTL) -> pane_hosts.Hosts:
    tools = home / "bin"
    executable(tools / "kubectl", kubectl)
    executable(tools / "ssh", DENIED)
    (home / "pods.json").write_text(json.dumps({"items": pods}))
    backend = pane_hosts.Hosts({"HOME": str(home), "PATH": f"{tools}:/usr/bin:/bin"})
    backend.catalog = {"pod": probe.MACHINE, "computer": {"label": "lab", "target": "ssh://worker@lab"}}
    return backend


@pytest.fixture(autouse=True)
def hives(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pane_hosts.publications, "connect", Mock())
    monkeypatch.setattr(pane_hosts.registry, "hives", Mock(return_value=probe.HIVES))


@pytest.mark.feature("pane-watch-reads-hive-pods")
def test_a_hive_pod_is_read_through_the_cluster_where_ssh_has_no_login(tmp_path: Path) -> None:
    backend = machines(tmp_path, [probe.pod()])
    assert backend.observe("pod") == [{"pane": "in the pod"}]
    assert backend.observe("pod") == [{"pane": "in the pod"}]
    called = (tmp_path / "kubectl").read_text().splitlines()
    assert (
        called[1:]
        == [f"exec --namespace workers {probe.POD} --container hive -- agentihooks-pane-probe probe --session default"]
        * 2
    )
    assert not (tmp_path / "ssh").exists()


@pytest.mark.feature("pane-watch-reads-hive-pods")
def test_a_machine_outside_the_cluster_is_read_through_ssh_and_asks_no_cluster(tmp_path: Path) -> None:
    backend = machines(tmp_path, [probe.pod()])
    with pytest.raises(RuntimeError, match="Permission denied"):
        backend.observe("computer")
    assert not (tmp_path / "kubectl").exists()


@pytest.mark.feature("pane-watch-reads-hive-pods")
@pytest.mark.parametrize("pods", [[], [probe.pod(phase="Pending")], [probe.pod(name="foreign-worker-0")]])
def test_a_hive_machine_without_its_running_pod_stays_on_ssh(tmp_path: Path, pods: list[dict[str, Any]]) -> None:
    with pytest.raises(RuntimeError, match="Permission denied"):
        machines(tmp_path, pods).observe("pod")
    assert "worker@node" in (tmp_path / "ssh").read_text()


@pytest.mark.feature("pane-watch-reads-hive-pods")
def test_an_unread_cluster_leaves_ssh_and_is_named_when_ssh_is_refused_too(tmp_path: Path) -> None:
    backend = machines(tmp_path, [probe.pod()], LOST)
    with pytest.raises(RuntimeError, match=r"Permission denied.*the cluster is away"):
        backend.observe("pod")


@pytest.mark.feature("pane-watch-reads-hive-pods")
def test_an_action_in_a_hive_pod_never_goes_through_the_cluster(tmp_path: Path) -> None:
    backend = machines(tmp_path, [probe.pod()])
    for action in ("close", "reopen"):
        with pytest.raises(RuntimeError, match="Permission denied"):
            backend.act("pod", {"pane": "w1:p1"}, action)
    assert not (tmp_path / "kubectl").exists()


def refused(slug: str, reason: str) -> None:
    raise RuntimeError("the inbox refused the notice")


@pytest.mark.feature("pane-watch-pass-survives-notice")
def test_a_failed_retry_limit_notice_leaves_the_other_panes_watched_and_is_sent_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    herdr = Herdr()
    for now in (1000, 1120, 1240):
        watch(tmp_path, herdr).run_pass(now)
    herdr.rows["local"].append(pane(agent="other", execution="other", pane="p2", terminal="t2"))
    with monkeypatch.context() as scoped:
        scoped.setattr(herdr, "notify", refused)
        watch(tmp_path, herdr).run_pass(1360)
    assert herdr.actions[-1] == ("local", "p2", "reopen")
    failed = [row for row in watch(tmp_path, herdr).last_day(1360) if row["kind"] == "dead-pane-notice"]
    assert len(failed) == 1
    assert (failed[0]["agent"], failed[0]["slug"], failed[0]["outcome"]) == ("engineer", "swarm", "failed")
    assert "the inbox refused the notice" in failed[0]["reason"]
    watch(tmp_path, herdr).run_pass(1480)
    assert len(herdr.messages) == 1


@pytest.mark.feature("pane-watch-pass-survives-notice")
@pytest.mark.parametrize("broken", ["notify", "slugs"])
def test_an_unreachable_machine_whose_notice_fails_leaves_the_next_machine_watched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    herdr = Herdr()
    herdr.failed.add("remote")
    herdr.rows = {"remote": [], "local": []}
    watch(tmp_path, herdr).run_pass(1000)
    herdr.rows["local"] = [pane()]
    with monkeypatch.context() as scoped:
        scoped.setattr(herdr, broken, Mock(side_effect=RuntimeError("the store is away")))
        watch(tmp_path, herdr).run_pass(1300)
    assert herdr.actions == [("local", "p1", "reopen")]
    failed = [row for row in watch(tmp_path, herdr).last_day(1300) if row["kind"] == "dead-pane-notice"]
    assert [(row["machine"], row["outcome"]) for row in failed] == [("remote", "failed")]
    assert "the store is away" in failed[0]["reason"]
    watch(tmp_path, herdr).run_pass(1420)
    assert len(herdr.messages) == 1


@pytest.mark.feature("pane-watch-pass-survives-notice")
def test_findings_are_stored_when_no_notice_can_be_sent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = RedisStore(StoreDouble(StoreServer()))
    monkeypatch.setattr(pane_hosts, "Hosts", lambda environ: probe.untold())
    monkeypatch.setattr(pane_hosts.publications, "connect", lambda environ: store)
    (tmp_path / "state.json").write_text(json.dumps({"outages": {"first": 0, "second": 0}}))
    monkeypatch.setattr(pane_hosts, "root", lambda environ: tmp_path)
    assert pane_hosts.once({}) == 0
    found = findings(store.redis, "swarm", int(time.time() * 1000))
    assert {finding.kind for finding in found} == {"dead-pane-machine", "dead-pane-notice"}


@pytest.mark.feature("pane-watch-reads-hive-pods")
def test_the_registered_check_passes_and_refuses_an_unread_pod(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks.register import Register

    assert Register()["pane-watch-reads-hive-pods"]() is True
    monkeypatch.setattr(pane_hosts, "pod_commands", Mock(return_value={}))
    assert probe.holds() is False


@pytest.mark.feature("pane-watch-pass-survives-notice")
def test_the_registered_check_refuses_a_pass_that_ends_at_a_notice(monkeypatch: pytest.MonkeyPatch) -> None:
    assert probe.pass_survives() is True
    monkeypatch.setattr(pane_watch.Watch, "_tell", lambda self, *given: self.backend.notify("swarm", ""))
    assert probe.holds() is False
