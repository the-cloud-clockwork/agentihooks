import argparse
import json

FORCED = "--agentihooks-forced"
SLAVES = ("slave@", "slave-")


def check(profile: str, name: str, args: list[str], harness: str = "claude") -> list[str]:
    if harness != "claude" or profile != "master" or not name or name.startswith(SLAVES):
        return args
    kept = []
    flags = iter(args)
    for flag in flags:
        if flag == "--route":
            next(flags, None)
        elif flag != "--agentihooks-fallback-bare" and not flag.startswith("--route="):
            kept.append(flag)
    return ["--route", "claude-ai", *kept]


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
