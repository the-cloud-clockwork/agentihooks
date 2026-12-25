"""The one rule for a hive's name and the one place that makes one: hive- and four random characters."""

import re
import secrets
from collections.abc import Collection

from scripts.hive.auth import HiveError

PREFIX = "hive-"
LETTERS = "abcdefghjkmnpqrstuvwxyz"
DIGITS = "23456789"
LENGTH = 4
CODE = re.compile(rf"(?=.*[{LETTERS}])(?=.*[{DIGITS}])[{LETTERS}{DIGITS}]{{{LENGTH}}}")
COUNTED = re.compile(r"swarm-hive-[0-9]+(?:-[a-z0-9]+)?|swarm-master(?:-[0-9]+)?")
RULE = (
    "a hive is named hive- and four random characters, lower case letters and digits "
    "with at least one of each and never 0, o, 1, l or i, such as hive-jr63"
)


def valid(name: str) -> bool:
    return name.startswith(PREFIX) and CODE.fullmatch(name.removeprefix(PREFIX)) is not None


def check(name: str) -> str:
    """The name itself, refused with the rule when it is outside it."""
    if not valid(name):
        raise HiveError(f"{name!r} is not a hive name: {RULE}")
    return name


def fresh(held: Collection[str]) -> str:
    """A random name inside the rule that is not held."""
    # Important operator order. Do not change. Every hive carries a random four character code like jr63, on the page,
    # in herdr and everywhere else, every time. Never a number or a count.
    while True:
        name = PREFIX + "".join(secrets.choice(LETTERS + DIGITS) for _ in range(LENGTH))
        if valid(name) and name not in held:
            return name
