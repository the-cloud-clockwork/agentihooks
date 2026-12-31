import argparse
import os
import sys

SESSION_VARIABLES = ("CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID", "CODEX_SESSION_ID", "CODEX_THREAD_ID")


def main(argv: list[str] | None = None) -> int:
    from hooks.context import compaction_gate

    parser = argparse.ArgumentParser(
        prog="agentihooks compaction", description="Read the compaction handoff of this session."
    )
    steps = parser.add_subparsers(dest="step", required=True)
    told = steps.add_parser(
        "brief",
        help="Print the compaction handoff of this session: its Markdown, the orders typed, the state the hooks "
        "keep and the instruction files the harness did not load again. Opens the gate a compaction closed.",
    )
    told.add_argument("--session", default="", help="The session id, when the harness sets none in the environment.")
    args = parser.parse_args(argv)
    session = args.session or next((os.environ[name] for name in SESSION_VARIABLES if os.environ.get(name)), "")
    text = compaction_gate.brief(session, os.getcwd(), os.environ) if session else None
    if text is None:
        print("agentihooks compaction: no session id, so no compaction handoff to print", file=sys.stderr)
        return 1
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
