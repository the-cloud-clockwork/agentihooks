import io
import json
import os
import re
import subprocess
import tomllib
import urllib.request
from pathlib import Path

import pytest
import yaml
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

from scripts.swarm_v2.worker_base_revision import pinned_revision
from tests.carried_jobs import carried

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[2]
PROOF = ROOT / "deploy/worker/kind-proof.sh"
CURRENT = ROOT / "deploy/worker/base-current.sh"
BASE = "ghcr.io/the-cloud-clockwork/agentihooks-worker:dev"
PINNED = "ghcr.io/the-cloud-clockwork/agentihooks-worker@sha256:amd64"
INPUTS = (
    "docker/swarm-node scripts/swarm_v2/worker_image.py scripts/packaging/herdr.json profiles docs/swarm-v2/schemas"
)
WHEEL = {"pyproject.toml", "README.md", "hooks/", "scripts/"}


def builds() -> list[str]:
    joined = re.sub(r"\\\n\s*", " ", PROOF.read_text())
    return [line.strip() for line in joined.splitlines() if re.match(r"docker build(?:x build)? ", line.strip())]


def judge(tmp_path, *, diff=0, read=0, fetch=0):
    tools = tmp_path / "bin"
    tools.mkdir()
    log = tmp_path / "commands"
    pinned = tmp_path / "pinned"
    (tools / "python3").write_text(
        '#!/usr/bin/env bash\nprintf "python3 %s\\n" "${1##*/} ${*:2}" >> "$COMMAND_LOG"\n'
        f'[[ "$FAKE_READ" == 0 ]] || exit "$FAKE_READ"\necho "{PINNED} rev123"\n'
    )
    (tools / "docker").write_text('#!/usr/bin/env bash\nprintf "docker %s\\n" "$*" >> "$COMMAND_LOG"\n')
    (tools / "git").write_text(
        '#!/usr/bin/env bash\nprintf "git %s\\n" "$*" >> "$COMMAND_LOG"\n'
        'if [[ "$1" == fetch ]]; then exit "$FAKE_FETCH"; fi\n'
        '[[ "$1" != diff ]] || exit "$FAKE_DIFF"\n'
    )
    for tool in tools.iterdir():
        tool.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{tools}:{os.environ['PATH']}",
        "COMMAND_LOG": str(log),
        "FAKE_DIFF": str(diff),
        "FAKE_READ": str(read),
        "FAKE_FETCH": str(fetch),
    }
    result = subprocess.run(["bash", str(CURRENT), BASE, str(pinned)], env=env, capture_output=True, text=True)
    return result.returncode, log.read_text().splitlines(), result.stdout, pinned


def test_kind_proof_layers_only_the_hive_on_a_current_base():
    assert len(builds()) == 2
    rebuilt_base, hive = builds()
    assert (
        f'base-current.sh {BASE} "$out/worker-base.ref"; then\n  worker_base=published\n'
        '  worker_image="$(cat "$out/worker-base.ref")"\n'
    ) in PROOF.read_text()
    assert f"ARG WORKER_IMAGE={BASE}\n" in (ROOT / "deploy/worker/Dockerfile").read_text()
    assert "-f docker/swarm-node/Dockerfile" in rebuilt_base
    assert "--pull" not in hive
    assert "-f deploy/worker/Dockerfile" in hive
    assert '--build-arg WORKER_IMAGE="$worker_image"' in hive
    assert "docker pull" not in PROOF.read_text() + CURRENT.read_text()
    assert "docker tag" not in PROOF.read_text().split("\nwait ")[0]
    assert '--build-arg AGENTIHOOKS_REF="${AGENTIHOOKS_REF:-dev}"' in hive
    assert hive.endswith('--output "type=image,name=$image,push=true,unpack=false" .')
    assert "image=localhost:5001/agentihooks-hive-worker:dev\n" in PROOF.read_text()


def worker_stage(name):
    dockerfile = (ROOT / "deploy/worker/Dockerfile").read_text()
    start = dockerfile.rindex("\nFROM ", 0, dockerfile.index(f" AS {name}\n")) + 1
    return dockerfile[start : dockerfile.index("\nFROM ", start)]


def test_hive_image_installs_agentihooks_cloned_from_the_chosen_branch():
    dockerfile = (ROOT / "deploy/worker/Dockerfile").read_text()
    assert "ARG AGENTIHOOKS_SOURCE=git" in dockerfile[: dockerfile.index("\nFROM ")].splitlines()
    clone = worker_stage("source-git")
    assert "ARG AGENTIHOOKS_REF=dev\n" in clone
    assert "ADD https://github.com/the-cloud-clockwork/agentihooks.git#${AGENTIHOOKS_REF} /build\n" in clone
    assert "COPY" not in clone
    wheel = worker_stage("wheel")
    assert wheel.startswith("FROM source-${AGENTIHOOKS_SOURCE} AS wheel\n")
    assert "COPY" not in wheel
    assert "ARG AGENTIHOOKS_VERSION=0.0.0\n" in wheel
    assert 'SETUPTOOLS_SCM_PRETEND_VERSION_FOR_AGENTIHOOKS="$AGENTIHOOKS_VERSION" pip wheel' in wheel
    assert "ADD" not in wheel


def test_hive_layer_only_links_files_onto_the_base_so_the_build_never_unpacks_it():
    dockerfile = (ROOT / "deploy/worker/Dockerfile").read_text()
    hive = dockerfile[dockerfile.rindex("\nFROM ${WORKER_IMAGE}\n") + 1 :]
    steps = [line.split()[0] for line in hive.splitlines()[1:] if line and not line.startswith(" ")]
    assert set(steps) == {"COPY", "ENV", "USER", "ENTRYPOINT", "CMD"}
    assert all(line.startswith("COPY --link=true ") for line in hive.splitlines() if line.startswith("COPY"))
    assert "COPY --link=true --from=overlay /opt/venv/ /opt/venv/\n" in hive
    overlay = worker_stage("overlay")
    assert "bin/pip install --no-cache-dir --no-deps /wheels/*.whl -r /wheels/tools.txt \\\n" in overlay
    assert "lib/python3.12/site-packages/pip " in overlay
    assert (
        "useradd --uid 10001 --gid worker --create-home --shell /bin/bash worker"
        in (ROOT / "docker/swarm-node/Dockerfile").read_text()
    )
    assert 'test "$(getent passwd worker | cut -d: -f7)" = /bin/bash' in PROOF.read_text()


