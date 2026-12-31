import io
import json
import os
import re
import secrets
import shlex
import stat
import subprocess
import urllib.error
from pathlib import Path

import pytest

from scripts.swarm import stack_env, stack_init
from scripts.swarm_ledger import server_compose
from tests.swarm.compose_loader import compose_file

PASSWORD = "pw-test"
HEALTHY = [
    {"Service": "nats", "State": "running", "Health": "healthy"},
    {"Service": "swarm", "State": "running", "Health": "healthy"},
    {"Service": "controller", "State": "running", "Health": "healthy"},
    {"Service": "api", "State": "running", "Health": "healthy"},
]
STACK_FILES = [
    "compose.yaml",
    "deploy/compose/adopt.yaml",
    "deploy/compose/host.yaml",
    "deploy/compose/ledger-local-front.conf.template",
    "deploy/compose/nats/host.conf",
]


class Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def page(url, timeout):
    assert timeout == 5
    return Response(b"ok" if url.endswith("/healthz") else b"<!doctype html><title>HOME</title>")


class Docker:
    def __init__(self, rows=HEALTHY, failing=(), up_code=0, up_err="", ps_text=None, ps_err=""):
        self.calls = []
        self.rows, self.failing, self.up_code, self.up_err = rows, failing, up_code, up_err
        self.ps_text, self.ps_err = ps_text, ps_err

    def __call__(self, argv, capture_output, text):
        assert capture_output is True and text is True
        self.calls.append(argv)
        if argv[1:3] in self.failing:
            return subprocess.CompletedProcess(argv, 1, "", "no")
        if "up" in argv:
            return subprocess.CompletedProcess(argv, self.up_code, "", self.up_err)
        if "ps" in argv:
            if self.ps_err:
                return subprocess.CompletedProcess(argv, 1, "", self.ps_err)
            out = self.ps_text if self.ps_text is not None else "\n".join(json.dumps(row) for row in self.rows)
            return subprocess.CompletedProcess(argv, 0, out, "")
        return subprocess.CompletedProcess(argv, 0, "", "")


