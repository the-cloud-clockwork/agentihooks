"""Say whether the hub hears this hive's master grant requests; the empty request is refused before any lookup or mint."""

import os
from dataclasses import replace
from typing import Any

from scripts.events import factory, nkey
from scripts.events.config import BusConfig
from scripts.events.nats import publishes
from scripts.events.subjects import grant_request
from scripts.swarm.commands import hive_id

ACCOUNTS = {
    "ACCAUGYJF2HYYA47GBUBCX6NDVK2QBMQOOL7EBK2FIHPL2QJ2WUJ5OPJ": "SWARM",
    "ADEVG5GFC26MR2JTRVCUUPJ7X2HXRYPKFCZ4JIVGNJSN63BANYPQP63E": "MEMBERS",
}


def main() -> None:
    config = replace(BusConfig.from_environ(os.environ), provision=False, connect_s=10)
    subject = grant_request(os.environ["AGENTIHOOKS_SWARM"], hive_id())
    if config.credentials is None:
        raise SystemExit("this hive has no bus login")
    claims = nkey.claims(nkey.parse_creds(config.credentials)[0])
    signer = claims["nats"].get("issuer_account") or claims["iss"]
    print("account:", ACCOUNTS.get(signer, "neither SWARM nor MEMBERS"))
    print("subject:", subject)
    print("login may send it:", "allowed" if publishes(config.credentials, subject) else "refused")
    bus: Any = factory.open_bus(config)
    try:
        bus.request(subject, b"{}", 5000)
        print("hub: answered")
    except TimeoutError as error:
        print("hub: no responders" if "no responders" in str(error) else "hub: no answer in 5 seconds")
    finally:
        bus.close()


if __name__ == "__main__":
    main()
