"""The authorization page of a claude ai login, clicked by one short agent session in the browser of the account."""

import argparse
import os
import sys
from collections.abc import Mapping

from scripts.master_login_chain import BUDGET


def authorize(link: str, account: str, environ: Mapping[str, str], timeout: float = BUDGET.browser) -> str:
    return ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m scripts.master_login_browser")
    parser.add_argument("account")
    outcome = authorize(sys.stdin.readline().strip(), parser.parse_args(argv).account, os.environ)
    print(outcome)
    return int(outcome != "success")


if __name__ == "__main__":
    raise SystemExit(main())