class Terminal(io.StringIO):
    def isatty(self):
        return True


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(stack_init.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(stack_env.secrets, "token_urlsafe", lambda: PASSWORD)
    monkeypatch.setattr(stack_env, "free_port", lambda preferred: preferred + 1)
    return tmp_path


def init(home, docker, argv=(), opener=page, environ=None):
    out = io.StringIO()
    code = stack_init.init(list(argv), environ or {"AGENTIHOOKS_HOME": str(home)}, docker, opener, out, "demo-swarm")
    return code, out.getvalue()


def stack(home):
    return home / "swarm-stack"


def compose(home, *args):
    folder = stack(home)
    return [
        "docker",
        "compose",
        "--project-name",
        "agentihooks-swarm",
        "--project-directory",
        str(folder),
        "--file",
        str(folder / "compose.yaml"),
        "--file",
        str(folder / "deploy" / "compose" / "host.yaml"),
        "--env-file",
        str(folder / ".env"),
        *args,
    ]


def adopted(home: Path, *args: str) -> list[str]:
    argv = compose(home, *args)
    at = argv.index("--env-file")
    return [
        *argv[:at],
        "--file",
        str(stack(home) / "deploy" / "compose" / "adopt.yaml"),
        "--profile",
        "standalone-ledger",
        *argv[at:],
    ]


def up(home, timeout):
    return compose(home, "up", "--detach", "--no-build", "--remove-orphans", "--wait", "--wait-timeout", timeout)


def adopted_up(home, timeout):
    assets = stack(home) / "deploy" / "compose"
    argv = adopted(home, *up(home, timeout)[len(compose(home)) :])
    at = argv.index("up")
    front = ["env", "SWARM_TAILNET_IP=not-started", f"SWARM_TAILNET_ASSETS={assets}"]
    return [*front, *argv[:at], "--file", str(assets / "tailnet.yaml"), *argv[at:]]


READY = (
    "Starting the swarm stack; the first run pulls its images.\n"
    "Swarm stack ready: nats, swarm, api and controller are healthy.\n"
    "Next steps:\n"
    "  1. Open the ledger: http://127.0.0.1:8766/\n"
    "  2. Point this shell at the stack: set -a; . {folder}/client.env; set +a\n"
    "  3. Start the swarm only when you want it: agentihooks swarm demo-swarm start\n"
    "Running agentihooks swarm init again is safe: it keeps the password, the ports and the data.\n"
)


def test_init_brings_up_the_stack_and_prints_the_next_steps(home):
    docker = Docker()
    code, out = init(home, docker)
    assert code == 0
    assert out == READY.format(folder=stack(home))
    assert docker.calls == [
        ["docker", "info", "--format", "{{.ServerVersion}}"],
        ["docker", "compose", "version", "--short"],
        up(home, "300"),
        compose(home, "ps", "--all", "--format", "json"),
    ]
    folder = stack(home)
    assert f"SWARM_NATS_PASSWORD=swarm-{PASSWORD}\n" in (folder / ".env").read_text()
    assert (folder / "client.env").read_text() == stack_env.client_env(stack_env.read_env(folder / ".env"))
    for name in (".env", "client.env"):
        assert stat.S_IMODE((folder / name).stat().st_mode) == 0o600
    for name in STACK_FILES:
        assert (folder / name).read_bytes() == (stack_init.BUNDLED / name).read_bytes(), name
    assert (folder / "deploy/compose/tls").is_dir()
    assert PASSWORD not in out


def test_a_second_run_keeps_the_password_ports_and_edits(home, monkeypatch):
    init(home, Docker())
    env = stack(home) / ".env"
    env.write_text(env.read_text().replace("SWARM_PORT=8766", "SWARM_PORT=9100"))
    monkeypatch.setattr(stack_env.secrets, "token_urlsafe", lambda: "other")
    docker = Docker()
    code, out = init(home, docker, ["--timeout", "42"])
    assert code == 0
    assert "SWARM_PORT=9100\n" in env.read_text()
    assert f"SWARM_NATS_PASSWORD=swarm-{PASSWORD}\n" in env.read_text()
    assert "  1. Open the ledger: http://127.0.0.1:9100/\n" in out
    assert (stack(home) / "client.env").read_text().splitlines()[1] == "LEDGER_URL=http://127.0.0.1:9100"
    assert docker.calls[2] == up(home, "42")


@pytest.mark.feature("compose-bus-login-reference")
def test_a_stack_that_names_its_bus_login_starts_with_the_overlay_that_hands_it_over(home: Path) -> None:
    init(home, Docker())
    overlay = str(stack(home) / "deploy/compose/bus-login.yaml")
    assert overlay not in stack_init.compose(stack(home), "up")
    with (stack(home) / ".env").open("a") as env:
        env.write("SWARM_BUS_CREDENTIALS=openbao:k8s/stack-bus\n")
    docker = Docker()
    assert init(home, docker)[0] == 0
    assert docker.calls[2][docker.calls[2].index(overlay) - 1] == "--file"
    assert Path(overlay).read_bytes() == (stack_init.BUNDLED / "deploy/compose/bus-login.yaml").read_bytes()


@pytest.mark.feature("compose-bus-login-reference")
def test_a_password_typed_in_place_of_the_record_stops_the_start_and_is_not_repeated(home: Path) -> None:
    init(home, Docker())
    client, typed = (stack(home) / "client.env").read_text(), secrets.token_hex(8)
    with (stack(home) / ".env").open("a") as env:
        env.write(f"SWARM_BUS_CREDENTIALS=swarm:{typed}\n")
    docker = Docker()
    code, out = init(home, docker)
    assert code == 1
    assert "SWARM_BUS_CREDENTIALS is not the name of an OpenBao record" in out
    assert typed not in out
    assert not [call for call in docker.calls if "up" in call]
    assert (stack(home) / "client.env").read_text() == client


@pytest.mark.feature("compose-bus-login-reference")
@pytest.mark.parametrize("adopted_too", [False, True])
def test_compose_hands_every_process_the_reference_and_a_clean_address(tmp_path: Path, adopted_too: bool) -> None:
    address, login = "nats://swarm.example:4222", "openbao:k8s/stack-bus"
    generated, reader = secrets.token_hex(8), secrets.token_hex(8)
    settings = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "SWARM_NATS_PASSWORD": generated,
        "SWARM_BUS_URL": address,
        "SWARM_ADOPT_BUS_URL": address,
        "SWARM_BUS_CREDENTIALS": login,
        "SWARM_OPENBAO_URL": "https://bao.example",
        "SWARM_OPENBAO_TOKEN": reader,
        **{key: value for key, value in ADOPTED.items() if adopted_too},
    }
    names = ["compose.yaml", stack_init.HOST, *([stack_init.ADOPTION] if adopted_too else []), stack_init.BUS_LOGIN]
    files = [flag for name in names for flag in ("--file", str(stack_init.BUNDLED / name))]
    rendered = subprocess.run(
        [
            "docker",
            "compose",
            "--profile",
            "join",
            "--profile",
            "standalone-ledger",
            *files,
            "config",
            "--format",
            "json",
        ],
        env=settings,
        capture_output=True,
        text=True,
        check=True,
    )
    services = json.loads(rendered.stdout)["services"]
    for service in ("swarm", "api", "controller", "hive"):
        environment = services[service]["environment"]
        assert environment["AGENTIHOOKS_BUS_URL"] == address
        assert environment["AGENTIHOOKS_BUS_CREDENTIALS"] == login
        assert (environment["OPENBAO_URL"], environment["OPENBAO_TOKEN"]) == ("https://bao.example", reader)
        assert generated not in json.dumps(environment)


