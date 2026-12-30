"""The power cut of 26 December 2026 as the check a release must pass.

`python -m tests.chaos.gate --plays N --report REPORT` plays the night's cut N times in a row on throwaway message
servers, each time until both record streams ended without a leader and the stream keeper brought them back. It
writes for every play the way each stream came back and the seconds from the servers' start to the open gate, names
the slowest play, and exits 1 with every way a play fell short. No machine is touched.
"""

import argparse
import asyncio
import json
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from tests.chaos import power, tasks

SCENE, WHOLE = "night-keeper", "night-whole"
PLAYS, MOST_CUTS, WITHIN_S, AIM_S, MOST_SAID = 5, 3, 120.0, 600.0, 400
OPEN, BY_THE_KEEPER = "records", "by the keeper"
GATE_STREAM = power.stream(power.BUCKET)
SHORT = (
    ("lost", "acknowledged records lost"),
    ("unheld", "warm keys without the record that reached a disk"),
    ("revived", "deleted keys back"),
)


def met(report: Mapping[str, Any]) -> bool:
    """Whether the cut met the fault of the night: the keeper had to bring every record stream back."""
    return all(str(one.get("way", "")).startswith(BY_THE_KEEPER) for one in report["streams"].values())


def back_after_s(report: Mapping[str, Any]) -> float:
    """The seconds from the start of the servers after the cut to the open gate and, in a play with the swarm's
    starters, to the last of them at work."""
    stages = report["stages"]
    opened = [float(one["after_s"]) for one in report["streams"].values()]
    at_work = (report.get("starters") or {}).get("at_work_after_s") or {}
    return round(stages["started again"] - stages["cut"] + max([*opened, *at_work.values()]), 1)


def unrecorded(report: Mapping[str, Any]) -> list[str]:
    """The miss of a play that read the keeper's record beside the gate and found none that ends with the gate
    opened."""
    left = [(line.get("stream"), line.get("step")) for line in report.get("record", [])]
    if "record" not in report or left[-1:] == [(GATE_STREAM, "opened")]:
        return []
    return ["the keeper left no record beside the gate that ends with the gate opened"]


def misses(report: Mapping[str, Any]) -> list[str]:
    """Every way a play of the night with the keeper falls short of the way back; empty when it shows it whole."""
    found = list[str]()
    if not report["back"]:
        found.append("the record streams are not back with the gate open")
    if report.get("gate") != OPEN:
        found.append(f"the gate says {report.get('gate')!r}")
    steps = [(line["stream"], line["step"]) for line in report.get("keeper", [])]
    if steps[-1:] != [(GATE_STREAM, "opened")]:
        found.append("the keeper did not open the gate as its last step")
    found += unrecorded(report)
    for name, one in report.get("streams", {}).items():
        if not str(one.get("way", "")).startswith(BY_THE_KEEPER):
            found.append(f"{name} came back {one.get('way')}: the cut did not meet the fault")
        found += [
            f"{name}: {len(one[kind])} {words}, the first {one[kind][0]}" for kind, words in SHORT if one.get(kind)
        ]
        if not one.get("takes"):
            found.append(f"{name} takes no new record")
        marks = [steps.index((name, step)) if (name, step) in steps else -1 for step in ("secured", "led", "mended")]
        if -1 in marks or marks != sorted(marks):
            found.append(f"{name} was not secured, then led, then mended")
        history = one.get("history") or {}
        if "copy_messages" in history:
            live = (history["live_messages"], history["live_subjects"])
            copy = (history["copy_messages"], history["copy_subjects"])
            if copy[0] > copy[1] and live[0] <= live[1]:
                found.append(f"{name} holds no subject with more than one record though its newest copy did")
            if live[0] < copy[0] or live[1] < copy[1]:
                found.append(
                    f"{name} holds {live[0]} records of {live[1]} subjects, its newest copy held {copy[0]} of {copy[1]}"
                )
    starters = report.get("starters") or {}
    found += [
        f"the {one['starter']} ended with {one['code']} {one['after_s']} s after the servers started, and what ends "
        f"is started again only after a growing pause: {one['said'][-MOST_SAID:]}"
        for one in starters.get("exits", [])
    ]
    found += [
        f"the {name} is not at work behind the open gate: {said[-MOST_SAID:]}"
        for name, said in starters.get("not_at_work", {}).items()
    ]
    found += [
        f"{name} holds more than one copy and has no leader after the way back" for name in report.get("leaderless", [])
    ]
    found += [
        f"{name} leads short of its copies after the way back: {said}"
        for name, said in report.get("short_of_copies", {}).items()
    ]
    took = back_after_s(report) if "cut" in report["stages"] and report.get("streams") else None
    if took is not None and took > AIM_S:
        found.append(f"the gate opened {took} s after the servers started, the aim is {AIM_S:g} s")
    return found + tasks.misses(report.get("tasks") or {}, took, AIM_S)


def played(folder: Path, scene: power.Scene, within_s: float, binary: str | None = None) -> dict[str, Any]:
    """Play the cut until it meets the fault, at most MOST_CUTS times, and return that play's report with the number
    of cuts it took. A cut after which a stream stood by itself did not meet the fault: with the keeper watching it
    must still end whole, or its report is returned as it is."""
    report = dict[str, Any]()
    for number in range(MOST_CUTS):
        report = asyncio.run(power.play(folder / str(number), scene, within_s=within_s, binary=binary))
        report["cuts"] = number + 1
        if met(report) or not report["back"]:
            break
    return report


def line(number: int, report: Mapping[str, Any], short: list[str]) -> dict[str, Any]:
    """What the gate's report keeps of one play."""
    return {
        "play": number,
        "resources": report.get("resources", {}),
        "cuts": report["cuts"],
        "back_after_s": back_after_s(report) if report.get("streams") else None,
        "starters": (report.get("starters") or {}).get("at_work_after_s"),
        "tasks": {task: tasks.way(one) for task, one in (report.get("tasks") or {}).items()},
        "streams": {
            name: {key: one.get(key) for key in ("way", "leader", "led_after_s", "after_s")}
            for name, one in report.get("streams", {}).items()
        },
        "stages": report["stages"],
        "misses": short,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plays", type=int, default=PLAYS)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--whole", action="store_true", help="play the cut with the swarm's own starters behind it")
    asked = parser.parse_args(argv)
    lines, found = list[dict[str, Any]](), list[str]()
    scene = power.SCENES[WHOLE if asked.whole else SCENE]
    with tempfile.TemporaryDirectory(prefix="power-cut-") as folder:
        for number in range(1, asked.plays + 1):
            report = played(Path(folder) / str(number), scene, WITHIN_S)
            short = misses(report)
            lines.append(line(number, report, short))
            found += [f"play {number}: {reason}" for reason in short]
            print(json.dumps(lines[-1]), flush=True)
    timed = [one for one in lines if one["back_after_s"] is not None]
    slowest = max(timed, key=lambda one: one["back_after_s"]) if timed else None
    said = {"plays": lines, "slowest": slowest, "aim_s": AIM_S, "misses": found}
    asked.report.parent.mkdir(parents=True, exist_ok=True)
    asked.report.write_text(json.dumps(said, indent=2) + "\n")
    if slowest:
        print(
            f"the slowest of {len(lines)} plays had the gate open {slowest['back_after_s']} s after the servers started"
        )
    for reason in found:
        print(f"::error::{reason}")
    return 1 if found or len(lines) < asked.plays else 0


if __name__ == "__main__":
    sys.exit(main())