def test_hive_build_tools_install_in_a_layer_cached_apart_from_the_source() -> None:
    env = worker_stage("build-env")
    assert env.startswith("FROM mirror.gcr.io/library/python:3.12-slim-bookworm AS build-env\n")
    assert re.findall(r"^COPY (.+) \S+$", env, re.M) == ["pyproject.toml"]
    assert "['build-system']['requires']" in env
    assert "r.startswith('ruff==')" in env
    assert "python -m venv /opt/venv" in env
    assert "/opt/venv/bin/pip install --no-cache-dir -r /build-env/tools.txt" in env
    assert worker_stage("source-local").startswith("FROM build-env AS source-local\n")
    assert worker_stage("source-git").startswith("FROM build-env AS source-git\n")
    wheel = worker_stage("wheel")
    assert "pip wheel --no-deps --no-build-isolation --wheel-dir /wheels ." in wheel
    assert "open('pyproject.toml', 'rb'))['build-system']['requires']" in wheel
    assert wheel.index("pip install --no-cache-dir -r /build-env/source-requires.txt") < wheel.index("pip wheel")
    assert "r.startswith('ruff==')])\" > /wheels/tools.txt" in wheel
    overlay = worker_stage("overlay")
    assert overlay.startswith("FROM build-env AS overlay\n")
    assert "python -m venv" not in overlay
    assert "bin/pip install --no-cache-dir --no-deps /wheels/*.whl -r /wheels/tools.txt \\\n" in overlay


def test_hive_image_can_install_agentihooks_from_the_local_build_context():
    local = worker_stage("source-local")
    assert "ADD" not in local
    sources = {s for line in re.findall(r"^COPY (.+) \S+$", local, re.M) for s in line.split()}
    assert sources == {"pyproject.toml", "README.md", "hooks", "scripts", "profiles"}
    allowed = (ROOT / "deploy/worker/Dockerfile.dockerignore").read_text().splitlines()
    for source in sources:
        assert f"!{source}" in allowed or f"!{source}/" in allowed, source


def test_kind_proof_builds_the_checkout_without_stored_layers_and_always_runs_the_pods() -> None:
    hive = builds()[1]
    assert "--build-arg AGENTIHOOKS_SOURCE=local" in hive
    proof = PROOF.read_text()
    assert "--cache-from" not in proof
    assert "--cache-to" not in proof
    steps = hive_jobs()["kind"]["steps"]
    assert not [step for step in steps if step.get("uses", "").startswith("actions/cache")]
    build = next(step for step in steps if "kind-proof.sh" in step.get("run", ""))
    assert "if" not in build
    assert proof.index("in_pod init ") > proof.index("worker_hive_image_build_seconds=")


def test_kind_proof_keeps_base_layers_in_the_registry_until_the_pods_pull_them() -> None:
    steps = hive_jobs()["kind"]["steps"]
    builder = next(step for step in steps if step.get("uses") == "docker/setup-buildx-action@v3")
    assert builder["with"]["driver"] == "docker-container"
    assert builder["with"]["driver-opts"] == "network=host"
    assert '[registry."localhost:5001"]' in builder["with"]["buildkitd-config-inline"]
    assert "http = true" in builder["with"]["buildkitd-config-inline"]
    proof = PROOF.read_text()
    assert all(build.startswith("docker buildx build ") for build in builds())
    assert "worker_image=localhost:5001/worker-base:dev" in proof
    assert 'docker buildx imagetools inspect "$image"' in proof
    assert "docker image inspect" not in proof
    assert "--load" not in proof
    assert f"for warm in {BASE}" not in proof
    publish = next(step for step in steps if step.get("name") == "Publish the proven hive worker image")
    assert "docker buildx imagetools create" in publish["run"]
    assert "docker pull" not in publish["run"]
    assert "docker tag" not in publish["run"]


def test_kind_registry_outlives_publication_and_is_always_removed() -> None:
    steps = hive_jobs()["kind"]["steps"]
    build = next(step for step in steps if "kind-proof.sh" in step.get("run", ""))
    assert build["env"]["HIVE_REGISTRY_KEEP"] == "true"
    publish = next(i for i, step in enumerate(steps) if step.get("name") == "Publish the proven hive worker image")
    cleanup = next(i for i, step in enumerate(steps) if step.get("name") == "Remove the worker hive image registry")
    assert cleanup > publish
    assert steps[cleanup]["if"] == "always()"
    assert 'docker rm -f "$(cat "$HOME/scratchpad/worker-hive-proof/registry.txt")"' in steps[cleanup]["run"]
    proof = PROOF.read_text()
    assert 'if [[ ${HIVE_REGISTRY_KEEP:-false} != true ]]; then\n    docker rm -f "$cluster-registry"' in proof
    assert proof.index('> "$out/registry.txt"') < proof.index("kind create cluster")


def test_kind_proof_rebuilds_the_base_only_when_it_is_not_current():
    current, _, stale = PROOF.read_text().partition("\nelse\n")
    assert f'if bash deploy/worker/base-current.sh {BASE} "$out/worker-base.ref"; then' in current
    assert "docker/swarm-node/Dockerfile" not in current
    assert "docker/swarm-node/Dockerfile" in stale.split("\nfi\n")[0]


