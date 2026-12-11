"""Hold the compiled master persona to its room under the Claude Code ceiling.

An agentihooks checkout compiles the persona of its master role in its own process, with a bundle and linked profiles
and the swarm brain overlay worn as in a managed launch, so the protected grader's copy can grade a head it never
imports. The check counts the characters, fails when fewer than the room remain or when the persona was compiled
without one of the profiles it was given, and writes only under the home it is given."""

import argparse
import json
import os
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

CEILING = 150_000
ROOM = 5_000
ROLE = "master"
RENDERER = "scripts.profiles.render"
BRAIN = "AGENTIHOOKS_SWARM_BRAIN"
BINDING = {"status": "refused", "reason": "persona room check"}
WORN = "swarm-brain"
OWNED = "AGENTIHOOKS_"
MARKER = "<!-- profile: {name} -->"
HELD = "the {role} persona compiles to {count} characters and keeps {room} of room under {ceiling}"
SHORT = (
    "The {role} persona compiles to {count} characters and keeps {room} of room under {ceiling}; it must keep "
    "{needed}. Move text out of the persona, to a skill or a file beside the role, before adding to it."
)
FAILED = "The {role} persona did not compile: {reason}"
BARE = "The {role} persona compiled without {names}, so its count is not the count of a master launch."


def link(pair: str) -> dict[str, str]:
    """The linked profile record of one NAME=PATH pair."""
    name, found, path = pair.partition("=")
    if not (name and found and path):
        raise argparse.ArgumentTypeError(f"a linked profile is NAME=PATH, not {pair}")
    return {"name": name, "path": str(Path(path).resolve())}


def environment(home: Path, bundle: Path, environ: Mapping[str, str]) -> dict[str, str]:
    """The compiler's environment: the caller's without any agentihooks variable, then the home, the bundle and a
    brain binding, which makes the compiler wear the swarm brain overlay."""
    kept = {name: value for name, value in environ.items() if not name.startswith(OWNED)}
    owned = {f"{OWNED}HOME": str(home), f"{OWNED}BUNDLE_PATH": str(bundle), BRAIN: json.dumps(BINDING)}
    return {**kept, **owned}


def compiled(agentihooks: Path, scratch: Path, environ: Mapping[str, str]) -> str:
    """The persona the checkout's own renderer prints for the master role; a ValueError carries its refusal."""
    command = [sys.executable, "-m", RENDERER, "persona", ROLE, "--scratch", str(scratch)]
    done = subprocess.run(
        command, cwd=agentihooks, env=dict(environ), capture_output=True, text=True, encoding="utf-8", check=False
    )
    if done.returncode:
        said = (done.stderr.strip() or done.stdout.strip()).splitlines()
        raise ValueError(said[-1] if said else f"the renderer exited {done.returncode}")
    return done.stdout


def verdict(text: str, names: list[str]) -> tuple[int, str]:
    """The exit status and the line for a compiled persona that should carry each named profile."""
    count = len(text)
    facts = {"role": ROLE, "count": count, "room": CEILING - count, "ceiling": CEILING}
    missing = [name for name in names if MARKER.format(name=name) not in text]
    if missing:
        return 1, "::error::" + BARE.format(role=ROLE, names=" and ".join(missing))
    if CEILING - count < ROOM:
        return 1, "::error::" + SHORT.format(**facts, needed=ROOM)
    return 0, HELD.format(**facts)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Hold the compiled master persona to its room under the ceiling.")
    parser.add_argument("--agentihooks", type=Path, required=True, help="The checkout whose master role is compiled")
    parser.add_argument("--bundle", type=Path, required=True, help="The bundle the persona compiles with")
    parser.add_argument("--linked", type=link, action="append", default=[], help="A linked profile, NAME=PATH")
    parser.add_argument("--home", type=Path, required=True, help="A new folder for the compiler's home")
    args = parser.parse_args(argv)
    home: Path = args.home.resolve()
    home.mkdir(parents=True)
    (home / "state.json").write_text(json.dumps({"linked_profiles": args.linked}))
    try:
        text = compiled(
            args.agentihooks.resolve(), home / "scratch", environment(home, args.bundle.resolve(), os.environ)
        )
    except ValueError as exc:
        print("::error::" + FAILED.format(role=ROLE, reason=exc))
        return 1
    status, line = verdict(text, [*(record["name"] for record in args.linked), WORN])
    print(line)
    return status


if __name__ == "__main__":
    raise SystemExit(main())
