import asyncio
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from scripts.stream_keeper.service import REPAIR_STEPS
from tests.chaos import gate, power, tasks
from tests.chaos.starters import GRACE_S
from tests.events.nats_server import binary

WAY_AT_ONE_COPY = ("begun", "lowered", "raised", "led")


def _starter_tails(tmp_path: Path, report: dict[str, Any], tail: int = 4000) -> str:
    """The last bytes of the hub's and the tasks starter's own logs, for a failed whole play."""
    folder = tmp_path / str(report.get("cuts", 1) - 1) / "starters"
    found = []
    for name in ("hub", "tasks"):
        path = folder / f"{name}.log"
        if path.is_file():
            found.append(f"\n--- {name}.log ---\n{path.read_text(errors='replace')[-tail:]}")
    return "".join(found)


def leaderless(tmp_path: Path) -> dict[str, Any]:
    """Play the night's cut without the keeper until it meets the fault: every copy of both record streams waits
    and none leads."""
    for number in range(gate.MOST_CUTS):
        report = asyncio.run(power.play(tmp_path / str(number), power.NIGHT, within_s=12, binary=binary()))
        waiting = [name for name, one in report["servers"].items() if one["log"].get("catchup aborted, no leader")]
        if waiting == list(power.SERVERS[:3]) and {one["way"] for one in report["streams"].values()} == {"not back"}:
            return report
    pytest.fail(f"the cut did not meet the fault in {gate.MOST_CUTS} plays")


@pytest.mark.timeout(400)
def test_the_power_cut_of_26_december_leaves_both_record_streams_without_a_leader(tmp_path: Path) -> None:
    report = leaderless(tmp_path)

    assert not report["back"], power.told(report)
    assert {name: one["leader"] for name, one in report["streams"].items()} == {
        "KV_swarm-records": "",
        "KV_swarm-login-records": "",
        "KV_beside-the-records": "",
    }, power.told(report)
    assert report["leaderless"] == sorted(report["streams"]), power.told(report)
    assert report["servers"][power.SERVERS[3]]["log"] == {}


@pytest.mark.timeout(500)
@pytest.mark.feature("keeper-finds-its-streams-from-the-servers")
def test_the_stream_keeper_brings_both_record_streams_back_after_that_cut_and_opens_the_gate_last(
    tmp_path: Path,
) -> None:
    report = gate.played(tmp_path, power.SCENES["night-keeper"], gate.WITHIN_S, binary())

    assert gate.misses(report) == [], power.told(report)
    beside = power.stream(power.BESIDE)
    named = json.loads((tmp_path / str(report["cuts"] - 1) / "keeper.json").read_text())["streams"]
    assert beside not in named and named == [power.stream(bucket) for bucket in power.BUCKETS]
    assert json.loads((tmp_path / str(report["cuts"] - 1) / "keeper.json").read_text())["mends_history"] is True
    assert report["streams"][beside]["way"].startswith(gate.BY_THE_KEEPER), power.told(report)
    assert report["leaderless"] == [], power.told(report)
    history = report["streams"][beside]["history"]
    assert history["copy_messages"] > history["copy_subjects"] > 0, power.told(report)
    assert history["live_messages"] > history["live_subjects"] > 0, power.told(report)
    assert history["newest_copy"], power.told(report)
    left = [(line["stream"], line["step"]) for line in report["record"]]
    assert left[-1:] == [(gate.GATE_STREAM, "opened")], power.told(report)
    assert all((name, step) in left for name in report["streams"] for step in ("seen", "led", "mended")), left


@pytest.mark.timeout(500)
@pytest.mark.feature("keeper-needs-no-spare-server")
def test_the_stream_keeper_brings_the_record_streams_back_on_three_servers_with_no_spare_one(tmp_path: Path) -> None:
    """With a fourth server the servers make the copies the keeper took out of the group anew on it; here the only
    places left for them are the two servers whose copies were taken out."""
    report = gate.played(tmp_path, power.SCENES["night-keeper-three"], gate.WITHIN_S, binary())

    assert gate.misses(report) == [], power.told(report)
    assert sorted(report["servers"]) == list(power.SERVERS[:3]), power.told(report)
    assert report["leaderless"] == [], power.told(report)
    steps = [(line["stream"], line["step"]) for line in report["keeper"]]
    for name in report["streams"]:
        marks = [steps.index((name, step)) if (name, step) in steps else -1 for step in WAY_AT_ONE_COPY]
        assert -1 not in marks and marks == sorted(marks), power.told(report)