def test_base_lock_satisfies_every_requirement_of_the_workstation_install():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    wanted = [Requirement(spec) for spec in project["dependencies"] + project["optional-dependencies"]["all"]]
    lock = (ROOT / "docker/swarm-node/requirements.lock").read_text()
    pins = {
        canonicalize_name(name): version
        for name, version in re.findall(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==(\S+)", lock, re.M)
    }
    assert {"croniter", "boto3", "psycopg2-binary", "redis"} <= {canonicalize_name(r.name) for r in wanted}
    unmet = [
        str(r)
        for r in wanted
        if not r.specifier.contains(pins.get(canonicalize_name(r.name), "0.0.0a0"), prereleases=True)
    ]
    assert unmet == []


def in_pod(tmp_path, *args):
    text = PROOF.read_text()
    function = text[text.index("in_pod() {") : text.index("\n}\n", text.index("in_pod() {")) + 3]
    tools = tmp_path / "bin"
    tools.mkdir()
    (tools / "kubectl").write_text('#!/usr/bin/env bash\nprintf "%s\\n" "$@" > "$KUBECTL_ARGS"\n')
    (tools / "kubectl").chmod(0o755)
    (tmp_path / "out").mkdir()
    env = {**os.environ, "PATH": f"{tools}:{os.environ['PATH']}", "KUBECTL_ARGS": str(tmp_path / "args")}
    script = f'image=registry/hive:dev\nout={tmp_path / "out"}\n{function}in_pod "$@"\n'
    subprocess.run(["bash", "-c", script, "proof", *args], env=env, check=True)
    argv = (tmp_path / "args").read_text().splitlines()
    overrides = json.loads(next(a for a in argv if a.startswith("--overrides=")).removeprefix("--overrides="))
    return argv, overrides["spec"]


def test_kind_proof_checks_init_renders_the_engineer_profile_in_a_pod_with_a_memory_home(tmp_path):
    lines = PROOF.read_text().splitlines()
    check = (
        "in_pod init 'agentihooks init --profile engineer && "
        'grep -qx "<!-- profile: engineer -->" "$HOME/.claude/CLAUDE.md"\' tmpfs &'
    )
    assert lines[:2] == ["#!/usr/bin/env bash", "set -euo pipefail"]
    assert lines.count(check) == 1
    assert lines.index('wait "$cluster_pid"') < lines.index(check)
    assert lines.index('wait "$init_pid"') < lines.index("sha256sum -c deploy/helm/agentihooks-swarm-deps.sha256")
    argv, spec = in_pod(tmp_path, "init", "true", "tmpfs")
    assert argv[:2] == ["run", "init"]
    assert {"--image=registry/hive:dev", "--restart=Never", "--attach", "--rm"} <= set(argv)
    assert spec["containers"] == [
        {
            "name": "init",
            "image": "registry/hive:dev",
            "command": ["bash", "-c", "true"],
            "volumeMounts": [{"name": "home", "mountPath": "/home/worker"}],
        }
    ]
    assert spec["volumes"] == [{"name": "home", "emptyDir": {"medium": "Memory"}}]
    assert spec["securityContext"] == {"fsGroup": 10001}


def test_kind_proof_checks_the_bundle_system_tools_install_into_the_worker_home(tmp_path):
    tools = [line for line in PROOF.read_text().splitlines() if line.startswith("in_pod tools '")]
    assert len(tools) == 1
    assert tools[0].endswith("' &")
    for check in (
        "vim --version",
        "node --version",
        "npm --version",
        "uv --version",
        "gh --version",
        'test "$(npm config get prefix)" = "$HOME/.local"',
        '[[ ":$PATH:" == *":$HOME/.local/bin:"* ]]',
        'test "$(command -v agentihooks)" = /opt/venv/bin/agentihooks',
    ):
        assert f"&& {check} " in tools[0], check
    _, spec = in_pod(tmp_path, "tools", "true")
    assert spec == {"containers": [{"name": "tools", "image": "registry/hive:dev", "command": ["bash", "-c", "true"]}]}


@pytest.mark.feature("hive-worker-runs-its-image-release")
def test_the_hive_image_resolves_its_release_cli_before_the_persistent_home() -> None:
    final = (ROOT / "deploy/worker/Dockerfile").read_text().rsplit("FROM ${WORKER_IMAGE}", 1)[1]
    path = re.search(r"^\s*PATH=(\S+)", final, re.MULTILINE)
    assert path is not None
    assert path.group(1).split(":")[:2] == ["/opt/venv/bin", "/home/worker/.local/bin"]


def test_hive_image_links_the_headless_browser_libraries_onto_the_base() -> None:
    libraries = worker_stage("browser-libs")
    for package in ("libglib2.0-0", "libnss3", "libnspr4", "libgbm1", "libxkbcommon0", "libasound2", "libatspi2.0-0"):
        assert f" {package} " in libraries, package
    assert "comm -13 /base-packages -" in libraries
    dockerfile = (ROOT / "deploy/worker/Dockerfile").read_text()
    hive = dockerfile[dockerfile.rindex("\nFROM ${WORKER_IMAGE}\n") + 1 :]
    assert "COPY --link=true --from=browser-libs /browser-libs/ /\n" in hive


@pytest.mark.feature("gws-hive-signed-in")
def test_hive_image_carries_the_pinned_gws_release_checked_by_its_digest() -> None:
    stage = worker_stage("gws")
    assert (
        "ADD --checksum=sha256:4db473dde4b1ab872e4ff35d769b0d4af1f1a6441a605e79d5cf8ada9c87e920 "
        "https://github.com/googleworkspace/cli/releases/download/v0.22.5/"
        "google-workspace-cli-x86_64-unknown-linux-musl.tar.gz /gws.tar.gz\n"
    ) in stage
    assert "RUN tar -xzf /gws.tar.gz -C /usr/local/bin ./gws\n" in stage
    dockerfile = (ROOT / "deploy/worker/Dockerfile").read_text()
    hive = dockerfile[dockerfile.rindex("\nFROM ${WORKER_IMAGE}\n") + 1 :]
    program = "--chown=0:0 --chmod=0711 --from=gws /usr/local/bin/gws /usr/local/libexec/gws\n"
    assert f"COPY --link=true {program}" in hive
    assert "COPY --link=true --chmod=0755 deploy/worker/gws /usr/local/bin/gws\n" in hive
    assert "    GOOGLE_WORKSPACE_CLI_KEYRING_BACKEND=file \\\n" in hive
    tools = [line for line in PROOF.read_text().splitlines() if line.startswith("in_pod tools '")]
    assert '&& test "$(gws --version | head -1)" = "gws 0.22.5" ' in tools[0]
    assert '&& test "$(stat -c "%a %u" /usr/local/libexec/gws)" = "711 0" ' in tools[0]


@pytest.mark.feature("master-google-launch")
@pytest.mark.parametrize("asks", [True, False])
def test_the_image_gws_command_runs_through_the_holder_only_inside_a_master_session(tmp_path: Path, asks: bool) -> None:
    wrapper = (ROOT / "deploy/worker/gws").read_text()
    for path in ("/opt/venv/bin/python3", "/usr/local/libexec/gws"):
        fake = tmp_path / Path(path).name
        fake.write_text(f'#!/usr/bin/env bash\nprintf "%s\\n" "{fake.name}" "$@"\n')
        fake.chmod(0o755)
        assert path in wrapper
        wrapper = wrapper.replace(path, str(fake))
    env = {"PATH": os.environ["PATH"], **({"AGENTIHOOKS_MASTER_GOOGLE_SOCKET": "fixture"} if asks else {})}
    ran = subprocess.run(["bash", "-c", wrapper, "gws", "docs", "a b"], env=env, capture_output=True, text=True)
    holder = ["python3", "-P", "-m", "scripts.hive.master_google", "gws", "--"]
    assert ran.returncode == 0, ran.stderr
    assert ran.stdout.splitlines() == [*(holder if asks else ["gws"]), "docs", "a b"]


@pytest.mark.feature("image-gh-reads-job-logs")
@pytest.mark.parametrize("path", ["Dockerfile", "deploy/worker/Dockerfile"])
def test_each_image_takes_gh_from_a_pinned_official_release_that_has_the_escape_switch(path: str) -> None:
    dockerfile = (ROOT / path).read_text()
    start = dockerfile.index(" AS gh\n")
    stage = dockerfile[start : dockerfile.index("\nFROM ", start)]
    assert not re.search(r"\bapt", stage)
    release = re.search(
        r"^ADD --checksum=sha256:[0-9a-f]{64} https://github\.com/cli/cli/releases/download/"
        r"v([0-9.]+)/gh_\1_linux_amd64\.tar\.gz /gh\.tar\.gz$",
        stage,
        re.MULTILINE,
    )
    assert release is not None
    assert tuple(map(int, release.group(1).split("."))) >= (2, 97, 0)
    assert "/usr/bin/gh api --help | grep -q -- --allow-escape-sequences\n" in stage


def test_kind_proof_launches_the_headless_browser_at_the_checked_viewport(tmp_path: Path) -> None:
    lines = PROOF.read_text().splitlines()
    probes = [line for line in lines if line.startswith("in_pod browser '")]
    assert len(probes) == 1
    assert probes[0].endswith("' &")
    for check in (
        "npx playwright install --only-shell chromium",
        "viewport: {width: 1920, height: 1080}",
        'page.goto(\\"about:blank\\")',
        'size !== \\"1920 by 1080\\"',
        "process.exit(1)",
    ):
        assert check in probes[0], check
    assert lines.index('wait "$cluster_pid"') < lines.index(probes[0])
    assert lines.index('wait "$browser_pid"') < lines.index("sha256sum -c deploy/helm/agentihooks-swarm-deps.sha256")
    _, spec = in_pod(tmp_path, "browser", "true")
    assert spec == {
        "containers": [{"name": "browser", "image": "registry/hive:dev", "command": ["bash", "-c", "true"]}]
    }


def test_base_inputs_cover_every_base_source_the_wheel_does_not_replace():
    dockerfile = (ROOT / "docker/swarm-node/Dockerfile").read_text()
    sources = {s for line in re.findall(r"^COPY (?:--\S+ )*(.+) \S+$", dockerfile, re.M) for s in line.split()}
    assert sources - WHEEL
    for source in sources - WHEEL:
        assert any(source.startswith(path) for path in INPUTS.split()), source


def test_base_is_current_when_its_inputs_match_the_published_revision(tmp_path):
    status, commands, _, pinned = judge(tmp_path)
    assert status == 0
    assert commands[0] == f"python3 worker_base_revision.py {BASE}"
    assert not any(command.startswith("docker ") for command in commands)
    assert "git fetch -q --depth=1 origin rev123" in commands
    assert commands[-1] == f"git diff --quiet rev123 HEAD -- {INPUTS}"
    assert pinned.read_text() == f"{PINNED}\n"


def test_base_is_stale_when_an_input_changed(tmp_path):
    status, commands, output, pinned = judge(tmp_path, diff=1)
    assert status == 1
    assert not pinned.exists()
    assert commands[-1] == f"git diff --quiet rev123 HEAD -- {INPUTS}"
    assert "inputs changed since rev123" in output


@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        ({"read": 1}, "revision cannot be read"),
        ({"fetch": 128}, "revision rev123 cannot be fetched"),
        ({"diff": 128}, "inputs cannot be compared with revision rev123"),
    ],
)
def test_base_is_undetermined_with_a_visible_reason_when_the_comparison_fails(tmp_path, failure, reason):
    status, _, output, pinned = judge(tmp_path, **failure)
    assert status == 2
    assert not pinned.exists()
    assert output.startswith("::warning title=Worker hive base::")
    assert reason in output


