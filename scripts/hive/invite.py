"""agentihooks hive invite: mint a hive member and write its credential into the OpenBao record a hive mounts."""

import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, TypeGuard

import yaml

from scripts import openbao_kv
from scripts.hive import auth, bus_revocations, machine, member_swarms, names

if TYPE_CHECKING:
    from scripts.inbox.record_client import StoreClient

CREDENTIAL = "credential"
SWARM_URL = "swarm_url"
CA_PEM = "ca_pem"
HIVE_URL = "AGENTIHOOKS_HIVE_URL"
HIVE_ID = "AGENTIHOOKS_HIVE_ID"
LAN_URL_ENV = "AGENTIHOOKS_HIVE_LAN_URL"
LAN_LEDGER_ENV = "AGENTIHOOKS_HIVE_LAN_LEDGER_URL"
SIGNER_URL = "url"
HIVE_TOKEN_PATH = "k8s/agentihooks-hive-openbao"
HIVE_TOKEN_FIELD = "token"
HIVE_POLICY = "agentihooks-hive"
HIVE_MEMBER_ROLE = "agentihooks-hive-member"
DEFINITION_REPO = "the-cloud-clockwork/antoncore"
DEFINITION_PATH = "k8s/templates/hive-environment.yaml"
DEFINITION_REF = "dev"
Run = Callable[..., subprocess.CompletedProcess[str]]


@dataclass(frozen=True)
class Request:
    label: str
    path: str
    like: str | None = None
    url: str | None = None
    swarm_url: str | None = None
    ledger_ca: str | None = None
    bus_url: str | None = None
    signer_path: str | None = None
    swarms: tuple[str, ...] = ()
    sync: str | None = None
    minted: Callable[[str], None] | None = None
    masters: bool = False
    part_of: str = ""


def default_path(label: str) -> str:
    return f"k8s/agentihooks-hive-{label}"


def on_lan(request: Request, environ: Mapping[str, str]) -> Request:
    url = request.url or environ.get(LAN_URL_ENV)
    swarm_url = request.swarm_url or environ.get(LAN_LEDGER_ENV)
    if not url:
        raise auth.HiveError(f"a LAN invite needs {LAN_URL_ENV} or --url")
    if not swarm_url:
        raise auth.HiveError(f"a LAN invite needs {LAN_LEDGER_ENV} or --swarm-url")
    return replace(request, url=url, swarm_url=swarm_url)


def identity(redis: "StoreClient", label: str) -> tuple[str, str]:
    """The name a label means and the name its record carries: an existing hive's own two, found by its code or its old
    name, else the label itself, refused outside the hive name rule."""
    member = machine.named_member(redis, label)
    if member is None:
        return names.check(label), label
    name = str((auth.member(redis, member) or {}).get("name") or label)
    return name, machine.made_as(redis, member, name)


def masters_identity(redis: "StoreClient", label: str | None) -> tuple[str, str, str]:
    """The name of a hive's masters member and the name its record carries, those of the one it has or a fresh code,
    and the id of the hive; refused without such a hive."""
    hive = machine.named_member(redis, label) if label else None
    if hive is None:
        raise auth.HiveError(
            f"--masters makes the masters member of a hive, and no hive is named {label or '(no name given)'}; "
            "invite the hive first"
        )
    parts = auth.parts(redis)
    _own_hive(parts, hive, f"{label}")
    for part, owner in parts.items():
        if owner == hive and (found := auth.member(redis, part)):
            return *identity(redis, str(found["name"])), hive
    code = names.fresh(machine.recorded(redis))
    return code, code, hive


def _own_hive(parts: Mapping[str, str], member: str | None, label: str) -> None:
    """Refuse a masters member where a hive is asked for."""
    if member in parts:
        raise auth.HiveError(f"{label} is the masters member of another hive; invite that hive with --masters")


def _following(redis: "StoreClient", request: Request, label: str, previous: str) -> list[str]:
    """The masters members that follow a hive to the member replacing its previous one; refused for an invite that would
    make a masters member a hive."""
    parts = auth.parts(redis)
    if not request.part_of:
        _own_hive(parts, machine.named_member(redis, label), label)
    return [part for part, hive in parts.items() if hive == previous]


