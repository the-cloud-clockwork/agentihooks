import argparse
import json
import os
import sys
from dataclasses import asdict
from importlib import import_module
from typing import Any

from scripts.instruction_register.engine import Register
from scripts.instruction_register.gateway import ChatJudge, GatewayEmbedder, GatewayReranker, settings
from scripts.instruction_register.model import Outcome
from scripts.instruction_register.ports import Source
from scripts.instruction_register.redis_store import RedisVectorStore

SOURCE_ERROR = "source must be a module:factory providing entries and remove"


class SourceError(ValueError):
    pass


def source(spec: str) -> Source:
    try:
        module, factory = spec.split(":")
        result: object = getattr(import_module(module), factory)()
        if not isinstance(result, Source):
            raise TypeError
        return result
    except Exception:
        raise SourceError(SOURCE_ERROR) from None


def build(given: Source) -> Register:
    redis: Any = import_module("redis")
    client = redis.Redis.from_url(os.environ["REDIS_URL"], decode_responses=True)
    return Register(
        GatewayEmbedder(),
        GatewayReranker(),
        ChatJudge(),
        RedisVectorStore(client),
        given,
        relevance_floor=settings().relevance_floor,
    )


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="agentihooks instructions")
    commands = root.add_subparsers(dest="command", required=True)
    for command in ("register", "search", "reindex"):
        item = commands.add_parser(command)
        item.add_argument("--namespace", required=True)
        item.add_argument("--source", required=True)
        if command != "reindex":
            item.add_argument("--text", required=True)
        if command == "register":
            item.add_argument("--ref", required=True)
        if command == "search":
            item.add_argument("--limit", type=int, default=10)
    return root


def output(outcome: Outcome) -> dict[str, object]:
    data = asdict(outcome)
    if outcome.reason:
        stage = outcome.reason.partition(" ")[0].removesuffix(":")
        if stage not in ("embed", "checkpoint", "selection", "source", "vector", "store"):
            stage = "operation"
        data["reason"] = f"{stage} failed"
    return data


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        engine = build(source(args.source))
        if args.command == "register":
            outcome = engine.register(args.namespace, args.text, args.ref)
            print(json.dumps(output(outcome)))
            return int(not outcome.stored or bool(outcome.pending) or bool(outcome.reason))
        if args.command == "search":
            print(json.dumps([asdict(item) for item in engine.search(args.namespace, args.text, args.limit)]))
            return 0
        outcomes = engine.reindex(args.namespace)
        print(json.dumps([output(outcome) for outcome in outcomes]))
        return int(any(not item.stored or item.pending or item.reason for item in outcomes))
    except SourceError:
        print(f"instructions: {SOURCE_ERROR}", file=sys.stderr)
    except Exception:
        print("instructions: operation failed", file=sys.stderr)
    return 1