class Reply(io.BytesIO):
    def __init__(self, body, digest):
        super().__init__(json.dumps(body).encode())
        self.headers = {"Docker-Content-Digest": digest} if digest else {}


def registry(monkeypatch, labels, *, index=True, architecture="amd64"):
    image = "/v2/the-cloud-clockwork/agentihooks-worker"
    platform = {"config": {"digest": "sha256:config"}}
    blobs = {
        "/token?scope=repository:the-cloud-clockwork/agentihooks-worker:pull": ({"token": "t"}, None),
        f"{image}/manifests/dev": (
            {
                "manifests": [
                    {"digest": "sha256:unplatformed"},
                    {"digest": "sha256:attestation", "platform": {"architecture": "unknown", "os": "unknown"}},
                    {"digest": "sha256:amd64", "platform": {"architecture": "amd64", "os": "linux"}},
                ]
            }
            if index
            else platform,
            "sha256:index" if index else "sha256:amd64",
        ),
        f"{image}/manifests/sha256:amd64": (platform, "sha256:amd64"),
        f"{image}/blobs/sha256:config": ({"architecture": architecture, "config": {"Labels": labels}}, None),
    }
    seen = []

    def urlopen(request, timeout):
        assert timeout == 30
        assert request.headers["Accept"] == (
            "application/vnd.oci.image.index.v1+json, application/vnd.oci.image.manifest.v1+json, "
            "application/vnd.docker.distribution.manifest.list.v2+json, "
            "application/vnd.docker.distribution.manifest.v2+json"
        )
        path = re.sub(r"^https://[^/]+", "", request.full_url)
        seen.append((path, request.headers.get("Authorization"), request.unredirected_hdrs.get("Authorization")))
        return Reply(*blobs[path])

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return seen


@pytest.mark.parametrize("index", [True, False])
def test_base_revision_reads_the_amd64_label_from_the_registry_without_pulling(monkeypatch, index):
    seen = registry(monkeypatch, {"org.opencontainers.image.revision": "rev123"}, index=index)
    assert pinned_revision(BASE) == (PINNED, "rev123")
    assert seen[0][1:] == (None, None)
    assert {auth for _, auth, _ in seen} == {None}
    assert {auth for _, _, auth in seen[1:]} == {"Bearer t"}
    assert len(seen) == (4 if index else 3)


