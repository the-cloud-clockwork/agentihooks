"""The NATS accounts that members and services may have beside the swarm account, as the users file lists them.

An account's logins reach a subject of the swarm account through an import of the same name. Only the JetStream API gets
a name of the account's own, api, which each of its logins carries as a tag."""

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast

from scripts.events import nkey, record_names
from scripts.hive import auth

__all__ = ["FIELD", "Account", "covers", "exports", "items", "members", "moved_claims", "parse"]

FIELD = "accounts"
API, KEYS = "$JS.API.", "$KV."
TAKEN = ("SWARM", "SYS")
NAME = re.compile(r"[A-Z][A-Z0-9]*")
LOCAL_API = re.compile(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*")
SUBJECT = re.compile(r"[^\s.]+(?:\.[^\s.]+)*")
LEFT_OUT = (f"{API}CONSUMER.CREATE", f"{API}CONSUMER.DURABLE.CREATE", f"{API}STREAM.CREATE", "$JS.FC.")


@dataclass(frozen=True)
class Account:
    name: str
    api: str
    services: tuple[str, ...]
    streams: tuple[str, ...]
    members: bool = False

    def pair(self, swarm: nkey.KeyPair) -> nkey.KeyPair:
        """The account's key, which the swarm account's key gives."""
        return nkey.derive(swarm, nkey.ACCOUNT, f"account:{self.name}")

    def local(self, subject: str) -> list[str]:
        """What a subject of the swarm account is called in this account. A write to a key value bucket has two names,
        because NATS clients differ in whether they put the API's name before it."""
        if subject.startswith(API):
            return [f"{self.api}.{subject.removeprefix(API)}"]
        return [subject, f"{self.api}.{subject}"] if subject.startswith(KEYS) else [subject]

    def tags(self) -> list[str]:
        return [f"api:{self.api}"]

    def imports(self, swarm: str) -> list[dict[str, str]]:
        """What the account takes from the swarm account, whose public key is swarm."""
        kinds = (("service", self.services), ("stream", self.streams))
        return [
            {"name": here, "subject": subject, "account": swarm, "local_subject": here, "type": kind}
            for kind, listed in kinds
            for subject in listed
            for here in self.local(subject)
        ]

    def record(self) -> dict[str, Any]:
        """The account as the users file lists it, for the hub signer record."""
        listed: dict[str, Any] = {"services": [*self.services], "streams": [*self.streams]}
        return {"name": self.name, "api": self.api, **({"members": True} if self.members else {}), **listed}


def covers(wide: str, narrow: str) -> bool:
    """Whether every message of the subject narrow is one of the subject wide."""
    held, asked = wide.split("."), narrow.split(".")
    for place, token in enumerate(held):
        if token == ">":
            return len(asked) > place
        if place >= len(asked) or asked[place] == ">" or token not in ("*", asked[place]):
            return False
    return len(held) == len(asked)


def _meet(first: str, second: str) -> bool:
    """Whether one message can be of both subjects."""
    left, right = first.split("."), second.split(".")
    for one, other in zip(left, right):
        if ">" in (one, other):
            return True
        if "*" not in (one, other) and one != other:
            return False
    return len(left) == len(right)


def _refused(problem: str) -> auth.HiveError:
    return auth.HiveError(f"the listed NATS accounts cannot be used: {problem}")


def items(value: Any) -> list[Any] | None:
    """What a list read from a file or a record holds, None for anything else."""
    return cast("list[Any]", value) if isinstance(value, list) else None


def _listed(entry: Mapping[str, Any], field: str) -> tuple[str, ...]:
    found = items(entry.get(field) or [])
    if found is None or not all(isinstance(one, str) and SUBJECT.fullmatch(one) for one in found):
        raise _refused(f"{field} of {entry['name']} must be a list of subjects")
    subjects: tuple[str, ...] = tuple(found)
    for place, one in enumerate(subjects):
        for other in subjects[place + 1 :]:
            if _meet(one, other):
                raise _refused(f"{one} and {other} in {field} of {entry['name']} overlap")
    return subjects


def _account(entry: Any) -> Account:
    if not isinstance(entry, dict):
        raise _refused("each must be a mapping")
    held = cast("dict[str, Any]", entry)
    if unknown := sorted(held.keys() - {"name", "api", "members", "services", "streams"}):
        raise _refused(f"unknown fields {', '.join(unknown)}")
    name, api = held.get("name"), held.get("api")
    if not isinstance(name, str) or not NAME.fullmatch(name) or name in TAKEN:
        raise _refused(f"{name!r} is no name for one")
    if not isinstance(api, str) or not LOCAL_API.fullmatch(api):
        raise _refused(f"api of {name} must name subjects without a wildcard or a $")
    if not isinstance(held.get("members", False), bool):
        raise _refused(f"members of {name} must be true or false")
    return Account(name, api, _listed(held, "services"), _listed(held, "streams"), held.get("members", False))


def parse(value: Any) -> tuple[Account, ...]:
    """The accounts a users file or a signer record lists."""
    listed = items(value)
    if listed is None:
        raise _refused("they must be a list")
    found = tuple(map(_account, listed))
    if len({one.name for one in found}) != len(found):
        raise _refused("two have one name")
    if sum(one.members for one in found) > 1:
        raise _refused("more than one is for members")
    return found


def members(accounts: Iterable[Account] | None) -> Account | None:
    """The account the hub signs moved members into."""
    return next((one for one in accounts or () if one.members), None)


def _widest(subjects: Iterable[str]) -> list[str]:
    """Each subject once and none that another one covers, which the server would refuse beside it."""
    once = list(dict.fromkeys(subjects))
    return [one for one in once if not any(other != one and covers(other, one) for other in once)]


def exports(accounts: Sequence[Account]) -> list[dict[str, str]]:
    """What the swarm account offers its listed accounts."""
    services = _widest(subject for one in accounts for subject in one.services)
    streams = _widest(subject for one in accounts for subject in one.streams)
    return [
        *({"name": one, "subject": one, "type": "service", "response_type": "Stream"} for one in services),
        *({"name": one, "subject": one, "type": "stream"} for one in streams),
    ]


def moved_claims(claims: dict[str, Any], account: Account) -> dict[str, Any]:
    """A member's claims for a login of the account: the same rights under the account's names. It makes no consumer
    and no stream, so it reads the swarm's records by a direct get. It writes those records by their own name alone,
    which keeps the login of a member of several swarms within the server's line limit."""
    own = f"{KEYS}{record_names.BUCKET}."
    rules: dict[str, list[str]] = dict(claims["pub"])
    records = f"{API}STREAM.MSG.GET.KV_{record_names.BUCKET}"
    if "allow" in rules:
        direct = [f"{API}DIRECT.GET.KV_{record_names.BUCKET}"] if records in rules["allow"] else []
        rules["allow"] = [one for one in rules["allow"] if not one.startswith(LEFT_OUT)] + direct
    published = {
        rule: [here for one in listed for here in ([one] if one.startswith(own) else account.local(one))]
        for rule, listed in rules.items()
    }
    return {**claims, "pub": published, "tags": account.tags()}
