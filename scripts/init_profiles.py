from argparse import ArgumentParser, Namespace
from collections.abc import Mapping
from typing import Any, cast


def add_arguments(parser: ArgumentParser) -> None:
    parser.add_argument("--profile", dest="init_profile", default=None, help="Profile to use (headless mode)")
    parser.add_argument(
        "--exact-profile",
        action="store_true",
        help="Do not retain previously chained linked profiles (requires --profile)",
    )


def validate(args: Namespace) -> Namespace:
    if args.exact_profile and not args.init_profile:
        raise SystemExit("--exact-profile requires --profile")
    return args


def select(args: Namespace, profile_name: str, previous_record: Mapping[str, Any], state: Mapping[str, Any]) -> str:
    if getattr(args, "exact_profile", False):
        return profile_name
    chain = [p.strip() for p in profile_name.split(",") if p.strip()]
    entries = cast(list[dict[str, Any]], state.get("linked_profiles", []))
    linked = {e.get("name") for e in entries if isinstance(e, dict)}
    for name in (p.strip() for p in previous_record.get("profile", "").split(",")):
        if name in linked and name not in chain:
            chain.append(name)
    return ",".join(chain)