def test_base_revision_refuses_a_single_manifest_of_another_architecture(monkeypatch):
    registry(monkeypatch, {"org.opencontainers.image.revision": "rev123"}, index=False, architecture="arm64")
    with pytest.raises(SystemExit, match="no amd64 image with a revision label"):
        pinned_revision(BASE)


def test_base_revision_keeps_a_registry_port(monkeypatch):
    registry(monkeypatch, {"org.opencontainers.image.revision": "rev123"})
    hosts = []
    original = urllib.request.urlopen

    def recording(request, timeout):
        hosts.append(request.host)
        return original(request, timeout)

    monkeypatch.setattr(urllib.request, "urlopen", recording)
    image = "registry.local:5000/the-cloud-clockwork/agentihooks-worker"
    assert pinned_revision(f"{image}:dev") == (f"{image}@sha256:amd64", "rev123")
    assert set(hosts) == {"registry.local:5000"}


def test_base_revision_refuses_an_index_without_an_amd64_image(monkeypatch):
    registry(monkeypatch, {"org.opencontainers.image.revision": "rev123"})
    original = urllib.request.urlopen

    def without_amd64(request, timeout):
        reply = original(request, timeout)
        if request.full_url.endswith("/manifests/dev"):
            body = json.loads(reply.read())
            body["manifests"] = body["manifests"][:1]
            return Reply(body, "sha256:index")
        return reply

    monkeypatch.setattr(urllib.request, "urlopen", without_amd64)
    with pytest.raises(SystemExit, match="has no amd64 image$"):
        pinned_revision(BASE)


def test_base_revision_refuses_a_base_without_its_revision_label(monkeypatch):
    registry(monkeypatch, None)
    with pytest.raises(SystemExit, match="no amd64 image with a revision label"):
        pinned_revision(BASE)


def test_the_worker_base_labels_its_source_revision():
    assert (
        "LABEL org.opencontainers.image.revision=$SOURCE_REVISION\n"
        in (ROOT / "docker/swarm-node/Dockerfile").read_text()
    )


def test_the_hive_image_carries_the_pyproject_ruff_pin_and_the_kind_proof_runs_it():
    assert "&& ruff --version &&" in PROOF.read_text()
    assert "r.startswith('ruff==')" in (ROOT / "deploy/worker/Dockerfile").read_text()


def hive_jobs():
    return carried(yaml.safe_load((ROOT / ".github/workflows/hive-worker.yml").read_text()))["jobs"]


def test_the_kind_job_publishes_the_proven_image_on_dev_pushes_after_the_chart_proof() -> None:
    jobs = hive_jobs()
    kind = jobs["kind"]
    assert "publish" not in jobs
    assert kind["needs"] == "contracts"
    names = [step.get("name", step.get("uses", "")) for step in kind["steps"]]
    assert names.index("Publish the proven hive worker image") > names.index("docker/login-action@v3")
    assert names.index("docker/login-action@v3") > names.index(
        "Build the worker image while kind starts, then prove registration and order acknowledgement"
    )
    dev_push = "github.event_name == 'push' && github.ref == 'refs/heads/dev'"
    assert [step.get("if") for step in kind["steps"] if "ghcr.io" in str(step)] == [dev_push, dev_push]
    publish = next(step for step in kind["steps"] if step.get("name") == "Publish the proven hive worker image")
    assert "docker buildx imagetools create --tag ghcr.io/" in publish["run"]
    assert "localhost:5001/agentihooks-hive-worker:dev" in publish["run"]


@pytest.mark.feature("hives-follow-one-dev-chart")
def test_the_dev_hive_image_is_kept_per_commit_under_a_development_version_above_the_newest_release(
    tmp_path: Path,
) -> None:
    from packaging.version import Version

    steps = hive_jobs()["kind"]["steps"]
    publish = next(step for step in steps if step.get("name") == "Publish the proven hive worker image")
    assert "--tag ghcr.io/the-cloud-clockwork/agentihooks-hive-worker:dev-$GITHUB_SHA " in publish["run"]
    assert '--build-arg AGENTIHOOKS_VERSION="${AGENTIHOOKS_VERSION:-0.0.0}"' in PROOF.read_text()
    build = next(step for step in steps if "kind-proof.sh" in step.get("run", ""))
    script = build["run"].replace("bash deploy/worker/kind-proof.sh", 'printf %s "$AGENTIHOOKS_VERSION"')

    def named(*tags: str) -> subprocess.CompletedProcess[str]:
        refs = "".join(f"abc\\trefs/tags/{tag}\\n" for tag in tags)
        git = tmp_path / "git"
        git.write_text(f"#!/bin/sh\nprintf '{refs}'\n")
        git.chmod(0o755)
        env = {"PATH": f"{tmp_path}:/usr/bin:/bin", "GITHUB_RUN_NUMBER": "77"}
        return subprocess.run(["bash", "-e", "-c", script], env=env, capture_output=True, text=True, check=False)

    built = Version(named("v2.17.99", "v2.17.1581", "v2.17.1580", "v2.18.0-rc1").stdout)
    assert built.is_devrelease
    assert Version("2.17.1581") < built < Version("2.17.1582")
    assert named().returncode != 0


@pytest.mark.parametrize(("installed", "downloads"), [(True, 0), (False, 2)])
def test_the_kind_job_keeps_the_runner_kind_and_downloads_only_without_one(tmp_path, installed, downloads):
    step = next(step for step in hive_jobs()["kind"]["steps"] if step.get("name") == "Install kind")
    tools = tmp_path / "bin"
    tools.mkdir()
    log = tmp_path / "commands"
    fakes = {
        "kind": f'echo "kind $*" >> {log}; [ -e {tmp_path}/installed ]',
        "curl": f'echo "curl $*" >> {log}; touch "$2"',
        "sha256sum": f'echo "sha256sum $*" >> {log}',
        "sudo": f'echo "sudo $*" >> {log}; touch {tmp_path}/installed',
    }
    for name, body in fakes.items():
        (tools / name).write_text(f"#!/usr/bin/env bash\n{body}\n")
        (tools / name).chmod(0o755)
    if installed:
        (tmp_path / "installed").touch()
    env = {**os.environ, **step["env"], "PATH": f"{tools}:{os.environ['PATH']}"}
    subprocess.run(["bash", "-e", "-c", step["run"]], cwd=tmp_path, env=env, check=True)
    commands = log.read_text().splitlines()
    assert sum(line.startswith("curl ") for line in commands) == downloads
    assert any(line.startswith("sudo ") for line in commands) is not installed
    assert commands[-1] == "kind version"


