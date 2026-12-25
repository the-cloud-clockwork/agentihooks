import hashlib
import json
import subprocess
from collections.abc import Callable

import pytest

from hooks.context.kubectl_mutation_guard import check_kubectl_mutation_command
from scripts import pod_code
from scripts.cli_delegates import delegated_cli

FILE = "scripts/hub/admission.py"
INSTALLED = f"/opt/venv/lib/python3.12/site-packages/{FILE}"
WANTED = b"at the commit\n"
SERVICE = "ghcr.io/the-cloud-clockwork/agentihooks-swarm:dev"
WORKER = "ghcr.io/the-cloud-clockwork/agentihooks-worker:dev"
Done = subprocess.CompletedProcess[bytes]


def _carries(content: bytes) -> Done:
    return Done([], 0, f"{hashlib.sha256(content).hexdigest()}  {INSTALLED}\n".encode(), b"")


ABSENT = Done([], 1, b"", f"sha256sum: {INSTALLED}: No such file or directory\n".encode())
REFUSED = Done([], 1, b"", b"Error from server (Forbidden): pods is forbidden\n")
NO_PROGRAM = Done([], 126, b"", b'exec: "sha256sum": stat sha256sum: no such file or directory: unknown\n')


class Cluster:
    def __init__(self, pods: dict[str, dict[str, tuple[str, Done | Exception]]]) -> None:
        self.pods = pods
        self.listed = Done([], 0, self._listing(), b"")
        self.blob = Done([], 0, WANTED, b"")
        self.calls: list[list[str]] = []

    def _listing(self) -> bytes:
        items = [
            {
                "metadata": {"name": pod},
                "spec": {"containers": [{"name": name, "image": image} for name, (image, _) in containers.items()]},
            }
            for pod, containers in self.pods.items()
        ]
        return json.dumps({"items": items}).encode()

    def run(self, command: list[str], *, capture_output: bool, timeout: float, check: bool) -> Done:
        assert capture_output and timeout > 0 and not check
        self.calls.append(command)
        if command[0] == "git":
            return self.blob
        if command[1] == "get":
            return self.listed
        pod, container = command[command.index("exec") + 1], command[command.index("-c") + 1]
        answer = self.pods[pod][container][1]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def read(self) -> list[list[str]]:
        return [command for command in self.calls if "exec" in command]


Start = Callable[..., Cluster]


@pytest.fixture
def cluster(monkeypatch: pytest.MonkeyPatch) -> Start:
    def start(**pods: dict[str, tuple[str, Done | Exception]]) -> Cluster:
        made = Cluster(pods)
        monkeypatch.setattr(subprocess, "run", made.run)
        return made

    return start


@pytest.mark.feature("service-pod-code-compare")
def test_every_service_that_carries_the_file_as_of_the_commit_passes(
    cluster: Start, capsys: pytest.CaptureFixture[str]
) -> None:
    made = cluster(api={"api": (SERVICE, _carries(WANTED))}, hub={"hub": (SERVICE, _carries(WANTED))})

    assert pod_code.main([FILE, "--commit", "abc1234"]) == 0
    assert capsys.readouterr().out.splitlines() == ["same  api/api", "same  hub/hub"]
    assert ["git", "cat-file", "blob", f"abc1234:{FILE}"] in made.calls
    assert made.read()[0] == ["kubectl", "exec", "api", "-n", "agentihooks-swarm", "-c", "api", "--"] + [
        "sha256sum",
        INSTALLED,
    ]


@pytest.mark.parametrize("answer,state", [(_carries(b"older\n"), "differs"), (ABSENT, "absent")])
@pytest.mark.feature("service-pod-code-compare")
def test_a_service_without_that_file_content_fails_even_beside_an_unread_one(
    cluster: Start, capsys: pytest.CaptureFixture[str], answer: Done, state: str
) -> None:
    cluster(api={"api": (SERVICE, answer)}, hub={"hub": (SERVICE, REFUSED)})

    assert pod_code.main([FILE, "--commit", "abc1234"]) == 1
    assert capsys.readouterr().out.splitlines()[0] == f"{state}  api/api"


@pytest.mark.parametrize(
    "answer", [REFUSED, NO_PROGRAM, Done([], 0, b"", b""), subprocess.TimeoutExpired("kubectl", 1), OSError("gone")]
)
@pytest.mark.feature("service-pod-code-compare")
def test_a_failed_read_is_never_a_verdict_on_the_file(
    cluster: Start, capsys: pytest.CaptureFixture[str], answer: Done | Exception
) -> None:
    cluster(api={"api": (SERVICE, answer)}, hub={"hub": (SERVICE, _carries(WANTED))})

    assert pod_code.main([FILE, "--commit", "abc1234"]) == 2
    first, second = capsys.readouterr().out.splitlines()
    assert first.startswith("unread  api/api")
    assert second == "same  hub/hub"