ADOPTED_REDIS = "redis://swarm:" + "pw~x" + "@127.0.0.1:6379/0"
ADOPTED = {
    "SWARM_ADOPT_LEDGER_DIR": "/srv/ledger",
    "SWARM_ADOPT_HOME": "/home/op",
    "SWARM_ADOPT_UID": "1234",
    "SWARM_ADOPT_GID": "5678",
    "SWARM_ADOPT_CODE": str(server_compose.ROOT),
    "SWARM_PORT": "8765",
}


def test_adopt_records_the_ledger_folder_user_home_and_port_and_keeps_them(home, monkeypatch):
    monkeypatch.setattr(stack_init.Path, "home", lambda: Path("/home/op"))
    monkeypatch.setattr(stack_init.os, "getuid", lambda: 1234)
    monkeypatch.setattr(stack_init.os, "getgid", lambda: 5678)
    init(home, Docker())
    docker = Docker()
    environ = {"AGENTIHOOKS_HOME": str(home), "LEDGER_DIR": "/srv/ledger"}
    code, out = init(home, docker, ["--adopt"], environ=environ)
    env = stack(home) / ".env"
    values = stack_env.read_env(env)
    assert code == 0
    assert {key: values[key] for key in ADOPTED} == ADOPTED
    assert values["SWARM_NATS_PASSWORD"] == f"swarm-{PASSWORD}"
    assert values["SWARM_NATS_PORT"] == "4223"
    assert stat.S_IMODE(env.stat().st_mode) == 0o600
    assert docker.calls[2:] == [
        adopted_up(home, "300"),
        adopted(home, "ps", "--all", "--format", "json"),
    ]
    assert "  1. Open the ledger: http://127.0.0.1:8765/\n" in out
    again = Docker()
    assert init(home, again, environ={"AGENTIHOOKS_HOME": str(home), "LEDGER_DIR": "/other"})[0] == 0
    assert again.calls[2] == adopted_up(home, "300")
    assert {key: stack_env.read_env(env)[key] for key in ADOPTED} == ADOPTED


def test_adopt_defaults_to_the_shared_ledger_folder_in_the_home(home, monkeypatch):
    monkeypatch.setattr(stack_init.Path, "home", lambda: Path("/home/op"))
    code, _ = init(home, Docker(), ["--adopt"])
    assert code == 0
    values = stack_env.read_env(stack(home) / ".env")
    assert values["SWARM_ADOPT_LEDGER_DIR"] == "/home/op/development-ledger"
    assert values["SWARM_ADOPT_HOME"] == "/home/op"


