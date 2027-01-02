"""agentihooks hive add: a UI hive saves a machine in herdr and delivers its member credential over SSH."""

import json
import os
import re
import subprocess
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from scripts.hive import auth, hive_state, names, registry, ssh_names
from scripts.hive.placement import YES

if TYPE_CHECKING:
    from scripts.inbox.record_client import StoreClient

REMOTE_SESSION = "default"
MACHINES = f"{auth.PREFIX}:machines"
LIST = ("herdr", "machine", "list", "--json")
POD = re.compile(r"(?P<hive>.+)-[01]")
HERDR_TIMEOUT_S = 300
SSH_TIMEOUT_S = 60
STRICT_LOGIN = ("ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes")
# The remote shell resolves its own home; a worker hive's sshd sets AGENTIHOOKS_HOME.
DELIVER = (
    'umask 077 && home="${AGENTIHOOKS_HOME:-$HOME/.agentihooks}" && mkdir -p "$home" '
    '&& cat > "$home/hive.env.new" && mv "$home/hive.env.new" "$home/hive.env"'
)
DELIVER_CA = (
    'home="${AGENTIHOOKS_HOME:-$HOME/.agentihooks}" && ca="${LEDGER_CA_FILE:-$home/ledger-ca.pem}" '
    '&& mkdir -p "$(dirname "$ca")" && cat > "$ca.new" && mv "$ca.new" "$ca"'
)


@dataclass(frozen=True)
class Delivery:
    url: str
    ledger_ca: str | None = None


def name(redis: "StoreClient", machine: str, run: Callable[..., subprocess.CompletedProcess[str]]) -> str:
    """The name hive add gives a machine's hive: the one it was given before, else a fresh code. A counted name no
    hive holds any more is replaced, since only a hive made before the rule keeps one."""
    from scripts.storage.errors import Changed

    client: Any = redis
    held, in_use = held_names(redis, run), owned(redis)
    with client.pipeline() as pipe:
        while True:
            try:
                pipe.watch(MACHINES)
                named = pipe.hgetall(MACHINES)
                kept = named.get(machine)
                if kept and (names.valid(kept) or kept in in_use):
                    return kept
                found = names.fresh(held | set(named.values()))
                pipe.multi()
                pipe.hset(MACHINES, machine, found)
                pipe.execute()
                return found
            except Changed:
                continue


def owned(redis: "StoreClient") -> set[str]:
    """The name of every hive member and the name and id of every hive record."""
    records = {str(record[field]) for record in registry.hives(redis) for field in ("name", "id")}
    return records | {str(found["name"]) for found in auth.members(redis).values()}


def recorded(redis: "StoreClient") -> set[str]:
    """Every name a store holds: hives, members, machines hive add named and hives already removed."""
    client: Any = redis
    return owned(redis) | set(client.hvals(MACHINES)) | set(removed(redis))


def held_names(redis: "StoreClient", run: Callable[..., subprocess.CompletedProcess[str]]) -> set[str]:
    return recorded(redis) | {str(saved["label"]) for saved in _listed(run) if saved.get("label")}


def made_as(redis: "StoreClient", hive_id: str, name: str) -> str:
    """The name a hive's release, namespace, folder and OpenBao record carry: the one its worker last started under,
    else the one its member was renamed from, else its name."""
    member, record = auth.member(redis, hive_id) or {}, registry.show(redis, hive_id) or {}
    return str(record.get("made_as") or member.get("made_as") or name)


def host(target: str) -> str:
    found = endpoint(target)
    if not found:
        raise auth.HiveError(f"the SSH target {target!r} names no host")
    return found


def endpoint(target: str) -> str | None:
    try:
        parsed = urlsplit(target if "://" in target else f"ssh://{target}")
        port = parsed.port
    except ValueError:
        return None
    if not parsed.hostname:
        return None
    name = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
    return f"{name}:{port}" if port not in (None, 22) else parsed.hostname


