"""agentihooks hive code-names: give every existing hive its random code once, in place, and find names still counted."""

import subprocess
import sys
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from scripts.hive import auth, machine, names, registry, scope

if TYPE_CHECKING:
    from scripts.inbox.record_client import StoreClient

Run = Callable[..., subprocess.CompletedProcess[str]]
DONE = "every hive already has its code"
SHARED = ""


def assign(redis: "StoreClient", run: Run, dry_run: bool = False) -> list[str]:
    """Names every hive still outside the rule, on its records first and in herdr last, so a rerun after a failure
    finishes with the codes already stored; the id, login, folder and namespace stay. A joined hive may write no other
    hive's record, so there it only brings its own herdr entries to the codes the registry holds."""
    if scope.member():
        hives = registry.hives(redis)
        coded = {str(hive.get("made_as")): str(hive["name"]) for hive in hives}
        known = {old: name for old, name in coded.items() if old != name and names.valid(name)}
        return _herdr(known, machine.carried(hives), None, run, dry_run) or [DONE]
    records = {str(record["id"]): record for record in registry.hives(redis)}
    members = auth.members(redis)
    own = machine.carried([*records.values(), *members.values()])
    held = machine.held_names(redis, run)
    labels: dict[str, str] = {}
    lines: list[str] = []
    for hive_id in sorted(records.keys() | members.keys()):
        record, member = records.get(hive_id), members.get(hive_id)
        shown = [str(found["name"]) for found in (member, record) if found and found["name"] != hive_id]
        code = next(filter(names.valid, shown), None) or names.fresh(held)
        held.add(code)
        old = [name for name in shown if name != code]
        made_as = str((record or {}).get("made_as") or (member or {}).get("made_as") or next(iter(old), ""))
        for name in {made_as, *old} - {"", code}:
            labels[name] = code if labels.get(name, code) == code else SHARED
        if not old and (record is None or record["name"] == code):
            continue
        before = " and ".join(dict.fromkeys(old)) or hive_id
        lines.append(
            f"would give hive {hive_id} a code in place of {before}"
            if dry_run
            else f"hive {hive_id}: {before} is now {code}"
        )
        if dry_run:
            continue
        if record:
            registry.rename(redis, hive_id, code, made_as)
        if member:
            auth.rename(redis, hive_id, code, made_as)
    return [*lines, *_machines(redis, labels, dry_run), *_herdr(labels, own, held, run, dry_run)] or [DONE]


def _machines(redis: "StoreClient", labels: dict[str, str], dry_run: bool) -> list[str]:
    """Moves the name hive add keeps for each machine to its hive's code."""
    client: Any = redis
    old = {node: name for node, name in client.hgetall(machine.MACHINES).items() if labels.get(name)}
    if old and not dry_run:
        client.hset(machine.MACHINES, mapping={node: labels[name] for node, name in old.items()})
    verb = "would name" if dry_run else "named"
    return [f"{verb} machine {node} after its hive in place of {name}" for node, name in sorted(old.items())]


def _herdr(labels: dict[str, str], own: set[str], held: set[str] | None, run: Run, dry_run: bool) -> list[str]:
    """Renames each saved herdr entry of a hive in place, the terminal of a pod with its number kept; a counted entry
    no hive owns gets a code of its own, unless this host cannot read which names are held."""
    lines: list[str] = []
    codes = dict(labels)
    for label, saved in sorted(machine.saved_machines(run).items()):
        hive = machine.terminal_hive(label, own)
        if hive not in codes and held is not None and names.COUNTED.fullmatch(hive):
            codes[hive] = names.fresh(held)
            held.add(codes[hive])
        if not codes.get(hive):
            continue
        if dry_run:
            lines.append(f"would rename herdr machine {label} in place")
            continue
        code = codes[hive] + label.removeprefix(hive)
        machine.relabel(saved, code, run)
        lines.append(f"renamed herdr machine {label} to {code}")
    return lines


def outside(redis: "StoreClient", run: Run) -> list[str]:
    """Every live hive, page row and saved herdr hive whose name is outside the rule, and every code herdr holds that
    is no hive's; a joined host reads no member records, so it leaves that last one out."""
    from scripts.swarm.store import RedisStore
    from scripts.swarm_ledger.api import monitor

    hives = registry.hives(redis)
    live = [hive for hive in hives if registry.live(hive, int(time.time() * 1000))]
    found = [f"hive {hive['id']} is named {hive['name']}" for hive in live if not names.valid(str(hive["name"]))]
    rows = [name for hive_id, name, _ in monitor.seats(RedisStore(redis), hives, live) if hive_id in _ids(live)]
    found += [f"the page shows {name}" for name in rows if not names.valid(name)]
    labels = list(machine.saved_machines(run))
    found += [f"herdr holds {label}" for label in labels if names.COUNTED.fullmatch(label)]
    if scope.member():
        return found
    carried = {str(record["name"]) for record in (*hives, *auth.members(redis).values())}
    codes = [label for label in labels if names.valid(label) and label not in carried]
    return found + [f"herdr holds {label}, a code no hive carries" for label in codes]


def _ids(hives: list[dict[str, Any]]) -> set[str]:
    return {str(hive["id"]) for hive in hives}


def main() -> int:
    from scripts.swarm.store import redis_client

    found = outside(redis_client(), subprocess.run)
    print("\n".join(found) or "every live hive, page row and herdr entry carries its code")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