def test_no_start_records_adoption_and_starts_no_service(home, monkeypatch):
    monkeypatch.setattr(stack_init.Path, "home", lambda: Path("/home/op"))
    docker = Docker()
    code, out = init(home, docker, ["--adopt", "--no-start"])
    folder = stack(home)
    assert (code, out) == (0, f"Swarm stack settings written to {folder}; no service was started.\n")
    assert docker.calls == [
        ["docker", "info", "--format", "{{.ServerVersion}}"],
        ["docker", "compose", "version", "--short"],
    ]
    values = stack_env.read_env(folder / ".env")
    assert values["SWARM_ADOPT_LEDGER_DIR"] == "/home/op/development-ledger"
    assert values["SWARM_PORT"] == "8765"
    assert (folder / "client.env").read_text() == stack_env.client_env(values)
    for name in STACK_FILES:
        assert (folder / name).read_bytes() == (stack_init.BUNDLED / name).read_bytes(), name


def test_the_adoption_override_serves_the_host_folder_as_the_host_user():
    swarm = compose_file(stack_init.BUNDLED / "deploy" / "compose" / "adopt.yaml")["services"]["swarm"]
    assert (
        swarm["user"]
        == "${SWARM_ADOPT_UID:?run agentihooks swarm init --adopt}:${SWARM_ADOPT_GID:?run agentihooks swarm init --adopt}"
    )
    assert swarm["pid"] == "host"
    assert swarm["network_mode"] == "host"
    assert swarm["ports"] == swarm["depends_on"] == "!reset"
    assert "image" not in swarm
    assert (swarm["mem_limit"], swarm["memswap_limit"], swarm["cpus"], swarm["pids_limit"]) == (
        "1536m",
        "1536m",
        2,
        200,
    )
    assert swarm["command"] == [
        "python",
        "${SWARM_ADOPT_CODE:?run agentihooks swarm init --adopt}/scripts/swarm_ledger/server_supervisor.py",
    ]
    assert swarm["working_dir"] == "${SWARM_ADOPT_CODE}"
    assert swarm["environment"] == {
        "HOME": "${SWARM_ADOPT_HOME}",
        "LEDGER_DIR": "${SWARM_ADOPT_LEDGER_DIR}",
        "LEDGER_HOST": "127.0.0.1",
        "LEDGER_READ_PORT": "18765",
        "LEDGER_TLS_CERT": "${LEDGER_TLS_CERT:-}",
        "LEDGER_TLS_KEY": "${LEDGER_TLS_KEY:-}",
        "PYTHONPATH": "${SWARM_ADOPT_CODE}",
        "SWARM_RELOAD": "1",
        "MALLOC_ARENA_MAX": "2",
        "AGENTIHOOKS_BUS_URL": "${SWARM_ADOPT_BUS_URL:-nats://swarm:${SWARM_NATS_PASSWORD}@127.0.0.1:${SWARM_NATS_PORT:-4222}}",
    }
    assert swarm["volumes"] == [
        "${SWARM_ADOPT_LEDGER_DIR}:${SWARM_ADOPT_LEDGER_DIR}",
        "${SWARM_ADOPT_HOME}/.agentihooks:${SWARM_ADOPT_HOME}/.agentihooks",
        "${SWARM_ADOPT_CODE}:${SWARM_ADOPT_CODE}:ro",
        "/etc/resolv.conf:/etc/resolv.conf:ro",
    ]


@pytest.mark.feature("adopted-stack-resolves-like-the-workstation")
@pytest.mark.parametrize("service", ["swarm", "api"])
def test_the_adopted_host_network_services_resolve_names_through_the_workstation_resolver(service: str) -> None:
    adopted = compose_file(stack_init.BUNDLED / "deploy" / "compose" / "adopt.yaml")["services"][service]
    assert adopted["network_mode"] == "host"
    assert "/etc/resolv.conf:/etc/resolv.conf:ro" in adopted["volumes"]


