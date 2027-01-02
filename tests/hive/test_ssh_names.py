import json
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from scripts.hive import auth, machine, registry
from scripts.swarm_v2.herdr import hive_entries, hive_lifecycle

if TYPE_CHECKING:
    from tests.store_double import StoreDouble

pytestmark = pytest.mark.unit

LABEL = "hive-ab23"
BARE = "ssh://robot@203.0.113.9"
NAMED = "ssh://robot@lab-box"
NOW = 2_000_000
SETTINGS = """
Host lab-box
  HostName 203.0.113.9
  User robot
  IdentityFile ~/.ssh/lab

Host *
  ServerAliveInterval 30
"""


class Herdr:
    """The saved machines of a herdr client and the logins that answer."""

    def __init__(self, *targets: tuple[str, str], answering: set[str] | None = None, refused: str = "") -> None:
        self.saved: list[dict[str, Any]] = [
            {"id": f"m{index}", "label": label, "target": target, "session": "default", "enabled": True}
            for index, (label, target) in enumerate(targets)
        ]
        self.answering = {NAMED} if answering is None else answering
        self.refused = refused
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        if argv == list(machine.LIST):
            return subprocess.CompletedProcess(argv, 0, json.dumps(self.saved), "")
        self.calls.append(argv)
        code = 0
        if argv[0] == "ssh" and "herdr status server" in argv:
            code = 0 if argv[-2] in self.answering else 255
        elif argv[:3] == ["herdr", "machine", "remove"]:
            self.saved = [entry for entry in self.saved if entry["id"] != argv[3]]
        elif argv[:3] == ["herdr", "machine", "add"]:
            code = 1 if argv[-1] == self.refused else 0
            if not code:
                fresh = {"id": f"n{len(self.calls)}", "label": argv[4], "target": argv[-1], "session": argv[6]}
                self.saved.append({**fresh, "enabled": True})
        return subprocess.CompletedProcess(argv, code, "", "refused" if code else "")

    def targets(self) -> dict[str, str]:
        return {entry["label"]: entry["target"] for entry in self.saved}

    def changes(self) -> list[list[str]]:
        return [argv for argv in self.calls if argv[:2] == ["herdr", "machine"]]


@pytest.fixture
def admin() -> "StoreDouble":
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    registry.update(redis, "root", ["ui=yes"])
    registry.update(redis, "lab", [f"name={LABEL}"])
    registry.beat(redis, "lab", {"heartbeat_at": NOW})
    return redis


@pytest.fixture
def config() -> Path:
    path = Path.home() / ".ssh" / "config"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(SETTINGS)
    return path


def _save(admin: "StoreDouble", target: str) -> str:
    herdr = Herdr()
    machine.save(admin, "root", target, LABEL, herdr)
    return herdr.targets()[LABEL]


def _reconcile(
    admin: "StoreDouble",
    config: Path,
    herdr: Herdr,
    saved: dict[str, hive_lifecycle.SavedMachine] | None = None,
    now_ms: int = NOW,
) -> list[str]:
    held = {} if saved is None else saved
    memory = hive_entries.Memory(config.parent)
    return hive_lifecycle.reconcile(admin, config.with_name("known_hosts"), herdr, now_ms, {}, held, memory)


@pytest.mark.feature("hive-machine-named-login")
@pytest.mark.parametrize(
    ("target", "kept"),
    [
        (BARE, NAMED),
        (f"{BARE}:22", "ssh://robot@lab-box:22"),
        ("robot@203.0.113.9", "robot@lab-box"),
        (f"{BARE}:2222", f"{BARE}:2222"),
        ("ssh://other@203.0.113.9", "ssh://other@203.0.113.9"),
        ("ssh://203.0.113.9", "ssh://203.0.113.9"),
        ("ssh://robot@203.0.113.10", "ssh://robot@203.0.113.10"),
        (NAMED, NAMED),
    ],
)
def test_a_machine_with_a_named_host_is_saved_under_the_name(
    admin: "StoreDouble", config: Path, target: str, kept: str
) -> None:
    assert _save(admin, target) == kept


