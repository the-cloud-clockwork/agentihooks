import argparse
import json

from scripts.swarm import seat_classes

FORCED = "--agentihooks-forced"
CLASS_LOGIN = "--agentihooks-class-login"
SLAVES = ("slave@", "slave-")


def class_login(args: list[str]) -> tuple[str, list[str]]:
    """The class login a launch carries, empty when it carries none, and its other flags."""
    if CLASS_LOGIN not in args[:-1]:
        return "", args
    at = args.index(CLASS_LOGIN)
    return args[at + 1], [*args[:at], *args[at + 2 :]]


def check(profile: str, name: str, args: list[str], harness: str = "claude", login: str = "") -> list[str]:
    """The launch flags on the claude ai login for a profile or a class login that starts on a slot; any other launch
    keeps its own. A class login stays on the flags, so every later step of the launch reads it."""
    carried, rest = class_login(args)
    held, asked = seat_classes.profile_login(profile), login or carried
    if harness != "claude" or not seat_classes.slotted(held or asked) or not name or name.startswith(SLAVES):
        return args
    kept = []
    flags = iter(rest)
    for flag in flags:
        if flag == "--route":
            next(flags, None)
        elif flag != "--agentihooks-fallback-bare" and not flag.startswith("--route="):
            kept.append(flag)
    return ["--route", "claude-ai", *([] if held else [CLASS_LOGIN, asked]), *kept]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("args", nargs=argparse.REMAINDER)
    parsed = parser.parse_args(argv)
    flags = parsed.args[1:] if parsed.args[:1] == ["--"] else parsed.args
    print(json.dumps(check(parsed.profile, parsed.name, flags)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