@pytest.mark.timeout(500)
@pytest.mark.feature("keeper-acts-with-the-rights-it-names")
def test_the_stream_keeper_repairs_with_a_login_that_may_publish_only_what_its_rights_name(tmp_path: Path) -> None:
    report = gate.played(tmp_path, power.SCENES["night-keeper-login"], gate.WITHIN_S, binary())

    assert gate.misses(report) == [], power.told(report)
    assert report["keeper_login_refused"] is True, power.told(report)
    assert any(one["way"].startswith(gate.BY_THE_KEEPER) for one in report["streams"].values()), power.told(report)
    assert report["flow_control_answered"].get(gate.GATE_STREAM, 0) > 0, power.told(report)
    played = tmp_path / str(report["cuts"] - 1)
    logs = "".join((played / name / "server.log").read_text(errors="replace") for name in report["servers"])
    assert logs.count("Violation") == 1, power.told(report)


@pytest.mark.timeout(500)
@pytest.mark.feature("keeper-waits-until-a-copy-is-let-go")
@pytest.mark.parametrize("scene", ["night-keeper-stands", "night-keeper-three-stands"])
def test_the_stream_keeper_brings_back_streams_whose_older_copy_stands_beside_two_newer_ones_that_wait(
    tmp_path: Path, scene: str
) -> None:
    report = gate.played(tmp_path / scene, power.SCENES[scene], gate.WITHIN_S, binary())

    assert gate.misses(report) == [], power.told(report)
    assert {one["way"] for one in report["streams"].values()} == {"by the keeper, its records kept"}, power.told(report)


@pytest.mark.timeout(500)
@pytest.mark.feature("keeper-knows-the-end-of-its-leaders-own-log")
def test_the_stream_keeper_knows_the_older_copys_own_log_when_it_stands_and_leads_again(tmp_path: Path) -> None:
    """The older copy counts the writes it was stranded with once it leads again, above its floor. The store beside
    the records is owed the newer record its other copies hold of each of those keys: a keeper that took the
    stranded ones for writes after the return would leave them alone."""
    scene = power.SCENES["night-keeper-stands-own"]
    report = gate.played(tmp_path, scene, gate.WITHIN_S, binary())

    assert gate.misses(report) == [], power.told(report)
    assert {one["way"] for one in report["streams"].values()} == {"by the keeper, its records kept"}, power.told(report)
    beside = power.stream(power.BESIDE)
    own = [line for line in report["keeper"] if (line["stream"], line["step"]) == (beside, "own log")]
    assert own and all(min(line["records"], line["apart"]) >= scene.early_stuck for line in own), power.told(report)
    assert all(line["newest"].split("@")[0] != report["streams"][beside]["leader"] for line in own), own


@pytest.mark.timeout(500)
def test_the_keeper_reads_every_copy_through_the_file_server_beside_its_message_server(tmp_path: Path) -> None:
    report = gate.played(tmp_path, power.SCENES["night-keeper-served"], gate.WITHIN_S, binary())

    assert gate.misses(report) == [], power.told(report)
    secured = [name for line in report["keeper"] if line["step"] == "secured" for name in line["servers"]]
    assert len(secured) >= 6 and all("@" in name for name in secured), power.told(report)
    settings = json.loads((tmp_path / str(report["cuts"] - 1) / "keeper.json").read_text())
    assert all(store.startswith("http://") for store in settings["stores"].values()) and not settings["befores"]


@pytest.mark.feature("power-cut-plays-interrupted-tasks")
@pytest.mark.timeout(700)
def test_the_swarms_starters_wait_out_that_cut_and_are_at_work_behind_the_open_gate(tmp_path: Path) -> None:
    report = gate.played(tmp_path, power.SCENES["night-whole"], gate.WITHIN_S, binary())
    told = power.told(report) + _starter_tails(tmp_path, report)

    assert gate.misses(report) == [], told
    starters = report["starters"]
    assert starters["exits"] == [] and starters["exits_before_the_cut"] == []
    assert sorted(starters["at_work_after_s"]) == ["controller", "endpoint", "hub", "tasks", "worker"]
    on_records = [after for name, after in starters["at_work_after_s"].items() if name != "hub"]
    assert min(on_records) > power.KEEPER_HELD_S
    held = report["tasks"]
    assert len(held) == 3, told
    assert all(one["interrupted"] and one["successors_after_the_cut"] == 1 for one in held.values()), told
    ways = sorted(tasks.way(one) for one in held.values())
    assert ways == ["resumed by its own agent", "resumed by its own agent", "taken by a fresh agent"], told
    for one in held.values():
        before, after = one["owners"][0]["name"], one["owners"][-1]["name"]
        assert (before == after) == one["resumed"], told
    hub = (tmp_path / str(report["cuts"] - 1) / "starters" / "hub.log").read_text(errors="replace")
    assert "launch check failed" not in hub, told


