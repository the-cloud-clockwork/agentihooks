"""Hold the compiled master persona to its room under the Claude Code ceiling.

An agentihooks checkout compiles the persona of its master role in its own process, with a bundle and linked profiles
and the swarm brain overlay worn as in a managed launch, so the protected grader's copy can grade a head it never
imports. The check counts the characters, fails when fewer than the room remain or when the persona was compiled
without one of the profiles it was given, and writes only under the home it is given."""

from collections.abc import Mapping
from pathlib import Path

CEILING = 150_000
ROOM = 5_000
ROLE = "master"
RENDERER = "scripts.profiles.render"
BRAIN = "AGENTIHOOKS_SWARM_BRAIN"
BINDING = {"status": "refused", "reason": "persona room check"}
WORN = "swarm-brain"


def link(pair: str) -> dict[str, str]:
    """The linked profile record of one NAME=PATH pair."""
    raise NotImplementedError


def environment(home: Path, bundle: Path, environ: Mapping[str, str]) -> dict[str, str]:
    """The compiler's environment: the caller's without any agentihooks variable, then the home, the bundle and a
    brain binding, which makes the compiler wear the swarm brain overlay."""
    raise NotImplementedError


def compiled(agentihooks: Path, scratch: Path, environ: Mapping[str, str]) -> str:
    """The persona the checkout's own renderer prints for the master role; a ValueError carries its refusal."""
    raise NotImplementedError


def verdict(text: str, names: list[str]) -> tuple[int, str]:
    """The exit status and the line for a compiled persona that should carry each named profile."""
    raise NotImplementedError


def main(argv: list[str] | None = None) -> int:
    raise NotImplementedError


if __name__ == "__main__":
    raise SystemExit(main())