@pytest.mark.feature("adopted-ledger-front-and-read-port")
@pytest.mark.parametrize("tls", [False, True])
def test_the_adopted_stack_renders_the_front_and_api_on_the_host_network(tmp_path: Path, tls: bool) -> None:
    settings = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "SWARM_NATS_PASSWORD": tmp_path.name,
        "SWARM_NATS_PORT": "4223",
        "SWARM_ADOPT_CODE": "/adopted/code",
        "SWARM_ADOPT_UID": "1000",
        "SWARM_ADOPT_GID": "1000",
        "SWARM_ADOPT_HOME": "/adopted/home",
        "SWARM_ADOPT_LEDGER_DIR": "/adopted/home/development-ledger",
        "SWARM_PORT": "9765",
        "LEDGER_TLS_CERT": "/adopted/home/cert.pem" if tls else "",
        "LEDGER_TLS_KEY": "/adopted/home/key.pem" if tls else "",
    }
    files = (
        "--file",
        str(stack_init.BUNDLED / "compose.yaml"),
        "--file",
        str(stack_init.BUNDLED / stack_init.ADOPTION),
    )
    rendered = subprocess.run(
        ["docker", "compose", "--profile", "standalone-ledger", *files, "config", "--format", "json"],
        env=settings,
        capture_output=True,
        text=True,
        check=True,
    )
    services = json.loads(rendered.stdout)["services"]
    swarm, api, front = services["swarm"], services["api"], services["front"]
    assert swarm["network_mode"] == api["network_mode"] == front["network_mode"] == "host"
    assert not front.get("ports")
    public, read, write = (
        front["environment"]["LEDGER_PORT"],
        swarm["environment"]["LEDGER_READ_PORT"],
        api["environment"]["LEDGER_API_PORT"],
    )
    assert (public, read, write) == ("8765", "18765", "8766")
    assert (front["environment"]["LEDGER_READ_PORT"], front["environment"]["LEDGER_API_PORT"]) == (read, write)
    assert swarm["healthcheck"]["test"] == [
        "CMD",
        "python",
        "-c",
        "import os, urllib.request; from scripts.swarm_ledger.ledger_link import scheme, transport; "
        "urllib.request.urlopen(scheme() + '://127.0.0.1:' + os.environ['LEDGER_READ_PORT'] + '/healthz', "
        "timeout=2, **transport()).read()",
    ]
    assert api["command"] == ["python", "/adopted/code/scripts/swarm_ledger/api_service.py", "--serve"]
    assert api["environment"]["LEDGER_API_HOST"] == "127.0.0.1"
    assert api["user"] == swarm["user"] == "1000:1000"
    for name in ("HOME", "PYTHONPATH", "LEDGER_DIR", "AGENTIHOOKS_BUS_URL", "AGENTIHOOKS_BUS"):
        assert api["environment"][name] == swarm["environment"][name], name
    assert swarm["environment"]["AGENTIHOOKS_BUS"] == "nats"
    assert swarm["environment"]["AGENTIHOOKS_BUS_URL"] == f"nats://swarm:{tmp_path.name}@127.0.0.1:4223"
    templates = {mount["target"]: mount["source"] for mount in front["volumes"]}
    assert templates["/etc/nginx/templates/default.conf.template"] == str(
        stack_init.BUNDLED / "deploy/compose/ledger-local-front.conf.template"
    )
    for filename in ("cert.pem", "key.pem"):
        assert templates[f"/etc/nginx/tls/{filename}"] == (f"/adopted/home/{filename}" if tls else "/dev/null")
        mount = next(mount for mount in front["volumes"] if mount["target"] == f"/etc/nginx/tls/{filename}")
        assert mount["read_only"] is True
    assert front["healthcheck"]["test"][0] == "CMD-SHELL"
    assert "then scheme=https" in front["healthcheck"]["test"][1]
    assert "127.0.0.1:$${LEDGER_PORT}/healthz" in front["healthcheck"]["test"][1]


@pytest.mark.feature("adopted-front-template-ships-with-the-stack")
def test_the_adopted_front_renders_every_template_variable_from_the_stack_copy() -> None:
    front = compose_file(stack_init.BUNDLED / stack_init.ADOPTION)["services"]["front"]
    volume = next(volume for volume in front["volumes"] if ":/etc/nginx/templates/default.conf.template" in volume)
    source = volume.split(":")[0]
    assert source.startswith("./"), source
    template = (stack_init.BUNDLED / source).read_text()
    allowed = re.compile(front["environment"]["NGINX_ENVSUBST_FILTER"].replace("$$", "$"))
    command = "\n".join(front["command"])
    names = sorted(set(re.findall(r"\$\{?([A-Z][A-Z0-9_]*)", template)))
    assert names
    for name in names:
        assert allowed.match(name), name
        assert name in front["environment"] or f"export {name}=" in command, name