@pytest.mark.feature("power-cut-whole-wiring")
def test_the_keeper_is_held_back_twice_the_grace_of_a_starter_that_gives_up_and_no_longer() -> None:
    assert power.SCENES["night-whole"].keeper_after_s == 2 * float(GRACE_S)


def test_a_play_that_ends_early_still_writes_its_report_and_keeps_it_as_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(power.EVIDENCE, str(tmp_path / "evidence"))

    with pytest.raises(RuntimeError, match="exited with"):
        asyncio.run(power.play(tmp_path / "early", power.NIGHT, within_s=1, binary="/bin/false"))

    kept = tmp_path / "evidence" / "power" / f"{tmp_path.name}-early"
    report = json.loads((kept / "report.json").read_text())
    assert (report["back"], report["stages"]) == (False, {}) and "exited with" in report["ended_by"]
    assert set(report["servers"]) == set(power.SERVERS) and report["keeper"] == []
    assert (kept / power.SERVERS[0] / "server.log").is_file()


@pytest.mark.feature("power-cut-gate")
def test_power_cut_resource_identity_contains_only_folders_and_ports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(power.EVIDENCE, str(tmp_path / "evidence"))
    folder = tmp_path / "play"
    with pytest.raises(RuntimeError, match="exited with"):
        asyncio.run(power.play(folder, power.NIGHT, within_s=1, binary="/bin/false"))

    resources = json.loads((folder / "report.json").read_text())["resources"]
    assert set(resources) == {"folder", "servers", "starters"}
    assert resources["folder"] == str(folder)
    assert resources["starters"] is None
    assert set(resources["servers"]) == set(power.SERVERS)
    ports = []
    for name, server in resources["servers"].items():
        assert set(server) == {"folder", "client", "route", "monitor", "files", "front", "nowhere"}
        assert server["folder"] == str(folder / name)
        ports.extend(server[key] for key in ("client", "route", "monitor", "files"))
    assert len(set(ports)) == len(ports)
    assert all(0 < port < 65536 for port in ports)


@pytest.mark.timeout(400)
@pytest.mark.parametrize("scene", ["kept", "fast"])
def test_with_synced_writes_both_record_streams_are_back_by_themselves_or_by_the_keeper(
    tmp_path: Path, scene: str
) -> None:
    played = replace(power.SCENES[scene], keeper=True, loss_s=None)

    report = asyncio.run(power.play(tmp_path / scene, played, within_s=120, binary=binary()))

    assert report["back"], power.told(report)
    assert report["gate"].split()[:1] == ["records"], power.told(report)


@pytest.mark.timeout(500)
@pytest.mark.feature("records-outlast-one-host")
@pytest.mark.parametrize("scene", ["fast-worker-lost", "fast-anton-lost", "fast-apart"])
def test_with_the_lead_on_the_synced_drive_the_record_streams_outlast_one_host_lost_or_out_of_reach(
    tmp_path: Path, scene: str
) -> None:
    """Worker 001 alone loses power, Anton alone loses power, or the two do not reach each other for five seconds:
    every stream leads again before the keeper would step in and without its repair, holds every acknowledged write,
    and the lead of both record streams is back on the server whose drive takes every write."""
    report = asyncio.run(power.play(tmp_path / scene, power.SCENES[scene], within_s=120, binary=binary()))

    said = power.told(report)
    assert report["back"] and report["gate"].split()[:1] == ["records"], said
    assert {one["way"] for one in report["streams"].values()} == {"by itself"}, said
    assert not any(one["lost"] or one["unheld"] or one["revived"] for one in report["streams"].values()), said
    steps = [line["step"] for line in report["keeper"]]
    assert steps[:1] == ["started"] and not set(steps) & set(REPAIR_STEPS), said
    assert set(report["home"].values()) == {power.SERVERS[3]}, said
    assert report["leaderless"] == [] and report["short_of_copies"] == {}, said
    without = power.SCENES[scene].apart_s + max(one["led_after_s"] for one in report["streams"].values())
    assert without < power.LIVE_WAITS_S, said
    anton = set(power.SERVERS[:3])
    split = {name: sorted(anton - {name}) for name in anton} | {power.SERVERS[3]: []}
    apart = bool(power.SCENES[scene].apart_s)
    assert report.get("reached_while_apart") == (split if apart else None), said
    assert report.get("routes_cut", 0) >= 3 * apart, said