@pytest.mark.feature("hive-machine-named-login")
@pytest.mark.parametrize(
    "settings",
    [
        "Host plain\n  HostName 203.0.113.9\n" + SETTINGS,
        "Host other-port\n  HostName 203.0.113.9\n  Port 2222\n  IdentityFile ~/.ssh/a\n" + SETTINGS,
        "Host other-user\n  HostName 203.0.113.9\n  User someone\n  IdentityFile ~/.ssh/a\n" + SETTINGS,
        'host=lab-box # the lab\n  hostname = "203.0.113.9"\n  IDENTITYFILE ~/.ssh/lab\n',
        "Host lab-* !lab-old\n  User robot\n  IdentityFile ~/.ssh/lab\nHost lab-old lab-box\n  HostName 203.0.113.9\n",
        "Match host lab-box\n  Port 2222\n" + SETTINGS,
        'Host broken\n  HostName "203.0.113.9\n' + SETTINGS,
    ],
)
def test_the_name_that_gives_the_login_its_key_is_chosen(admin: "StoreDouble", config: Path, settings: str) -> None:
    config.write_text(settings)

    assert _save(admin, BARE) == NAMED


@pytest.mark.feature("hive-machine-named-login")
def test_names_of_included_settings_are_read_and_end_with_their_file(admin: "StoreDouble", config: Path) -> None:
    config.write_text("Include extra/*.conf config\nHost lab-box\n  HostName 203.0.113.9\n")
    extra = config.parent / "extra"
    extra.mkdir()
    (extra / "a.conf").write_text("Host lab-box\n  IdentityFile ~/.ssh/lab\nHost elsewhere\n  Port 2222\n")

    assert _save(admin, BARE) == NAMED


@pytest.mark.feature("hive-machine-named-login")
@pytest.mark.parametrize(
    "settings", [None, "", "Host lab-*\n  HostName 203.0.113.9\n", "Host Lab-Box\n  HostName 203.0.113.9\n"]
)
def test_an_address_without_a_named_host_is_saved_as_it_is(
    admin: "StoreDouble", config: Path, settings: str | None
) -> None:
    if settings is None:
        config.unlink()
    else:
        config.write_text(settings)

    assert _save(admin, BARE) == BARE


@pytest.mark.feature("hive-machine-named-login")
@pytest.mark.parametrize(("held", "added"), [(NAMED, BARE), (BARE, NAMED)])
def test_a_second_hive_on_a_named_machine_is_refused(admin: "StoreDouble", config: Path, held: str, added: str) -> None:
    herdr = Herdr(("hive-cd45", held))

    with pytest.raises(auth.HiveError) as refused:
        machine.add(admin, "root", added, LABEL, machine.Delivery("https://hive.example"), herdr)

    assert str(refused.value).startswith("203.0.113.9 already runs hive hive-cd45; one machine runs one hive")
    assert herdr.calls == []


@pytest.mark.feature("hive-machine-named-login")
def test_a_named_entry_of_the_machine_is_not_saved_twice(admin: "StoreDouble", config: Path) -> None:
    herdr = Herdr(("hive-cd45", NAMED))

    machine.save(admin, "root", BARE, LABEL, herdr)

    assert herdr.calls == []


@pytest.mark.feature("hive-machine-named-login")
def test_removing_a_named_entry_removes_the_host_key_of_its_address(config: Path) -> None:
    known = config.with_name("known_hosts")
    known.write_text("203.0.113.9 ssh-ed25519 fixture\n")
    herdr = Herdr((LABEL, NAMED))

    lines = machine.forget(LABEL, known, herdr, False)

    assert herdr.calls[0] == ["ssh-keygen", "-R", "203.0.113.9", "-f", str(known)]
    assert lines[-1] == "removed the host key of 203.0.113.9"


