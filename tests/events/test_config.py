from pathlib import Path

import pytest

from scripts.events import config
from scripts.events.config import BusConfig, QueuePolicy

pytestmark = pytest.mark.unit


def test_queue_policy_defaults():
    policy = QueuePolicy()
    assert (policy.max_deliver, policy.ack_wait_ms, policy.backoff_ms) == (5, 30_000, ())


def test_queue_policy_keeps_a_backoff_no_longer_than_its_deliveries():
    policy = QueuePolicy(max_deliver=3, ack_wait_ms=1, backoff_ms=(0, 1000, 5000))
    assert (policy.max_deliver, policy.ack_wait_ms, policy.backoff_ms) == (3, 1, (0, 1000, 5000))


@pytest.mark.parametrize("value", [0, -1, 1.5, True, "3"])
def test_queue_policy_refuses_a_max_deliver_not_a_positive_integer(value):
    with pytest.raises(ValueError, match=r"^queue max deliver must be a positive integer$"):
        QueuePolicy(max_deliver=value)


@pytest.mark.parametrize("value", [0, -1, 1.5, False])
def test_queue_policy_refuses_an_ack_wait_below_one(value):
    with pytest.raises(ValueError, match=r"^queue ack wait must be a positive integer$"):
        QueuePolicy(ack_wait_ms=value)


@pytest.mark.parametrize("backoff", [[0], (-1,), (1.5,), (True,), ("1",)])
def test_queue_policy_refuses_a_backoff_that_is_not_a_tuple_of_counts(backoff):
    with pytest.raises(ValueError, match=r"^queue backoff must be a tuple of non negative integers$"):
        QueuePolicy(backoff_ms=backoff)


def test_queue_policy_refuses_a_backoff_longer_than_its_deliveries():
    with pytest.raises(ValueError, match=r"^queue backoff has 3 steps for 2 deliveries$"):
        QueuePolicy(max_deliver=2, backoff_ms=(0, 0, 0))


def test_queue_policy_keeps_an_inactive_threshold_only_when_given():
    assert (QueuePolicy().inactive_ms, QueuePolicy(inactive_ms=1).inactive_ms) == (None, 1)


@pytest.mark.parametrize("value", [0, -1, 1.5, True, "1"])
def test_queue_policy_refuses_an_inactive_threshold_not_a_positive_integer(value):
    with pytest.raises(ValueError, match=r"^queue inactive threshold must be a positive integer$"):
        QueuePolicy(inactive_ms=value)


def test_bus_config_defaults():
    bus = BusConfig()
    assert (bus.backend, bus.url, bus.dedupe_window_ms, bus.queue) == ("memory", None, 120_000, QueuePolicy())


@pytest.mark.parametrize("backend", ["", None, 3])
def test_bus_config_refuses_a_backend_that_is_not_a_name(backend):
    with pytest.raises(ValueError, match=r"^bus backend must be non empty text$"):
        BusConfig(backend=backend)


@pytest.mark.parametrize("url", ["", 3])
def test_bus_config_refuses_a_url_that_is_not_text(url):
    with pytest.raises(ValueError, match=r"^bus url must be non empty text or None$"):
        BusConfig(url=url)


@pytest.mark.parametrize("value", [0, -1, True])
def test_bus_config_refuses_a_dedupe_window_below_one(value):
    with pytest.raises(ValueError, match=r"^bus dedupe window must be a positive integer$"):
        BusConfig(dedupe_window_ms=value)


def test_bus_config_refuses_a_queue_that_is_not_a_policy():
    with pytest.raises(ValueError, match=r"^bus queue must be a QueuePolicy$"):
        BusConfig(queue={})


def test_bus_config_reads_the_bus_setting():
    assert config.BACKEND_ENV == "AGENTIHOOKS_BUS"
    assert config.URL_ENV == "AGENTIHOOKS_BUS_URL"
    bus = BusConfig.from_environ({"AGENTIHOOKS_BUS": "nats", "AGENTIHOOKS_BUS_URL": "nats://hub:4222"})
    assert (bus.backend, bus.url) == ("nats", "nats://hub:4222")


@pytest.mark.parametrize("environ", [{}, {"AGENTIHOOKS_BUS": "", "AGENTIHOOKS_BUS_URL": ""}])
def test_bus_config_falls_back_to_the_default_backend_without_a_url(environ):
    bus = BusConfig.from_environ(environ)
    assert (bus.backend, bus.url, bus.credentials) == ("memory", None, None)


@pytest.mark.parametrize(("value", "provision"), [("1", False), ("0", True), ("", True), (None, True)])
def test_bus_config_binds_only_when_the_bind_setting_is_one(value, provision):
    assert config.BIND_ENV == "AGENTIHOOKS_BUS_BIND"
    environ = {} if value is None else {"AGENTIHOOKS_BUS_BIND": value}
    assert BusConfig.from_environ(environ).provision is provision


BAO = {"OPENBAO_URL": "https://bao.example", "OPENBAO_TOKEN": "t"}


def test_bus_credentials_are_read_from_the_file_the_setting_names(tmp_path):
    creds = tmp_path / "hive.creds"
    creds.write_text("creds text")
    bus = BusConfig.from_environ({"AGENTIHOOKS_BUS_CREDENTIALS": str(creds)})
    assert bus.credentials == "creds text"
    assert "creds text" not in repr(bus)


