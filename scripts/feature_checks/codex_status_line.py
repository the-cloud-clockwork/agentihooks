"""Live check that the config the running Codex session started with holds the status line of the base settings."""

import argparse
import tomllib
from pathlib import Path
from typing import Any, cast

BASE = Path(__file__).resolve().parents[2] / "profiles" / "_base" / "config.base.toml"


def line(config: Path) -> Any:
    table = tomllib.loads(config.read_text()).get("tui")
    return cast(dict[str, Any], table).get("status_line") if isinstance(table, dict) else None


def holds(config: Path) -> bool:
    """Whether *config* holds the entries of the base settings in their order."""
    wanted = line(BASE)
    return bool(wanted) and config.is_file() and line(config) == wanted


def shown() -> bool:
    """Whether the config of this Codex session holds the list; CannotTell in a session of another harness."""
    from hooks.targets import codex_home, is_codex
    from scripts.swarm.lab_start_check import CannotTell

    if not is_codex():
        raise CannotTell("cannot tell, this session does not run in Codex")
    return holds(codex_home() / "config.toml")


def main(argv: list[str] | None = None) -> int:
    from hooks.targets import codex_home

    parser = argparse.ArgumentParser(
        prog="python -m scripts.feature_checks.codex_status_line",
        description="Print the status line of each Codex config and whether it is the one of the base settings.",
    )
    parser.add_argument("config", nargs="*", type=Path, help="A config.toml; the one of this Codex home when left out.")
    configs: list[Path] = parser.parse_args(argv).config or [codex_home() / "config.toml"]
    right = True
    for config in configs:
        good = holds(config)
        right = right and good
        found = ", ".join(map(str, line(config) or ["none"])) if config.is_file() else "no such file"
        print(f"{'right' if good else 'WRONG'} {config}: {found}")
    return int(not right)


if __name__ == "__main__":
    raise SystemExit(main())
