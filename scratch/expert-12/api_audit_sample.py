import asyncio
import collections
import json
import os
import re
import sys

from nats.aio.msg import Msg

from scripts.events import nats as bus_nats
from scripts.events.config import BusConfig, store_environ

SUBJECTS = ("$JS.EVENT.ADVISORY.API", "$JS.EVENT.ADVISORY.>")


def shape(subject: str) -> str:
    parts = subject.split(".")
    return ".".join(parts[:5])


def about(request: str) -> str:
    try:
        body = json.loads(request)
    except ValueError:
        return ""
    last = str(body.get("last_by_subj") or "")
    parts = last.split(".")
    return ".".join(parts[:4]) if last else ("seq" if "seq" in body else "")


async def main(seconds: float) -> None:
    config = BusConfig.from_environ(store_environ(os.environ))
    client = await bus_nats._first_connect(config.url or bus_nats.DEFAULT_URL, config)
    rows: collections.Counter[tuple[str, str, str, str]] = collections.Counter()
    total = 0
    refused: list[str] = []

    async def failed(error: Exception) -> None:
        refused.append(re.sub(r"\s+", " ", str(error))[:160])

    client._error_cb = failed

    async def got(message: Msg) -> None:
        nonlocal total
        try:
            event = json.loads(message.data)
        except ValueError:
            return
        if "subject" not in event:
            return
        total += 1
        try:
            answer = json.loads(event.get("response") or "{}")
        except ValueError:
            answer = {}
        error = answer.get("error") or {}
        code = f"{error.get('err_code', '')} {error.get('description', '')}".strip() if error else "ok"
        who = event.get("client") or {}
        name = re.sub(r"[0-9a-f]{6,}|\d{3,}", "N", str(who.get("name") or who.get("user") or "")[:40])
        rows[(shape(event["subject"]), about(event.get("request") or ""), code[:40], name)] += 1

    for subject in SUBJECTS[:1]:
        await client.subscribe(subject, cb=got)
    await client.flush()
    await asyncio.sleep(seconds)
    await client.close()
    errors = sum(count for key, count in rows.items() if key[2] != "ok")
    print(f"seconds {seconds} requests {total} errors {errors} refused {refused[:2]}")
    for key, count in rows.most_common(25):
        print(f"{count:6} {key[2]:40} {key[0]:44} {key[1]:34} {key[3]}")


asyncio.run(main(float(sys.argv[1]) if len(sys.argv) > 1 else 10.0))