def invite(
    redis: "StoreClient",
    bao: openbao_kv.OpenBao,
    request: Request,
    run: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> str:
    label, made_as = identity(redis, request.label)
    previous = _env(_read(bao, request.path).get(CREDENTIAL)).get(HIVE_ID, "")
    moved = _following(redis, request, label, previous)
    like = _read(bao, request.like) if request.like else {}
    if request.like and not like:
        raise auth.HiveError(f"the record {request.like} that --like names is empty or missing")
    sample = _env(like.get(CREDENTIAL))
    url = request.url or sample.get(HIVE_URL)
    if not url:
        raise auth.HiveError("the hive URL is unknown: pass --url or --like with a hive record")
    entries = {
        SWARM_URL: request.swarm_url or like.get(SWARM_URL),
        CA_PEM: like.get(CA_PEM) or request.ledger_ca,
    }
    entries = {key: value for key, value in entries.items() if value}
    signer = _scoped_signer(bao, request.signer_path)
    access, accessor = _openbao_access(bao, label, run, request.masters)
    grant = _mint(redis, bao, label, accessor)
    if made_as != label:
        auth.rename(redis, grant["id"], label, made_as)
    if request.minted is not None:
        request.minted(f"{grant['id']}")
    member_settings = {"AGENTIHOOKS_SWARM_URL": entries.get(SWARM_URL)}
    bus_url = request.bus_url or sample.get("AGENTIHOOKS_BUS_URL") or signer.get(SIGNER_URL)
    if bus_url:
        member_settings.update(AGENTIHOOKS_BUS="nats", AGENTIHOOKS_BUS_URL=bus_url)
    member_settings.update(access)
    try:
        auth.link(redis, dict.fromkeys(moved, grant["id"]) | {grant["id"]: request.part_of})
        scoped = member_swarms.FIELD in signer
        if scoped:
            member_settings["AGENTIHOOKS_BUS_SCOPED"] = "1"
        entries[CREDENTIAL] = auth.env_text(url, grant | auth.named_hive(redis, grant["id"])) + "".join(
            f"{key}={value}\n" for key, value in member_settings.items() if value
        )
        total = openbao_kv.merge(bao, request.path, entries)
        if scoped:
            member_swarms.assign(bao, request.signer_path, [grant["id"]], request.swarms)
    except (openbao_kv.OpenBaoError, auth.HiveError) as exc:
        links = dict.fromkeys(moved, previous) | {grant["id"]: ""}
        raise auth.HiveError("; ".join([str(exc), *_undone(redis, bao, grant["id"], links)])) from None
    done = f"invited hive member {grant['id']} as {label}; {openbao_kv.summary(request.path, entries, total)}"
    if scoped:
        done = "; ".join([done, *member_swarms.sync(request.sync, run)])
    if previous and previous != grant["id"]:
        return f"{done}; {_replaced(redis, bao, previous)}"
    return done


def _undone(redis: "StoreClient", bao: openbao_kv.OpenBao, member: str, links: Mapping[str, str]) -> list[str]:
    """Revoke the member of a failed invite and put the links back, each whatever the other does, and say what did not
    work."""
    problems: list[str] = []
    try:
        auth.revoke(redis, member, bao)
    except auth.HiveError as exc:
        problems.append(f"the new member {member} was not revoked ({exc})")
    try:
        auth.link(redis, links)
    except auth.HiveError as exc:
        problems.append(f"the masters member links were not put back ({exc})")
    return problems


def _replaced(redis: "StoreClient", bao: openbao_kv.OpenBao, previous: str) -> str:
    """Revoke the member the record named before, and say how far that got."""
    try:
        auth.revoke(redis, previous, bao)
    except auth.HiveError as exc:
        return f"the previous member was not revoked ({exc})"
    if not bus_revocations.unsent(redis, previous):
        return f"revoked the previous member {previous}"
    return (
        f"revoked the previous member {previous}, whose NATS credential works until "
        f"agentihooks hive revoke {previous} ends it"
    )


def _mint(redis: "StoreClient", bao: openbao_kv.OpenBao, label: str, accessor: str) -> dict[str, str]:
    """Mint the member, revoking its new OpenBao token when the mint is refused so no token outlives the invite."""
    try:
        return auth.mint(redis, label, accessor)
    except auth.HiveError as exc:
        if not accessor:
            raise
        try:
            openbao_kv.revoke_accessor(bao, accessor)
        except openbao_kv.OpenBaoError as revoked:
            raise auth.HiveError(f"{exc}; the new member OpenBao token was not revoked ({revoked})") from None
        raise


def _read(bao: openbao_kv.OpenBao, path: str) -> dict[str, str]:
    try:
        return openbao_kv.read(bao, path)[0]
    except openbao_kv.OpenBaoError as exc:
        raise auth.HiveError(str(exc)) from None


def _openbao_access(bao: openbao_kv.OpenBao, label: str, run: Run | None, masters: bool) -> tuple[dict[str, str], str]:
    """Return the shared hive OpenBao address and a token minted for this member with its accessor, or nothing for a
    member that hosts no masters."""
    if not masters or not _read(bao, HIVE_TOKEN_PATH).get(HIVE_TOKEN_FIELD):
        return {}, ""
    url = shared_openbao_url(run or subprocess.run)
    body = {"policies": [HIVE_POLICY], "display_name": f"hive-{label}", "meta": {"hive": label}}
    try:
        token, accessor = openbao_kv.create_token(bao, HIVE_MEMBER_ROLE, body)
    except openbao_kv.OpenBaoError as exc:
        raise auth.HiveError(f"the member OpenBao token was not created ({exc})") from None
    return {openbao_kv.URL_ENV: url, openbao_kv.TOKEN_ENV: token}, accessor


def shared_openbao_url(run: Run) -> str:
    """Return the OpenBao address the shared hive environment definition gives every hive, refusing one without it."""
    from scripts.hive import create_github

    text = create_github.read(run, DEFINITION_REPO, DEFINITION_PATH, DEFINITION_REF)
    try:
        definition = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise auth.HiveError(f"the shared hive definition {DEFINITION_PATH} is not YAML ({exc})") from None
    url = _field(_field(definition, "literals"), openbao_kv.URL_ENV)
    if not url:
        raise auth.HiveError(f"the shared hive definition {DEFINITION_PATH} names no {openbao_kv.URL_ENV}")
    return str(url)


def _field(mapping: object, key: str) -> object:
    """Return key of a parsed YAML mapping, or None when it is not a mapping."""
    return mapping.get(key) if _is_mapping(mapping) else None


def _is_mapping(value: object) -> TypeGuard[dict[str, object]]:
    """Return whether a parsed YAML value is a mapping."""
    return isinstance(value, dict)


def _scoped_signer(bao: openbao_kv.OpenBao, path: str | None) -> dict[str, str]:
    """Read the hub signer record at path, refusing one without member swarms; no path reads nothing."""
    if not path:
        return {}
    signer = _read(bao, path)
    if member_swarms.FIELD not in signer:
        raise auth.HiveError(member_swarms.unscoped(path))
    return signer


def _env(text: str | None) -> dict[str, str]:
    lines = text.splitlines() if text else []
    return dict(line.partition("=")[::2] for line in lines if "=" in line)
