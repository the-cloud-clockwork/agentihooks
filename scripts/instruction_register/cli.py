import argparse
import json
import os
import sys
from dataclasses import asdict
from importlib import import_module
from typing import Any

from scripts.instruction_register.engine import FailFastEmbedder, Register
from scripts.instruction_register.gateway import ChatJudge, GatewayEmbedder, GatewayReranker, settings
from scripts.instruction_register.model import Outcome
from scripts.instruction_register.ports import Source
from scripts.instruction_register.redis_store import RedisVectorStore

SOURCE_ERROR = "source must be a module:factory providing entries and remove"


class SourceError(ValueError):
    pass


class SetupError(ValueError):
    pass


def source(spec: str) -> Source:
    module, separator, factory = spec.partition(":")
    if not (module and separator and factory) or ":" in factory:
        raise SourceError(SOURCE_ERROR)
    try:
        loaded = import_module(module)
    except Exception:
        raise SourceError(f"source module {module} cannot be imported by the agentihooks interpreter") from None
    try:
        result: object = getattr(loaded, factory)()
        if not isinstance(result, Source):
            raise TypeError
        return result
    except Exception:
        raise SourceError(SOURCE_ERROR) from None


def build(given: Source) -> Register:
    url = os.environ.get("REDIS_URL")
    if not url:
        raise SetupError("REDIS_URL is not set")
    timeout = float(os.environ.get("REDIS_SOCKET_TIMEOUT", "5.0"))
    redis: Any = import_module("redis")
    client = redis.Redis.from_url(url, decode_responses=True, socket_timeout=timeout, socket_connect_timeout=timeout)
    embedder = FailFastEmbedder(GatewayEmbedder())
    config = settings()
    return Register(
        embedder,
        GatewayReranker(),
        ChatJudge(),
        RedisVectorStore(client),
        given,
        relevance_floor=config.relevance_floor,
        similarity_floor=config.similarity_floor,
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


def safe_reason(reason: str, failed_stages: tuple[str, ...] = ()) -> str:
    if failed_stages:
        known = [
            stage
            for stage in failed_stages
            if stage in ("embed", "checkpoint", "selection", "source", "vector", "store")
        ]
        return "; ".join(f"{stage} failed" for stage in known) or "operation failed"
    if reason in ("", "instruction gateway is not configured", "configuration failed"):
        return reason
    return "operation failed"


def output(outcome: Outcome) -> dict[str, object]:
    data = asdict(outcome)
    data.pop("failed_stages")
    data["reason"] = safe_reason(outcome.reason, outcome.failed_stages)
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
    except (SourceError, SetupError) as error:
        print(f"instructions: {error}", file=sys.stderr)
    except Exception:
        print("instructions: operation failed", file=sys.stderr)
    return 1