def test_bus_credentials_given_as_text_are_used_as_they_are():
    text = "-----BEGIN NATS USER JWT-----\neyJ\n------END NATS USER JWT------\n"
    assert config.INLINE_CREDENTIALS == "-----BEGIN NATS USER JWT-----"
    assert BusConfig.from_environ({"AGENTIHOOKS_BUS_CREDENTIALS": text}).credentials == text


def test_bus_credentials_that_only_mention_the_header_are_a_file_path(tmp_path):
    creds = tmp_path / "x-----BEGIN NATS USER JWT-----"
    creds.write_text("from file")
    assert BusConfig.from_environ({"AGENTIHOOKS_BUS_CREDENTIALS": str(creds)}).credentials == "from file"


def test_bus_credentials_are_read_from_the_openbao_record_the_setting_names(monkeypatch):
    from scripts import openbao_kv

    seen = []
    monkeypatch.setattr(
        openbao_kv, "read", lambda bao, path: (seen.append((bao.url, path)), ({"credentials": "role"}, 3))[1]
    )
    bus = BusConfig.from_environ({"AGENTIHOOKS_BUS_CREDENTIALS": "openbao:k8s/nats-hub", **BAO})
    assert (bus.credentials, seen) == ("role", [("https://bao.example", "k8s/nats-hub")])


def test_an_openbao_credentials_reference_needs_openbao_settings():
    with pytest.raises(ValueError, match="^AGENTIHOOKS_BUS_CREDENTIALS names an OpenBao record, so OPENBAO_URL"):
        BusConfig.from_environ({"AGENTIHOOKS_BUS_CREDENTIALS": "openbao:k8s/nats-hub"})


@pytest.mark.parametrize("record", [{}, {"credentials": ""}])
def test_an_openbao_record_without_credentials_is_refused(monkeypatch, record):
    from scripts import openbao_kv

    monkeypatch.setattr(openbao_kv, "read", lambda bao, path: (record, 1))
    with pytest.raises(ValueError, match="^the OpenBao record openbao:k8s/nats-hub holds no credentials$"):
        BusConfig.from_environ({"AGENTIHOOKS_BUS_CREDENTIALS": "openbao:k8s/nats-hub", **BAO})


@pytest.mark.feature("compose-bus-login-reference")
@pytest.mark.parametrize("address", ["nats://bus.example:4222", "nats://swarm:old@bus.example:4222"])
def test_a_password_the_reference_names_signs_in_through_the_address(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, address: str
) -> None:
    from scripts import openbao_kv

    monkeypatch.setattr(openbao_kv, "read", lambda bao, path: ({"credentials": "swarm:hidden-word\n"}, 1))
    login = tmp_path / "login"
    login.write_text("swarm:hidden-word\n")
    for reference in ("openbao:k8s/stack-bus", str(login)):
        environ = {"AGENTIHOOKS_BUS_URL": address, "AGENTIHOOKS_BUS_CREDENTIALS": reference, **BAO}
        bus = BusConfig.from_environ(environ)
        assert (bus.url, bus.credentials) == ("nats://swarm:hidden-word@bus.example:4222", None)
        assert "hidden-word" not in repr(bus)
        assert environ["AGENTIHOOKS_BUS_URL"] == address


@pytest.mark.feature("compose-bus-login-reference")
@pytest.mark.parametrize("login", ["swarm:hidden/word", "swarm:hidden@word", "swarm:", ":hidden", "swarm:hidden:word"])
def test_a_password_an_address_cannot_carry_is_refused_without_its_value(tmp_path: Path, login: str) -> None:
    named = tmp_path / "login"
    named.write_text(login)
    environ = {"AGENTIHOOKS_BUS_URL": "nats://bus.example:4222", "AGENTIHOOKS_BUS_CREDENTIALS": str(named)}
    with pytest.raises(
        ValueError, match="^the login AGENTIHOOKS_BUS_CREDENTIALS names must be user:password"
    ) as refused:
        BusConfig.from_environ(environ)
    assert "hidden" not in str(refused.value)


@pytest.mark.feature("compose-bus-login-reference")
def test_a_password_without_an_address_is_refused(tmp_path: Path) -> None:
    named = tmp_path / "login"
    named.write_text("swarm:hidden-word")
    with pytest.raises(ValueError, match="so AGENTIHOOKS_BUS_URL must be set$"):
        BusConfig.from_environ({"AGENTIHOOKS_BUS_CREDENTIALS": str(named)})


@pytest.mark.feature("compose-bus-login-reference")
@pytest.mark.parametrize("typed", ["swarm:hidden-word", "swarm:hidden/word", "hidden" * 60])
def test_a_password_typed_in_place_of_a_reference_is_never_repeated(typed: str) -> None:
    environ = {"AGENTIHOOKS_BUS_URL": "nats://bus.example:4222", "AGENTIHOOKS_BUS_CREDENTIALS": typed}
    with pytest.raises(OSError, match="AGENTIHOOKS_BUS_CREDENTIALS names no file that can be read") as refused:
        BusConfig.from_environ(environ)
    assert "hidden" not in f"{refused.value!r} {refused.value}"
    assert refused.value.__suppress_context__