def ssh_config() -> Path:
    return Path.home() / ".ssh" / "config"


def _parts(target: str) -> tuple[str | None, str, int | None]:
    """The user, host and port of an SSH target; an unreadable one has no host."""
    try:
        parsed = urlsplit(target if "://" in target else f"ssh://{target}")
        return parsed.username, parsed.hostname or "", parsed.port
    except ValueError:
        return None, "", None


def named_target(target: str, config: Path) -> str:
    """The target under the name the ssh settings give its address, since ssh offers a named host's key only for the
    name. A target with a port of its own, such as a cluster hive's, stays."""
    user, address, port = _parts(target)
    if not address or ":" in address or port not in (None, ssh_names.PORT):
        return target
    found = ssh_names.name_of(address, user, config)
    return found.join(target.rsplit(address, 1)) if found else target


def addressed_target(target: str, config: Path) -> str:
    """The target with the address and port behind a host name of the ssh settings."""
    _, name, port = _parts(target)
    found = ssh_names.behind(name, config) if name else None
    if found is None:
        return target
    address = f"[{found.address}]" if ":" in found.address else found.address
    return f"ssh://{address}:{port or found.port}"


def terminal_target(value: object) -> str:
    if not isinstance(value, str):
        return ""
    try:
        parts = urlsplit(value)
        valid = (
            parts.scheme == "ssh"
            and parts.hostname
            and parts.username
            and parts.password is None
            and not (parts.path or parts.query or parts.fragment)
            and (parts.port or 22) > 0
        )
    except ValueError:
        return ""
    return value if valid else ""


def pod_ordinal(member: str) -> str:
    found = re.fullmatch(r".+-([01])", member)
    return found[1] if found else ""


def pod_target(member: str) -> str:
    try:
        targets = json.loads(os.environ.get("HIVE_TERMINAL_TARGETS", "{}"))
    except ValueError:
        return ""
    ordinal = pod_ordinal(member)
    return terminal_target(targets.get(ordinal)) if ordinal and isinstance(targets, dict) else ""


def check_entry_label(label: str) -> None:
    # Important operator order. Do not change. A random code everywhere, never a number or a count.
    hive, separator, suffix = label.rpartition("-")
    if separator and suffix.isdecimal() and names.valid(hive):
        raise auth.HiveError("a herdr entry uses the hive code alone, without a number")