@pytest.mark.feature("hive-worker-release-tag-moves-on-every-release")
def test_a_release_builds_the_hive_worker_on_its_released_worker_and_lets_the_script_decide_the_release_tag() -> None:
    jobs = carried(yaml.safe_load((ROOT / ".github/workflows/swarm-node-image.yml").read_text()))["jobs"]
    hive = jobs["hive"]
    assert hive["if"] == "github.event_name == 'release'"
    assert hive["needs"] == "release"
    assert "latest" not in jobs["image"].get("outputs", {})
    assert hive["env"]["IMAGE"] == "ghcr.io/the-cloud-clockwork/agentihooks-hive-worker"
    steps = {step.get("name", step.get("uses")): step for step in hive["steps"]}
    names = list(steps)
    assert names.index("docker/login-action@v3") < names.index("Publish the hive worker once per release version")
    publish = steps["Publish the hive worker once per release version"]
    assert "env" not in publish
    assert publish["run"] == 'bash deploy/worker/release-hive.sh "$IMAGE" "$RELEASE" "$GITHUB_SHA"\n'


def release_hive(
    tmp_path: Path,
    *,
    version: str,
    candidate: str = "not found",
    newest: str = "v2.1.7",
    newer: str = "not found",
    published: tuple[str, ...] = (),
    release: str = "v2.1.7",
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    tools = tmp_path / "bin"
    tools.mkdir()
    log = tmp_path / "commands"
    (tools / "docker").write_text(
        '#!/usr/bin/env bash\nprintf "docker %s\\n" "$*" >> "$COMMAND_LOG"\n'
        'if [[ "$1 $2 $3" == "buildx imagetools inspect" ]]; then\n'
        '  case "$4" in\n'
        '    *:2.1.7) answer="$FAKE_VERSION" ;;\n'
        '    *:abc123) answer="$FAKE_CANDIDATE" ;;\n'
        '    *) answer="$FAKE_NEWER"; [[ " $FAKE_PUBLISHED " != *" ${4##*:} "* ]] || answer=published ;;\n'
        "  esac\n"
        '  [[ "$answer" == published ]] && exit 0\n'
        '  echo "ERROR: $4: $answer" >&2; exit 1\nfi\n'
    )
    (tools / "docker").chmod(0o755)
    (tools / "git").write_text(
        '#!/usr/bin/env bash\nprintf "git %s\\n" "$*" >> "$GIT_LOG"\n'
        '[[ "$1 $2 $3 $4" == "ls-remote --tags --refs origin" ]] || exit 2\n'
        '[[ "$FAKE_NEWEST" == unreachable ]] && { echo "fatal: unable to access origin" >&2; exit 128; }\n'
        'cat "$FAKE_TAGS"\n'
    )
    (tools / "git").chmod(0o755)
    tags = ("v2.1.6", "v2.1.7", "v2.1.7rc1", *newest.split(), "v2.1.10-beta")
    (tmp_path / "tags").write_text("".join(f"{0:040d}\trefs/tags/{tag}\n" for tag in tags))
    env = {
        **os.environ,
        "PATH": f"{tools}:{os.environ['PATH']}",
        "COMMAND_LOG": str(log),
        "GIT_LOG": str(tmp_path / "git"),
        "FAKE_VERSION": version,
        "FAKE_CANDIDATE": candidate,
        "FAKE_NEWEST": newest,
        "FAKE_NEWER": newer,
        "FAKE_PUBLISHED": " ".join(published),
        "FAKE_TAGS": str(tmp_path / "tags"),
    }
    result = subprocess.run(
        ["bash", str(ROOT / "deploy/worker/release-hive.sh"), "registry/hive", release, "abc123"],
        env=env,
        capture_output=True,
        text=True,
        cwd=ROOT,
    )
    return result, log.read_text().splitlines() if log.exists() else []


def test_a_rerun_of_a_published_hive_release_pushes_no_digest(tmp_path):
    result, commands = release_hive(tmp_path, version="published")
    assert result.returncode == 0, result.stderr
    assert commands == ["docker buildx imagetools inspect registry/hive:2.1.7"]
    assert "already published" in result.stdout


def test_a_rerun_after_a_partial_hive_release_retags_the_built_digest_without_building(tmp_path):
    result, commands = release_hive(tmp_path, version="not found", candidate="published")
    assert result.returncode == 0, result.stderr
    assert commands == [
        "docker buildx imagetools inspect registry/hive:2.1.7",
        "docker buildx imagetools inspect registry/hive:abc123",
        "docker buildx imagetools create --tag registry/hive:release registry/hive:abc123",
        "docker buildx imagetools create --tag registry/hive:2.1.7 registry/hive:abc123",
    ]


@pytest.mark.parametrize("newest", ["v2.1.7", "v2.1.8"])
def test_an_unpublished_hive_release_builds_proves_and_pushes_release_before_its_version(
    tmp_path: Path, newest: str
) -> None:
    result, commands = release_hive(tmp_path, version="not found", newest=newest)
    assert result.returncode == 0, result.stderr
    assert commands[:2] == [
        "docker buildx imagetools inspect registry/hive:2.1.7",
        "docker buildx imagetools inspect registry/hive:abc123",
    ]
    build, proof = commands[2], commands[3]
    assert build.startswith("docker build -f deploy/worker/Dockerfile ")
    assert "--build-arg WORKER_IMAGE=ghcr.io/the-cloud-clockwork/agentihooks-worker:2.1.7" in build
    assert "--build-arg AGENTIHOOKS_REF=abc123" in build
    assert "--build-arg AGENTIHOOKS_VERSION=2.1.7" in build
    assert build.endswith("--tag registry/hive:abc123 .")
    assert proof.startswith("docker run --rm ") and "agentihooks init --profile engineer" in proof
    newer = [] if newest == "v2.1.7" else ["docker buildx imagetools inspect registry/hive:2.1.8"]
    assert commands[4:] == [
        "docker push registry/hive:abc123",
        *newer,
        "docker buildx imagetools create --tag registry/hive:release registry/hive:abc123",
        "docker buildx imagetools create --tag registry/hive:2.1.7 registry/hive:abc123",
    ]


@pytest.mark.feature("hive-image-one-version-record")
@pytest.mark.parametrize("proof", ["kind", "release"])
@pytest.mark.parametrize(
    ("records", "accepted"),
    [(("2.1.7",), True), (("0.0.0", "2.1.7"), False), (("0.0.0",), False), ((), False)],
)
def test_each_hive_image_build_accepts_only_the_record_of_its_own_release(
    tmp_path: Path, proof: str, records: tuple[str, ...], accepted: bool
) -> None:
    if proof == "release":
        checks = release_hive(tmp_path, version="not found")[1][3]
    else:
        pod = next(line for line in PROOF.read_text().splitlines() if line.startswith("in_pod tools '"))
        script = f'in_pod() {{ printf %s "$2"; }}\n{pod}\nwait\n'
        env = {**os.environ, "AGENTIHOOKS_VERSION": "2.1.7"}
        checks = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, check=True).stdout
    packages = "/opt/venv/lib/python3.12/site-packages"
    check = checks[checks.index(f"cd {packages} ") :]
    installed = tmp_path / "site-packages"
    installed.mkdir()
    for record in records:
        (installed / f"agentihooks-{record}.dist-info").mkdir()
    result = subprocess.run(["bash", "-c", check.replace(packages, str(installed))], capture_output=True, text=True)
    assert (result.returncode == 0) is accepted, result.stderr


