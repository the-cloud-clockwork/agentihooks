"""Refuse a push that deletes a skill a linked local profile still lists and nothing else in its chain ships."""

import argparse
import os
from collections.abc import Callable, Collection, Iterator
from pathlib import Path
from typing import Any, cast

from hooks.context import profile_chain
from scripts.profiles import doctrine, sidecar
from scripts.profiles.doctrine_check import Slot


def _shipped(roots: list[Path], dirs: list[tuple[str, Path]]) -> set[str]:
    layers = [*(profile_chain.layer_root(root) for root in roots), *(path for _, path in dirs)]
    folders = [sidecar.PACKAGE / "skills", *(layer / ".claude" / "skills" for layer in layers)]
    return {manifest.parent.name for folder in folders for manifest in folder.glob("*/SKILL.md")}


def refusals(deleted: Collection[str]) -> Iterator[str]:
    """One line per linked profile and deleted skill its own front door list still names."""
    state = cast(Callable[[], dict[str, Any]], profile_chain.read_state)()
    bundle = cast(Slot, profile_chain.bundle_path)(state, os.environ)
    shared = cast(Slot, profile_chain.shared_bundle_path)(state, os.environ)
    user = cast(Slot, profile_chain.user_bundle_path)(state, os.environ)
    roots = [root for root in (bundle, shared, user) if root is not None]
    linked = cast(Callable[[dict[str, Any]], dict[str, Path]], profile_chain.linked_profiles)(state)
    held = {(path.name, path) for root in roots for path in (root / profile_chain.BUNDLE_PROFILES).glob("*/")}
    for name, path in sorted(held | set(linked.items())):
        own = doctrine.declared([(name, path)])
        listed = [skill for skill in own.skills if skill in deleted] if own else []
        if not listed:
            continue
        shipped = _shipped(roots, profile_chain.rendered_dirs(bundle, name, linked, user, shared))
        for skill, near in doctrine.absent(listed, shipped).items():
            yield (
                f"{path / 'profile.yml'} still lists the skill {skill}, which this push deletes; nearest: {near}; "
                "take it out of that profile first"
            )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("skills", nargs="+")
    deleted = parser.parse_args(argv).skills
    found = list(refusals(deleted))
    for line in found:
        print(f"::error::{line}")
    print(f"deleted skills: {len(found)} linked profiles still list one of {', '.join(deleted)}")
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())
