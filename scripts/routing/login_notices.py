"""What the stored claude ai logins of every machine tell by themselves."""

from scripts.swarm.store import RedisStore

BUCKET = "login-notices"


def check() -> None:
    """Tell of each login only a person signs in again and of a last login that runs out."""


def line(store: RedisStore, since: float | None, now: float) -> str:
    """The count line of the progress mail."""
    return ""