@pytest.mark.feature("ledger-start-from-bytecode")
def test_the_worker_base_compiles_the_standard_library_as_the_controller_image_does() -> None:
    compiles = "python -m compileall -q -x /site-packages/ /usr/local/lib/python3.12\n"
    assert compiles in (ROOT / "Dockerfile").read_text()
    dockerfile = (ROOT / "docker/swarm-node/Dockerfile").read_text()
    assert compiles in dockerfile[dockerfile.index("\nFROM ${BASE_IMAGE} AS worker\n") :]


@pytest.mark.feature("hive-image-one-version-record")
def test_the_worker_base_removes_its_placeholder_record_in_the_step_that_installs_it() -> None:
    dockerfile = re.sub(r"\\\n\s*", " ", (ROOT / "docker/swarm-node/Dockerfile").read_text())
    install = next(line for line in dockerfile.splitlines() if "PRETEND_VERSION_FOR_AGENTIHOOKS=" in line)
    placeholder = re.search(r"PRETEND_VERSION_FOR_AGENTIHOOKS=(\S+) pip install ", install)
    assert placeholder is not None
    record = f"/opt/venv/lib/python3.12/site-packages/agentihooks-{placeholder.group(1)}.dist-info"
    assert install.endswith(f" && rm -r {record}")
    assert dockerfile.index(install) < dockerfile.index("worker_image.py manifest ")


@pytest.mark.feature("hive-worker-release-tag-moves-on-every-release")
@pytest.mark.parametrize("newest", ["v2.1.8", "v2.1.10", "v3.0.0"])
@pytest.mark.parametrize("candidate", ["not found", "published"])
def test_a_newer_release_at_move_time_keeps_the_release_tag_and_still_tags_the_version(
    tmp_path: Path, newest: str, candidate: str
) -> None:
    result, commands = release_hive(
        tmp_path, version="not found", candidate=candidate, newest=newest, newer="published"
    )
    assert result.returncode == 0, result.stderr
    assert all(":release " not in command for command in commands)
    assert commands[-2:] == [
        f"docker buildx imagetools inspect registry/hive:{newest.removeprefix('v')}",
        "docker buildx imagetools create --tag registry/hive:2.1.7 registry/hive:abc123",
    ]
    assert f"the newest published release is {newest}, not v2.1.7; leaving the release tag where it is" in result.stdout
    assert (tmp_path / "git").read_text().splitlines() == ["git ls-remote --tags --refs origin"]


@pytest.mark.feature("hive-worker-release-tag-moves-on-every-release")
@pytest.mark.parametrize("newest", ["v2.1.8", "v2.1.10", "v3.0.0"])
def test_a_release_moves_the_release_tag_while_newer_releases_have_no_hive_image(tmp_path: Path, newest: str) -> None:
    result, commands = release_hive(tmp_path, version="not found", candidate="published", newest=newest)
    assert result.returncode == 0, result.stderr
    assert commands[-3:] == [
        f"docker buildx imagetools inspect registry/hive:{newest.removeprefix('v')}",
        "docker buildx imagetools create --tag registry/hive:release registry/hive:abc123",
        "docker buildx imagetools create --tag registry/hive:2.1.7 registry/hive:abc123",
    ]


@pytest.mark.feature("hive-worker-release-tag-moves-on-every-release")
def test_a_registry_error_on_a_newer_release_image_fails_before_moving_any_tag(tmp_path: Path) -> None:
    result, commands = release_hive(
        tmp_path, version="not found", candidate="published", newest="v2.1.8", newer="unauthorized"
    )
    assert result.returncode != 0
    assert "unauthorized" in result.stderr
    assert all("imagetools create" not in command for command in commands)


@pytest.mark.feature("hive-worker-release-tag-moves-on-every-release")
def test_a_release_stops_at_the_newest_published_release_past_newer_unpublished_ones(tmp_path: Path) -> None:
    result, commands = release_hive(
        tmp_path, version="not found", candidate="published", newest="v2.1.8 v2.1.9", published=("2.1.8",)
    )
    assert result.returncode == 0, result.stderr
    assert commands[-3:] == [
        "docker buildx imagetools inspect registry/hive:2.1.9",
        "docker buildx imagetools inspect registry/hive:2.1.8",
        "docker buildx imagetools create --tag registry/hive:2.1.7 registry/hive:abc123",
    ]
    assert "the newest published release is v2.1.8, not v2.1.7; leaving the release tag where it is" in result.stdout


@pytest.mark.feature("hive-worker-release-tag-moves-on-every-release")
def test_a_prerelease_leaves_the_release_tag_without_reading_tags_and_still_tags_its_version(tmp_path: Path) -> None:
    result, commands = release_hive(tmp_path, version="not found", candidate="published", release="v2.1.7rc1")
    assert result.returncode == 0, result.stderr
    assert commands == [
        "docker buildx imagetools inspect registry/hive:2.1.7rc1",
        "docker buildx imagetools inspect registry/hive:abc123",
        "docker buildx imagetools create --tag registry/hive:2.1.7rc1 registry/hive:abc123",
    ]
    assert "v2.1.7rc1 is not a stable release; leaving the release tag where it is" in result.stdout
    assert not (tmp_path / "git").exists()