@pytest.mark.feature("hive-machine-named-login")
def test_an_entry_that_holds_the_address_is_renewed_once(admin: "StoreDouble", config: Path) -> None:
    config.with_name("known_hosts").write_text("203.0.113.9 ssh-ed25519 fixture\n")
    herdr = Herdr((LABEL, BARE), ("devbox", "ssh://robot@203.0.113.9"))
    saved: dict[str, hive_lifecycle.SavedMachine] = {}

    first = _reconcile(admin, config, herdr, saved)

    assert first == [f"renewed herdr machine {LABEL} as {NAMED}"]
    assert herdr.targets() == {LABEL: NAMED, "devbox": "ssh://robot@203.0.113.9"}
    assert [
        "ssh",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        NAMED,
        "herdr status server",
    ] in herdr.calls
    changes = herdr.changes()
    assert _reconcile(admin, config, herdr, saved) == []
    assert herdr.changes() == changes
    assert saved[LABEL] == hive_lifecycle.SavedMachine(NAMED, ("203.0.113.9 ssh-ed25519 fixture",), None)


@pytest.mark.feature("hive-machine-named-login")
def test_a_disabled_entry_of_a_live_hive_is_renewed(admin: "StoreDouble", config: Path) -> None:
    herdr = Herdr((LABEL, BARE))
    herdr.saved[0]["enabled"] = False

    _reconcile(admin, config, herdr)

    assert herdr.targets() == {LABEL: NAMED}


@pytest.mark.feature("hive-machine-named-login")
@pytest.mark.parametrize("case", ["cluster hive", "not live"])
def test_an_entry_stays_when_it_must(admin: "StoreDouble", config: Path, case: str) -> None:
    target = f"{BARE}:2222" if case == "cluster hive" else BARE
    herdr = Herdr((LABEL, target))

    _reconcile(admin, config, herdr, now_ms=NOW + 86_400_000 if case == "not live" else NOW)

    assert herdr.targets() == {LABEL: target}
    assert herdr.changes() == []


@pytest.mark.feature("hive-machine-named-login")
def test_a_refused_login_by_name_keeps_the_entry_and_is_tried_again_later(admin: "StoreDouble", config: Path) -> None:
    herdr = Herdr((LABEL, BARE), answering=set())
    saved: dict[str, hive_lifecycle.SavedMachine] = {}

    lines = [_reconcile(admin, config, herdr, saved, NOW + later) for later in (0, 15_000)]

    assert lines == [[f"could not renew herdr machine {LABEL}: ssh exited 255: refused"], []]
    assert len([argv for argv in herdr.calls if argv[0] == "ssh"]) == 1
    assert herdr.targets() == {LABEL: BARE}
    assert herdr.changes() == []


@pytest.mark.feature("hive-machine-named-login")
def test_a_renewal_herdr_refuses_puts_the_entry_back_and_waits(admin: "StoreDouble", config: Path) -> None:
    herdr = Herdr((LABEL, BARE), refused=NAMED)
    saved: dict[str, hive_lifecycle.SavedMachine] = {}

    lines = _reconcile(admin, config, herdr, saved)

    assert lines == [f"could not renew herdr machine {LABEL}: herdr exited 1: refused"]
    assert herdr.targets() == {LABEL: BARE}
    tried = len(herdr.changes())
    assert _reconcile(admin, config, herdr, saved, NOW + 15_000) == []
    assert len(herdr.changes()) == tried
    herdr.refused = ""
    registry.beat(admin, "lab", {"heartbeat_at": NOW + hive_lifecycle.RESTORE_RETRY_MS})
    _reconcile(admin, config, herdr, saved, NOW + hive_lifecycle.RESTORE_RETRY_MS)
    assert herdr.targets() == {LABEL: NAMED}


@pytest.mark.feature("hive-machine-named-login")
def test_a_lost_entry_is_not_restored_beside_its_named_twin(admin: "StoreDouble", config: Path) -> None:
    herdr = Herdr(("devbox", NAMED))
    saved = {LABEL: hive_lifecycle.SavedMachine(BARE, (), None)}

    assert _reconcile(admin, config, herdr, saved) == []
    assert herdr.targets() == {"devbox": NAMED}