@pytest.mark.feature("stack-starts-on-records")
@pytest.mark.parametrize("argv", [["--adopt", "--no-start"], ["--no-start"]])
@pytest.mark.parametrize("place", ["shell", "prepared client"])
def test_adopt_refuses_a_host_whose_own_redis_holds_the_keys_and_records_nothing(home, place, argv):
    docker = Docker()
    environ = {"AGENTIHOOKS_HOME": str(home)}
    if place == "shell":
        environ["AGENTIHOOKS_SWARM_REDIS_URL"] = ADOPTED_REDIS
    else:
        (home / "swarm-client.env").write_text(f"AGENTIHOOKS_SWARM_REDIS_URL={shlex.quote(ADOPTED_REDIS)}\n")
    code, out = init(home, docker, argv, environ=environ)
    assert code == 1
    assert "Swarm stack not ready: this host keeps its keys in Redis, which the stack no longer starts.\n" in out
    assert "release 2.17.1581" in out and ADOPTED_REDIS not in out
    assert not stack(home).exists()
    assert docker.calls == [
        ["docker", "info", "--format", "{{.ServerVersion}}"],
        ["docker", "compose", "version", "--short"],
    ]


def test_adopted_client_settings_name_the_stack_nats(home, monkeypatch):
    monkeypatch.setattr(stack_init.Path, "home", lambda: Path("/home/op"))
    assert init(home, Docker(), ["--adopt", "--no-start"])[0] == 0
    client = stack_env.read_env(stack(home) / "client.env")
    assert client["AGENTIHOOKS_BUS_URL"] == f"nats://swarm:swarm-{PASSWORD}@127.0.0.1:4223"
    assert client["LEDGER_URL"] == "http://127.0.0.1:8765"


def test_an_unhealthy_adopted_ledger_names_the_legacy_ledger_to_stop(home):
    rows = [HEALTHY[0], {"Service": "swarm", "State": "running", "Health": "unhealthy"}, *HEALTHY[2:]]
    code, out = init(home, Docker(rows=rows, up_code=1), ["--adopt"])
    assert code == 1
    assert out.endswith(
        "Swarm stack not ready: swarm is unhealthy.\n"
        "  Fix: read its logs; the adopted ledger server serves port 8765 on the host network, "
        "so stop the legacy ledger container by its id first, then run agentihooks swarm init again.\n"
        "  Logs: docker compose --project-name agentihooks-swarm logs swarm\n"
    )


def test_stack_folder_defaults_to_the_agentihooks_home(monkeypatch, tmp_path):
    monkeypatch.setattr(stack_init.Path, "home", lambda: tmp_path)
    assert stack_init.stack_home({}) == tmp_path / ".agentihooks" / "swarm-stack"
    assert stack_init.stack_home({"AGENTIHOOKS_HOME": "/x"}) == Path("/x/swarm-stack")


DAEMON = (
    "Swarm stack not ready: the Docker daemon is not reachable.\n"
    "  Fix: start Docker, or add your user to the docker group, then run agentihooks swarm init again.\n"
)


@pytest.mark.parametrize(
    ("which", "failing", "message"),
    [
        (
            None,
            (),
            "Swarm stack not ready: Docker is not installed.\n"
            "  Fix: install Docker Engine with the Compose plugin, then run agentihooks swarm init again.\n",
        ),
        ("/usr/bin/docker", (["info", "--format"],), DAEMON),
        ("/usr/bin/docker", (["info", "--format"], ["compose", "version"]), DAEMON),
        (
            "/usr/bin/docker",
            (["compose", "version"],),
            "Swarm stack not ready: the Docker Compose plugin is missing.\n"
            "  Fix: install Docker Compose v2, the docker compose plugin, then run agentihooks swarm init again.\n",
        ),
    ],
)
def test_a_missing_docker_piece_is_named_with_its_fix(home, monkeypatch, which, failing, message):
    seen = []
    monkeypatch.setattr(stack_init.shutil, "which", lambda name: seen.append(name) or which)
    docker = Docker(failing=failing)
    code, out = init(home, docker)
    assert (code, out) == (1, message)
    assert seen == ["docker"]
    assert not any("up" in call for call in docker.calls)
    assert not stack(home).exists()


