import os
import tomllib
from pathlib import Path

GUARDED = ("push", "merge")
LIMIT: int = 3
_ROOT = Path(__file__).parent
MODES = {"own", "baseline"}


def guarded(word: str) -> bool:
    return word in GUARDED


# ruleid: module-constant-assigned-twice
GUARDED = ("push",)
# ruleid: module-constant-assigned-twice
LIMIT: int = 4
# ruleid: module-constant-assigned-twice
_ROOT = Path(__file__).parent
# ruleid: module-constant-assigned-twice
MODES: set[str] = {"own"}

FIRST: str = "a"
# ruleid: module-constant-assigned-twice
FIRST = "b"

# ok: module-constant-assigned-twice
ONCE = 1
# ok: module-constant-assigned-twice
ONCE_MORE = ONCE

try:
    # ok: module-constant-assigned-twice
    PARSER = tomllib.loads
except AttributeError:
    # ok: module-constant-assigned-twice
    PARSER = None
else:
    # ok: module-constant-assigned-twice
    LOADED = True
finally:
    # ok: module-constant-assigned-twice
    LOADED = False

if os.name == "nt":
    # ok: module-constant-assigned-twice
    SHELL = "cmd"
elif os.name == "java":
    # ok: module-constant-assigned-twice
    SHELL = "jsh"
else:
    # ok: module-constant-assigned-twice
    SHELL = "bash"

if os.name == "nt":
    PAUSE = 1
    # ruleid: module-constant-assigned-twice
    PAUSE = 2

COLOUR = "auto"
if "NO_COLOR" in os.environ:
    # ok: module-constant-assigned-twice
    COLOUR = "never"

SETTINGS: dict[str, str] = {}
try:
    # ok: module-constant-assigned-twice
    SETTINGS = tomllib.loads("")
except ValueError:
    # ok: module-constant-assigned-twice
    SETTINGS = {"broken": "yes"}

try:
    PORT = int(os.environ["PORT"])
except KeyError:
    PORT = 0
# ok: module-constant-assigned-twice
PORT = 8080

HOST = "a"
if PORT:
    # ok: module-constant-assigned-twice
    HOST = "b"
# ruleid: module-constant-assigned-twice
HOST = "c"

LINES = None
with open(os.devnull) as handle:
    # ok: module-constant-assigned-twice
    LINES = handle.readlines()

NAMES = ["one"]
# ok: module-constant-assigned-twice
NAMES += ["two"]
# ok: module-constant-assigned-twice
NAMES = NAMES + ["three"]
# ok: module-constant-assigned-twice
NAMES = [*NAMES, "four"]
# ok: module-constant-assigned-twice
NAMES: list[str] = sorted(NAMES)

# ok: module-constant-assigned-twice
NAMES = [name for name in NAMES if name]
# ruleid: module-constant-assigned-twice
NAMES = ["five"]

DECLARED: int
# ok: module-constant-assigned-twice
DECLARED = 1

# ok: module-constant-assigned-twice
handler = "first"
# ok: module-constant-assigned-twice
handler = "second"


def local() -> int:
    # ok: module-constant-assigned-twice
    STEP = 1
    # ok: module-constant-assigned-twice
    STEP = 2
    # ok: module-constant-assigned-twice
    ONCE = 3
    return STEP + ONCE


def a_nested_block_is_still_local(flag: bool) -> int:
    if flag:
        STEP = 1
        # ok: module-constant-assigned-twice
        STEP = 2
        return STEP
    return 0


async def later() -> int:
    STEP = 1
    # ok: module-constant-assigned-twice
    STEP = 2
    return STEP


class Held:
    # ok: module-constant-assigned-twice
    ONCE = 2
    # ok: module-constant-assigned-twice
    KIND = "a"
    # ok: module-constant-assigned-twice
    KIND = "b"
