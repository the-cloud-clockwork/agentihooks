from typing import Any

import pytest

from scripts.storage.errors import StoreGone
from scripts.swarm_v2.herdr import publications
from scripts.swarm_v2.herdr.endpoints import Scope
from scripts.swarm_v2.herdr.publications import TransportRefused
from scripts.swarm_v2.kubernetes.terminal import HostKeys
from tests.store_double import StoreDouble

pytestmark = pytest.mark.unit

HOST = "swarm.homeofanton.com"
SECRET = "fixture" + "-password"
URL = "rediss://hive-a:" + SECRET + "@" + HOST + ":6379/0"
HOST_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFixtureHostKey"


def test_connect_opens_the_swarms_store(monkeypatch: pytest.MonkeyPatch) -> None:
    double = StoreDouble()
    monkeypatch.setattr("scripts.swarm.store.redis_client", lambda environ: double)

    store = publications.connect({})

    assert store.redis is double


def test_connect_names_a_refused_connection_without_its_credential(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(environ: dict[str, str]) -> Any:
        raise StoreGone("the swarm's keys are not open in NATS records, whose gate says held")

    monkeypatch.setattr("scripts.swarm.store.redis_client", refused)
    environ = {"AGENTIHOOKS_HIVE_REDIS_URL": URL}

    with pytest.raises(TransportRefused) as refused_error:
        publications.connect(environ)

    message = str(refused_error.value)
    assert message == (
        "the swarm's store refused the connection: the swarm's keys are not open in NATS records, whose gate says held"
    )
    assert SECRET not in message


def test_host_keys_connects_and_wraps_the_store(monkeypatch: pytest.MonkeyPatch) -> None:
    double = StoreDouble()
    monkeypatch.setattr("scripts.swarm.store.redis_client", lambda environ: double)

    HostKeys(publications.RedisStore(double)).record(Scope("controller", "rig", "exe-1", 4), HOST_KEY)

    keys = publications.host_keys({})
    launched = keys.launched("rig", "exe-1")
    assert (launched.generation, launched.host_public) == (4, HOST_KEY)