def test_a_failed_newest_release_read_fails_before_moving_any_tag(tmp_path: Path) -> None:
    result, commands = release_hive(tmp_path, version="not found", candidate="published", newest="unreachable")
    assert result.returncode != 0
    assert "unable to access" in result.stderr
    assert all("imagetools create" not in command for command in commands)


@pytest.mark.parametrize(("version", "candidate"), [("unauthorized", "not found"), ("not found", "unauthorized")])
def test_a_registry_error_other_than_not_found_fails_the_hive_release_without_building(tmp_path, version, candidate):
    result, commands = release_hive(tmp_path, version=version, candidate=candidate)
    assert result.returncode != 0
    assert "unauthorized" in result.stderr
    assert all(command.startswith("docker buildx imagetools inspect ") for command in commands)


def test_the_proven_image_skips_the_artifact_round_trip():
    assert "docker save" not in PROOF.read_text()
    assert all("image.tar" not in str(step) for job in hive_jobs().values() for step in job["steps"])


def test_kind_proof_warms_nats_without_downloading_the_worker_base_twice() -> None:
    lines = PROOF.read_text().splitlines()
    start = lines.index("{")
    assert lines[start + 1].startswith('  kind create cluster --name "$cluster"')
    registry = (
        'docker run -d --name "$cluster-registry" -p 127.0.0.1:5001:5000 mirror.gcr.io/library/registry:2 >/dev/null'
    )
    assert lines[start - 2] == registry
    assert lines[start - 1] == 'printf \'%s\\n\' "$cluster-registry" > "$out/registry.txt"'
    assert lines[start + 2 : start + 5] == [
        '  docker network connect kind "$cluster-registry"',
        '  docker exec "$cluster-control-plane" mkdir -p /etc/containerd/certs.d/localhost:5001',
        '  printf \'[host."http://%s:5000"]\\n\' "$cluster-registry" | docker exec -i "$cluster-control-plane" cp /dev/stdin /etc/containerd/certs.d/localhost:5001/hosts.toml',
    ]
    assert lines[start + 5 : start + 8] == [
        "  for warm in mirror.gcr.io/library/nats:2.15.1-alpine; do",
        '    docker exec "$cluster-control-plane" crictl pull "$warm" || echo "the node could not pre-pull $warm; the proof loads or pulls it later"',
        "  done",
    ]
    assert lines[lines.index("EOF") + 1] == '} > "$out/cluster.log" 2>&1 &'
    assert "kind load" not in PROOF.read_text()
    assert "imagePullPolicy: Never" not in PROOF.read_text()
    assert lines.index('    docker rm -f "$cluster-registry" >/dev/null 2>&1 || true') < lines.index(
        '  kind delete cluster --name "$cluster" || echo "kind could not delete $cluster; the proof keeps exit status $status" >&2'
    )
    assert lines.index('docker buildx imagetools inspect "$image" > "$out/image.txt"') < lines.index(
        'wait "$cluster_pid"'
    )


def run_cleanup(tmp_path: Path, status: int) -> tuple[int, list[str]]:
    text = PROOF.read_text()
    start = text.index("cleanup() {")
    function = text[start : text.index("\n}\n", start) + 3]
    tools = tmp_path / "bin"
    tools.mkdir()
    for name in ("docker", "kubectl"):
        (tools / name).write_text("#!/usr/bin/env bash\n")
    (tools / "kind").write_text('#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> "$KIND_LOG"\nexit 1\n')
    for tool in tools.iterdir():
        tool.chmod(0o755)
    log = tmp_path / "kind.log"
    log.touch()
    env = {**os.environ, "PATH": f"{tools}:{os.environ['PATH']}", "KIND_LOG": str(log)}
    script = (
        f"set -euo pipefail\ncluster=worker-hive-proof\nout={tmp_path}\n{function}trap cleanup EXIT\nexit {status}\n"
    )
    result = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True)
    return result.returncode, log.read_text().splitlines()


@pytest.mark.parametrize("status", [0, 3])
def test_a_failed_kind_cluster_delete_keeps_the_proof_exit_status(tmp_path: Path, status: int) -> None:
    assert run_cleanup(tmp_path, status) == (status, ["delete cluster --name worker-hive-proof"])


def test_kind_proof_ends_the_drain_hold_once_the_hive_reads_draining():
    text = PROOF.read_text()
    assert "sleep 45" not in text
    lines = text.splitlines()
    started = (
        'started="$(kubectl get pod "$pod" -o jsonpath=\'{.status.containerStatuses[0].state.running.startedAt}\')"'
    )
    restart = lines.index('kubectl rollout restart "deployment/$deployment"')
    assert lines.index(started) < restart
    assert lines[restart + 1 : restart + 4] == ["hold_agent draining", "for _ in {1..5}; do", "  sleep 1"]
    window = lines[restart + 4 : restart + 7]
    assert window[0].startswith('  [[ "$(kubectl get pod "$pod" -o jsonpath=')
    assert '== "$started" ]]' in window[0]
    assert '== "pod/$pod" ]]' in window[1]
    assert window[2] == "done"
    assert "        if registry.show(store.redis, os.environ['HIVE'])['draining'] == 'yes':" in lines


def test_kind_proof_sets_up_nats_and_tls_while_the_cluster_starts_and_posts_the_order_before_registration() -> None:
    text = PROOF.read_text()
    cluster = text[: text.index('} > "$out/cluster.log" 2>&1 &')]
    assert "kubectl create secret generic hive-tls" in cluster
    assert "  name: hive-nats\n" in cluster.split("kubectl apply -f - <<'EOF'\n")[1]
    assert text.count("  name: hive-nats\n") == 2
    assert "redis:" not in text
    proof = text[text.index("prove_worker() {") :]
    assert proof.index("orders.command(hive, order)\n") < proof.index("    record = registry.show(redis, hive)")


@pytest.mark.feature("hive-release-jobs-run-one-at-a-time")
def test_every_release_hive_job_queues_behind_the_last_one_in_one_group() -> None:
    hive = yaml.safe_load((ROOT / ".github/workflows/swarm-node-image.yml").read_text())["jobs"]["hive"]
    assert hive["concurrency"] == {"group": "hive-worker-release", "queue": "max", "cancel-in-progress": False}
