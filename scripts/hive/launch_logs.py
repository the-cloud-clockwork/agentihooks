import argparse
import re
import subprocess
import sys
from collections.abc import Iterable, Iterator

from hooks.secrets import redact
from scripts.hive.orders import Orders
from scripts.storage.errors import StoreError
from scripts.swarm.store import connect

LOG_LIMIT = 1024 * 1024
PRIVATE_KEY = re.compile(r"-----BEGIN\s+((?:[A-Z0-9]+\s+)?)PRIVATE KEY-----")


def redacted_lines(lines: Iterable[str]) -> Iterator[str]:
    pending = ""
    for line in lines:
        pending += line
        if matches := list(PRIVATE_KEY.finditer(pending)):
            opened = matches[-1]
            if f"-----END {opened[1]}PRIVATE KEY-----" not in pending[opened.end() :]:
                continue
        yield redact(pending, mode="strict")
        pending = ""
    if pending:
        yield redact(pending, mode="strict")


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    split = arguments.index("--")
    parser = argparse.ArgumentParser()
    parser.add_argument("--slug", required=True)
    parser.add_argument("--execution", required=True)
    args = parser.parse_args(arguments[:split])
    store = connect()
    agent = store.execution_registry.get(args.slug, args.execution)
    receipt = Orders(store.redis).launch_receipt(agent.hive, args.slug, agent.execution_id, agent.generation)
    retained = ""

    def publish() -> None:
        try:
            store.redis.hset(receipt, "supervisor_log", retained)
        except StoreError as failed:
            print(f"supervisor log publication skipped ({type(failed).__name__})", file=sys.stderr, flush=True)

    publish()
    with subprocess.Popen(
        arguments[split + 1 :], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace"
    ) as process:
        for clean in redacted_lines(process.stdout):
            retained = (retained + clean)[-LOG_LIMIT:]
            print(clean, end="", flush=True)
            publish()
        return process.wait()


if __name__ == "__main__":
    sys.exit(main())