def test_an_unhealthy_service_is_named_with_its_fix_and_logs(home):
    rows = [{"Service": "swarm", "State": "running", "Health": "unhealthy"}]
    docker = Docker(
        rows=rows, up_code=1, up_err="line one\nBind for 127.0.0.1:4223 failed: port is already allocated\n"
    )
    code, out = init(home, docker)
    env = stack(home) / ".env"
    assert code == 1
    assert out == (
        "Starting the swarm stack; the first run pulls its images.\n"
        "docker compose said:\n"
        "  line one\n"
        "  Bind for 127.0.0.1:4223 failed: port is already allocated\n"
        "Swarm stack not ready: nats is not created.\n"
        f"  Fix: read its logs; if port 4223 is in use, set SWARM_NATS_PORT in {stack(home) / '.env'} to a free port; "
        "NATS keeps the swarm's keys on the nats-data volume, so free space there and never remove it, "
        "then run agentihooks swarm init again.\n"
        "  Logs: docker compose --project-name agentihooks-swarm logs nats\n"
        "Swarm stack not ready: swarm is unhealthy.\n"
        "  Fix: read its logs; the ledger server needs NATS healthy, and if port 8766 is in use, "
        f"set SWARM_PORT in {env} to a free port, then run agentihooks swarm init again.\n"
        "  Logs: docker compose --project-name agentihooks-swarm logs swarm\n"
        "Swarm stack not ready: api is not created.\n"
        "  Fix: read its logs; the write API starts once NATS is healthy, so fix that first, "
        "then run agentihooks swarm init again.\n"
        "  Logs: docker compose --project-name agentihooks-swarm logs api\n"
        "Swarm stack not ready: controller is not created.\n"
        "  Fix: read its logs; the controller starts once NATS and the ledger server are healthy "
        "and then holds a lease, so fix those first, then run agentihooks swarm init again.\n"
        "  Logs: docker compose --project-name agentihooks-swarm logs controller\n"
    )


def test_compose_output_is_trimmed_to_its_last_lines(home):
    lines = [f"line {n}" for n in range(15)]
    code, out = init(home, Docker(rows=[], up_code=1, up_err="\n".join(lines)))
    assert code == 1
    assert "docker compose said:\n" + "".join(f"  {line}\n" for line in lines[5:]) in out
    assert "  line 4\n" not in out


def test_a_failed_listing_is_shown_and_every_service_state_is_unknown(home):
    code, out = init(home, Docker(ps_err="cannot connect\n"))
    assert code == 1
    assert "docker compose said:\n  cannot connect\nSwarm stack not ready: nats is in an unknown state.\n" in out
    assert "Swarm stack not ready: controller is in an unknown state.\n" in out


def test_an_unhealthy_nats_holds_the_stack_back_with_its_own_fix(home):
    rows = [{"Service": "nats", "State": "running", "Health": "unhealthy"}, *HEALTHY[1:]]
    code, out = init(home, Docker(rows=rows, up_code=1))
    assert code == 1
    assert out == (
        "Starting the swarm stack; the first run pulls its images.\n"
        "Swarm stack not ready: nats is unhealthy.\n"
        f"  Fix: read its logs; if port 4223 is in use, set SWARM_NATS_PORT in {stack(home) / '.env'} to a free port; "
        "NATS keeps the swarm's keys on the nats-data volume, so free space there and never remove it, "
        "then run agentihooks swarm init again.\n"
        "  Logs: docker compose --project-name agentihooks-swarm logs nats\n"
    )


def test_a_failed_up_with_healthy_services_is_still_ready(home):
    code, out = init(home, Docker(up_code=1, up_err="warning"))
    assert code == 0
    assert "docker compose said:" not in out