def add(
    redis: "StoreClient",
    local_id: str,
    target: str,
    label: str,
    delivery: Delivery,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> dict:
    check_entry_label(label)
    check_ui(redis, local_id)
    listed = _listed(run)
    _one_per_machine(listed, target, label)
    member = named_member(redis, label)
    if member is None:
        names.check(label)
    _keep(listed, target, label, run)
    removal(redis, label, None)
    if member:
        return {"id": member, "name": label}
    grant = auth.mint(redis, label)
    try:
        run_checked(
            run, ["ssh", "-o", "BatchMode=yes", target, DELIVER], auth.env_text(delivery.url, grant), SSH_TIMEOUT_S
        )
        if delivery.ledger_ca:
            run_checked(run, ["ssh", "-o", "BatchMode=yes", target, DELIVER_CA], delivery.ledger_ca, SSH_TIMEOUT_S)
    except auth.HiveError:
        auth.revoke(redis, grant["id"])
        raise
    return grant


def _one_per_machine(listed: list[dict], target: str, label: str) -> None:
    config = ssh_config()
    machine = host(addressed_target(target, config))
    for saved in listed:
        held = addressed_target(saved.get("target") or "", config)
        if saved.get("label") != label and endpoint(held) == machine:
            raise auth.HiveError(
                f"{machine} already runs hive {saved.get('label')}; one machine runs one hive, "
                "so grow it with more max agents"
            )


def named_member(redis: "StoreClient", label: str) -> str | None:
    """The member a name means: the one that carries it, else the one made under it before it got its code."""
    found = auth.members(redis)
    named = [member_id for member_id, member in found.items() if member["name"] == label]
    made = [member_id for member_id, member in found.items() if member.get("made_as") == label]
    return next(iter([*named, *made]), None)


def pod_hive(label: str) -> str | None:
    """The hive whose pod a herdr label names, by its text alone: hive-jr63-1 is a pod of hive-jr63. A headed hive
    runs in no pod."""
    found = POD.fullmatch(label)
    hive = found["hive"] if found else ""
    counted = names.COUNTED.fullmatch(hive) and not hive.startswith("swarm-master")
    return hive if names.valid(hive) or counted else None


def carried(records: Iterable[Mapping[str, Any]]) -> set[str]:
    """Every name the given hive and member records carry, the one each was made under included."""
    return {str(record[field]) for record in records for field in ("name", "made_as") if record.get(field)}


def terminal_hive(label: str, own: Collection[str]) -> str:
    """The name of the hive a herdr label is a terminal of: the label itself, or the hive whose pod it names unless
    the label is among the names hives carry as their own."""
    return label if label in own else pod_hive(label) or label


def label_member(redis: "StoreClient", label: str) -> str | None:
    """The member a herdr label belongs to: the one it names, else the one whose pod it names."""
    hive = pod_hive(label)
    return named_member(redis, label) or (named_member(redis, hive) if hive else None)


def save(
    redis: "StoreClient", local_id: str, target: str, label: str, run: Callable[..., subprocess.CompletedProcess]
) -> None:
    check_entry_label(label)
    check_ui(redis, local_id)
    _keep(_listed(run), target, label, run)
    removal(redis, label, None)


def check_ui(redis: "StoreClient", local_id: str) -> None:
    local = registry.show(redis, local_id)
    if local is None or local["ui"] != YES:
        raise auth.HiveError(f"hive {local_id} is headless; only a UI hive adds machines")


def _keep(listed: list[dict], target: str, label: str, run: Callable[..., subprocess.CompletedProcess]) -> None:
    check_entry_label(label)
    named = named_target(target, ssh_config())
    if not any(saved.get("target") in (target, named) or saved.get("label") == label for saved in listed):
        _add_entry(named, label, REMOTE_SESSION, run)


def _add_entry(target: str, label: str, session: str, run: Callable[..., subprocess.CompletedProcess[str]]) -> None:
    command = ["herdr", "machine", "add", "--label", label, "--remote-session", session, target]
    run_checked(run, command, None, HERDR_TIMEOUT_S)


def renew(saved: dict[str, Any], config: Path, run: Callable[..., subprocess.CompletedProcess[str]]) -> str | None:
    """Saves a machine again under the name of its address once the login by name answers, and returns the new target.
    An entry herdr refuses under the name is put back as it was."""
    held, label, session = saved["target"], saved["label"], saved.get("session") or REMOTE_SESSION
    named = named_target(held, config)
    if named == held:
        return None
    run_checked(run, [*STRICT_LOGIN, named, "herdr status server"], None, SSH_TIMEOUT_S)
    run_checked(run, ["herdr", "machine", "remove", saved["id"]], None, HERDR_TIMEOUT_S)
    try:
        _add_entry(named, label, session, run)
    except auth.HiveError:
        _add_entry(held, label, session, run)
        raise
    if saved.get("enabled") is False:
        switch(saved_machines(run)[label], False, run, "it was off before")
    return named


def answers(target: str, config: Path, run: Callable[..., subprocess.CompletedProcess[str]]) -> bool:
    """Whether the address itself answers under its trusted host key; a refused login is an answer too. herdr answers
    no question about an entry that is off."""
    try:
        run_checked(run, [*STRICT_LOGIN, named_target(target, config), "herdr status server"], None, SSH_TIMEOUT_S)
    except auth.HiveError as refused:
        return "Permission denied" in str(refused)
    return True


def _listed(run: Callable[..., subprocess.CompletedProcess]) -> list[dict[str, Any]]:
    listed = run_checked(run, list(LIST), None, HERDR_TIMEOUT_S)
    try:
        return json.loads(listed)
    except ValueError as exc:
        raise auth.HiveError(f"herdr machine list answered with output that is not JSON ({exc})") from exc


def saved_machines(run: Callable[..., subprocess.CompletedProcess[str]]) -> dict[str, dict[str, Any]]:
    return {saved["label"]: saved for saved in _listed(run)}


def targets(run: Callable[..., subprocess.CompletedProcess[str]]) -> dict[str, str]:
    return {saved["label"]: saved["target"] for saved in _listed(run)}


def removed(redis: "StoreClient") -> dict[str, str]:
    return hive_state.read(hive_state.records(redis, "machines"), "removed-machines") or {}


def removal(redis: "StoreClient", label: str, reason: str | None) -> None:
    def change(current: dict[str, str] | None) -> dict[str, str]:
        changed = dict(current or {})
        if reason is None:
            changed.pop(label, None)
        else:
            changed[label] = reason
        return changed

    hive_state.amend(hive_state.records(redis, "machines"), "removed-machines", change)


def forget(
    label: str,
    known_hosts: Path,
    run: Callable[..., subprocess.CompletedProcess[str]],
    dry_run: bool,
    reason: str = "hive removed",
) -> list[str]:
    found = [machine for machine in _listed(run) if machine.get("label") == label]
    if not found:
        return [f"herdr holds no machine {label}"]
    config = known_hosts.with_name("config")
    hosts = [known_host(addressed_target(machine["target"], config)) for machine in found]
    if dry_run:
        return [f"would remove herdr machine {label} and the host key of {host}" for host in hosts]
    done = []
    for machine, host in zip(found, hosts, strict=True):
        trusted = known_hosts.is_file()
        if trusted:
            run_checked(run, ["ssh-keygen", "-R", host, "-f", str(known_hosts)], None, SSH_TIMEOUT_S)
        run_checked(run, ["herdr", "machine", "remove", machine["id"]], None, HERDR_TIMEOUT_S)
        done.append(f"removed herdr machine {label}: {reason}")
        if trusted:
            done.append(f"removed the host key of {host}")
    return done


def switch(
    saved: dict[str, Any], enabled: bool, run: Callable[..., subprocess.CompletedProcess[str]], reason: str
) -> list[str]:
    if saved.get("enabled", True) == enabled:
        return []
    verb = "enable" if enabled else "disable"
    run_checked(run, ["herdr", "machine", verb, saved["id"]], None, HERDR_TIMEOUT_S)
    return [f"{verb}d herdr machine {saved['label']}: {reason}"]


def relabel(saved: dict[str, Any], label: str, run: Callable[..., subprocess.CompletedProcess[str]]) -> None:
    """Renames a saved herdr machine in place, keeping its id, target and host key."""
    check_entry_label(label)
    run_checked(run, ["herdr", "machine", "rename", saved["id"], "--label", label], None, HERDR_TIMEOUT_S)


def known_host(target: str) -> str:
    parts = urlsplit(target if "://" in target else f"ssh://{target}")
    return f"[{parts.hostname}]:{parts.port}" if parts.port not in (None, 22) else parts.hostname


def run_checked(
    run: Callable[..., subprocess.CompletedProcess[str]], argv: list[str], stdin: str | None, timeout: int
) -> str:
    try:
        done = run(argv, input=stdin, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise auth.HiveError(f"{argv[0]} failed ({exc})") from exc
    if done.returncode != 0:
        raise auth.HiveError(f"{argv[0]} exited {done.returncode}: {done.stderr.strip()}")
    return done.stdout


def last_line(answer: str) -> str:
    return answer.strip().rpartition("\n")[2]