@pytest.mark.feature("service-pod-code-compare")
def test_each_container_of_our_images_is_read_by_name_and_no_other(
    cluster: Start, capsys: pytest.CaptureFixture[str]
) -> None:
    made = cluster(
        controller={"jump": (WORKER, _carries(b"older\n")), "controller": (SERVICE, _carries(WANTED))},
        nats={"nats": ("nats:2.12-alpine", ABSENT)},
    )

    assert pod_code.main([FILE, "--commit", "abc1234"]) == 1
    assert capsys.readouterr().out.splitlines() == ["differs  controller/jump", "same  controller/controller"]
    assert len(made.read()) == 2


@pytest.mark.feature("service-pod-code-compare")
def test_one_pod_of_another_namespace_can_be_named(cluster: Start, capsys: pytest.CaptureFixture[str]) -> None:
    made = cluster(api={"api": (SERVICE, _carries(WANTED))}, hub={"hub": (SERVICE, _carries(b"older\n"))})

    assert pod_code.main([FILE, "--commit", "abc1234", "--namespace", "agentihooks", "--pod", "api"]) == 0
    assert capsys.readouterr().out == "same  api/api\n"
    assert all(command[command.index("-n") + 1] == "agentihooks" for command in made.calls if command[0] == "kubectl")


@pytest.mark.feature("service-pod-code-compare")
def test_nothing_read_is_not_a_pass(cluster: Start, capsys: pytest.CaptureFixture[str]) -> None:
    cluster(nats={"nats": ("nats:2.12-alpine", ABSENT)})

    assert pod_code.main([FILE, "--commit", "abc1234"]) == 2
    assert "no running container" in capsys.readouterr().err


@pytest.mark.feature("service-pod-code-compare")
def test_reads_that_all_fail_are_not_a_pass(cluster: Start) -> None:
    cluster(api={"api": (SERVICE, REFUSED)}, hub={"hub": (SERVICE, REFUSED)})

    assert pod_code.main([FILE, "--commit", "abc1234"]) == 2


@pytest.mark.parametrize("listing", [b"not json", b"{}", b'{"items": [{}]}', b'{"items": null}'])
@pytest.mark.feature("service-pod-code-compare")
def test_an_unreadable_pod_listing_is_not_a_difference(cluster: Start, listing: bytes) -> None:
    cluster().listed = Done([], 0, listing, b"")

    assert pod_code.main([FILE, "--commit", "abc1234"]) == 2


@pytest.mark.parametrize("failing", ["blob", "listed"])
@pytest.mark.feature("service-pod-code-compare")
def test_an_unknown_commit_or_an_unreachable_cluster_reads_no_pod(
    cluster: Start, capsys: pytest.CaptureFixture[str], failing: str
) -> None:
    made = cluster(api={"api": (SERVICE, _carries(WANTED))})
    setattr(made, failing, Done([], 128, b"", b"fatal: not here\n"))

    assert pod_code.main([FILE, "--commit", "abc1234"]) == 2
    assert "fatal: not here" in capsys.readouterr().err
    assert made.read() == []


@pytest.mark.parametrize(
    "argv",
    [
        ["../secrets.env", "--commit", "abc1234"],
        ["scripts/../../x.py", "--commit", "abc1234"],
        ["/etc/passwd", "--commit", "abc1234"],
        [FILE, "--commit=--output=x"],
        [FILE, "--commit", "abc:other"],
        [FILE, "--commit", "abc1234", "--namespace=-A"],
        [FILE, "--commit", "abc1234", "--pod=-it"],
        [FILE],
    ],
)
@pytest.mark.feature("service-pod-code-compare")
def test_unsafe_input_is_refused_before_any_call(cluster: Start, argv: list[str]) -> None:
    made = cluster(api={"api": (SERVICE, _carries(WANTED))})

    with pytest.raises(SystemExit) as refused:
        pod_code.main(argv)
    assert refused.value.code == 2
    assert made.calls == []


@pytest.mark.feature("service-pod-code-compare")
def test_the_command_is_registered_and_the_guard_lets_it_through() -> None:
    assert delegated_cli(["pod-code"]) is pod_code.main
    assert check_kubectl_mutation_command(f"agentihooks pod-code {FILE} --commit abc1234") is None
