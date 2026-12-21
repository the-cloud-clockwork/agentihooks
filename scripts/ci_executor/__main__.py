import os
import re
import sys
from collections.abc import Mapping
from pathlib import Path

from . import CheckoutStep, Revision, recipe
from .carriers import minutes


def select(name: str, environ: Mapping[str, str]) -> str:
    selected = recipe(name)
    needs_base = any(isinstance(step, CheckoutStep) and step.revision == Revision.BASE for step in selected.steps)
    base = environ.get("BASE", "") if needs_base else ""
    if needs_base and not re.fullmatch(r"[0-9a-f]{40}", base):
        raise ValueError("The selected recipe needs an explicit base commit")
    carried = f"minutes={minutes(environ.get('COMMAND', ''))}\n" if selected.budget.caller else ""
    return f"recipe={selected.name}\nbase={base}\n{carried}"


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        raise ValueError("Select exactly one protected recipe")
    output = select(args[0], os.environ)
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as stream:
        stream.write(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