def test_compose_ps_as_a_json_array_is_read(home):
    code, _ = init(home, Docker(ps_text=json.dumps(HEALTHY)))
    assert code == 0


def test_an_unanswered_ledger_page_is_reported(home):
    def refused(url, timeout):
        raise urllib.error.URLError("refused")

    code, out = init(home, Docker(), opener=refused)
    assert code == 1
    assert out.endswith(
        "Swarm stack not ready: the ledger page does not answer.\n"
        "  Fix: http://127.0.0.1:8766/healthz did not answer (<urlopen error refused>); "
        "read the ledger logs with docker compose --project-name agentihooks-swarm logs swarm, "
        "then run agentihooks swarm init again.\n"
    )


def test_a_page_that_is_not_the_ledger_home_is_reported(home):
    def other(url, timeout):
        return Response(b"ok" if url.endswith("/healthz") else b"<title>nginx</title>")

    code, out = init(home, Docker(), opener=other)
    assert code == 1
    assert out.endswith(
        "Swarm stack not ready: the ledger page does not answer.\n"
        "  Fix: http://127.0.0.1:8766/ did not serve the ledger home page; "
        "read the ledger logs with docker compose --project-name agentihooks-swarm logs swarm, "
        "then run agentihooks swarm init again.\n"
    )


def test_colour_on_a_terminal_and_never_with_no_color(home):
    out = Terminal()
    stack_init.init([], {"AGENTIHOOKS_HOME": str(home)}, Docker(), page, out, "demo-swarm")
    assert "\033[1;32mSwarm stack ready: nats, swarm, api and controller are healthy.\033[0m\n" in out.getvalue()
    assert "  1. Open the ledger: \033[36mhttp://127.0.0.1:8766/\033[0m\n" in out.getvalue()
    plain = Terminal()
    stack_init.init([], {"AGENTIHOOKS_HOME": str(home), "NO_COLOR": "1"}, Docker(), page, plain, "demo-swarm")
    assert "\033[" not in plain.getvalue()


def test_failures_are_red_on_a_terminal(home, monkeypatch):
    monkeypatch.setattr(stack_init.shutil, "which", lambda name: None)
    out = Terminal()
    stack_init.init([], {"AGENTIHOOKS_HOME": str(home)}, Docker(), page, out, "demo-swarm")
    assert out.getvalue() == (
        "\033[1;31mSwarm stack not ready: Docker is not installed.\033[0m\n"
        "  Fix: install Docker Engine with the Compose plugin, then run agentihooks swarm init again.\n"
    )


def test_timeout_must_be_a_number(home, capsys):
    with pytest.raises(SystemExit) as raised:
        init(home, Docker(), ["--timeout", "soon"])
    assert raised.value.code == 2
    assert "invalid int value: 'soon'" in capsys.readouterr().err


def test_help_names_the_command_and_its_timeout():
    text = " ".join(stack_init.parser().format_help().split())
    description = " ".join(stack_init.__doc__.split())
    assert text == (
        f"usage: agentihooks swarm init [-h] [--timeout TIMEOUT] [--adopt] [--no-start] {description} options: "
        "-h, --help show this help message and exit "
        "--timeout TIMEOUT seconds to wait for every service to be healthy "
        "--adopt serve the existing shared ledger folder as this user from the stack, on the default ledger port, "
        "and keep doing so on every later run "
        "--no-start write the stack files and settings, adoption included, without starting any service"
    )


def test_a_stack_env_can_name_its_own_compose_project_so_a_second_stack_never_touches_the_first(home):
    folder = stack(home)
    folder.mkdir()
    (folder / ".env").write_text("SWARM_COMPOSE_PROJECT=agentihooks-swarm-proof\n")
    docker = Docker(rows=HEALTHY[:2])
    code, out = init(home, docker)
    assert code == 1
    assert {call[3] for call in docker.calls if call[1:3] == ["compose", "--project-name"]} == {
        "agentihooks-swarm-proof"
    }
    assert "  Logs: docker compose --project-name agentihooks-swarm-proof logs controller\n" in out
