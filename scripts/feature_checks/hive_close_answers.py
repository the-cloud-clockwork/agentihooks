"""Live check that the login of a hive's worker keeps the answers of a close proof and the repair of a red round in the
swarm store, reads them at the next try, and may write no record beside them, asked of the installed judges and the
installed grant with the store held in memory."""

from typing import Any
from unittest.mock import patch

MEMBER = "probe"
SLUG = "probe"


class Login:
    """A store that takes the writes a worker's bus login may send and refuses every other one."""

    def __init__(self) -> None:
        from scripts.hive import nats_grant

        self.allow = nats_grant.swarm_record_publish(MEMBER)
        self.rows: dict[str, str] = {}

    def may_write(self, key: str) -> bool:
        from scripts.events import record_names
        from scripts.events.memory import subject_matches

        return all(any(subject_matches(held, asked) for held in self.allow) for asked in _subjects(record_names, key))

    def get(self, key: str) -> str | None:
        return self.rows.get(key)

    def set(self, key: str, value: str, ex: int | None = None) -> bool:
        from scripts.storage.errors import NotPermitted

        if not self.may_write(key):
            raise NotPermitted(f"permissions violation for publish to {key}")
        self.rows[key] = value
        return True


def _subjects(names: Any, key: str) -> tuple[str, str]:
    """Where the head and a part of the record of a key are written."""
    record = ".".join(names.token(part) for part in key.split(":"))
    root = f"$KV.{names.BUCKET}."
    return f"{root}{names.HEADS}.{record}", f"{root}{names.PARTS}.{record}.0a1b2c.f"


def beside() -> tuple[str, ...]:
    """Records a worker may not write, next to the ones it keeps: the settings of swarms, those of a swarm named like a
    kept answer included, and what the watch of red rounds holds."""
    from scripts.swarm import dev_push_watch, store

    slugs = (SLUG, "landing-kept", "ci-only-sources")
    watched = ("checked", "done", "open", "tries:1", "read:1", "errors:1", "started:1", "dropped:1")
    return (
        *(f"{store.PREFIX}:{slug}:config" for slug in slugs),
        *(f"{store.PREFIX}:{slug}:claim-journal:t1" for slug in slugs),
        *(dev_push_watch.key(SLUG, part) for part in watched),
        f"{store.PREFIX}:slugs",
    )


def holds() -> bool:
    """Whether a second try reads every answer the first one kept and asks GitHub nothing."""
    from scripts.swarm import ci_only_sources, dev_push_watch, store, tests_only_proof

    login, asked = Login(), list[str]()

    def landing() -> list[str]:
        asked.append("landing")
        return ["proof"]

    def judged(*_: object) -> ci_only_sources.Held:
        asked.append("workflow")
        return ci_only_sources.Held("scripts/probe.py", "probe")

    def unread(path: str) -> Any:
        raise AssertionError(path)

    with (
        patch.object(store, "shared_client", return_value=login),
        patch.object(ci_only_sources, "_judged", judged),
    ):
        tries = [
            (
                tests_only_proof.remembered("jobs", ("o/r", 1), landing),
                ci_only_sources.place("o/r", "a" * 40, {"scripts/probe.py"}, unread),
            )
            for _ in range(2)
        ]
    kept = tries[0] == tries[1] and asked == ["landing", "workflow"]
    return kept and login.may_write(dev_push_watch.key(SLUG, "repair:1")) and not any(map(login.may_write, beside()))
